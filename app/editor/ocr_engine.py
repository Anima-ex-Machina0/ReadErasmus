"""Out-of-the-box OCR digitization engine for PDF and DJVU (Windows Media OCR + Tesseract 5 Best)."""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import pymupdf
from PIL import Image

from app.config import WINDOWS_FONTS_DIR, detect_book_format
from app.editor.djvu_editor import _run_djvu_tool, djvu_escape_str
from app.editor.smart_ocr import (
    OcrWord,
    SmartCleanStats,
    SmartRescueStats,
    regroup_ocr_words,
    rescue_missed_text_regions,
    smart_clean_ocr_words,
)
from app.engine.djvu_engine import DjVuDocument
from app.i18n import N_, tr

ProgressCallback = Callable[[int, int, str], None] | None


class OcrCancelled(InterruptedError):
    """Raised when the user cancels a running OCR digitization task."""


OCR_LANGUAGES: list[tuple[str, str]] = [
    ("rus", N_("Только русский (рекомендуется)")),
    ("rus+eng", N_("Русский + Английский")),
    ("eng", N_("Только английский")),
]

OCR_ENGINES: list[tuple[str, str]] = [
    ("auto", N_("Авто — Windows OCR (рекомендуется: меньше шума на картинках)")),
    ("winocr", N_("Windows OCR (лучше на иллюстрациях, фото и тёмном фоне)")),
    ("tesseract", N_("Tesseract 5 Best (офлайн-модель повышенной точности)")),
]

OCR_QUALITY_PRESETS: list[tuple[str, int, str]] = [
    (
        N_("Быстро — 150 DPI (чистые сканы, большие книги)"),
        150,
        N_("Минимальное время обработки. Хорошо для чётких современных сканов."),
    ),
    (
        N_("Оптимально — 220 DPI (рекомендуется для учебников)"),
        220,
        N_("Лучший баланс скорости и точности распознавания для большинства PDF и DJVU."),
    ),
    (
        N_("Высокая точность — 300 DPI (мелкий шрифт, сноски, формулы)"),
        300,
        N_("Максимальная детализация для плохих сканов и мелкого текста; работает медленнее."),
    ),
]


def get_ocr_languages() -> list[tuple[str, str]]:
    return [(code, tr(label)) for code, label in OCR_LANGUAGES]


def get_ocr_engines() -> list[tuple[str, str]]:
    return [(code, tr(label)) for code, label in OCR_ENGINES]


def get_ocr_quality_presets() -> list[tuple[str, int, str]]:
    return [(tr(label), dpi_val, tr(desc)) for label, dpi_val, desc in OCR_QUALITY_PRESETS]

_ROMAN_NUMERALS = {
    "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X",
    "XI", "XII", "XIII", "XIV", "XV", "XVI", "XVII", "XVIII", "XIX", "XX", "XXI",
}
_DASH_TOKENS = {"-", "—", "–"}
_WINOCR_LANGS_CACHE: set[str] | None = None
_WINOCR_LOCK = threading.Lock()


def get_bundled_tessdata_dir() -> Path:
    """Locate bundled tessdata directory (both dev mode and PyInstaller onefile/onedir)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidate = Path(sys._MEIPASS) / "app" / "bin" / "tessdata"
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent.parent / "bin" / "tessdata"


def _get_ascii_safe_tessdata_path(tess_dir: Path) -> str:
    """Return an ASCII-safe tessdata directory path for Tesseract C library compatibility."""
    raw = str(tess_dir)
    if raw.isascii():
        return raw

    if os.name == "nt":
        try:
            buf = ctypes.create_unicode_buffer(1024)
            if ctypes.windll.kernel32.GetShortPathNameW(raw, buf, len(buf)):
                short = buf.value
                if short and short.isascii():
                    return short
        except Exception:
            pass

    ascii_cache = Path(tempfile.gettempdir()) / "readerasmus_tessdata"
    ascii_cache.mkdir(parents=True, exist_ok=True)
    for src_file in tess_dir.glob("*.traineddata"):
        dst_file = ascii_cache / src_file.name
        if not dst_file.exists() or dst_file.stat().st_size != src_file.stat().st_size:
            shutil.copy2(src_file, dst_file)
    return str(ascii_cache)


def get_available_windows_ocr_languages() -> set[str]:
    """Probe installed Windows.Media.Ocr language packs ('rus', 'eng') and cache the result."""
    global _WINOCR_LANGS_CACHE
    with _WINOCR_LOCK:
        if _WINOCR_LANGS_CACHE is not None:
            return set(_WINOCR_LANGS_CACHE)
        langs: set[str] = set()
        if os.name != "nt":
            _WINOCR_LANGS_CACHE = langs
            return set()
        ps_cmd = (
            "[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null; "
            "[Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag }"
        )
        kwargs: dict = {"capture_output": True, "timeout": 8}
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], **kwargs)
            if res.returncode == 0:
                tags = res.stdout.decode("utf-8", errors="ignore").splitlines()
                for t in tags:
                    low = t.strip().lower()
                    if low.startswith("ru"):
                        langs.add("rus")
                    elif low.startswith("en"):
                        langs.add("eng")
        except Exception:
            pass
        _WINOCR_LANGS_CACHE = langs
        return set(langs)


def get_available_ocr_languages() -> list[tuple[str, str]]:
    """Return supported OCR language options backed by bundled tessdata or Windows OCR."""
    tess_dir = get_bundled_tessdata_dir()
    win_langs = get_available_windows_ocr_languages()
    avail: list[tuple[str, str]] = []
    for code, label in get_ocr_languages():
        parts = [p.strip() for p in code.split("+") if p.strip()]
        has_tess = tess_dir.exists() and all((tess_dir / f"{part}.traineddata").is_file() for part in parts)
        has_win = ("rus" in win_langs) if code in ("rus", "rus+eng") else ("eng" in win_langs)
        if has_tess or has_win:
            avail.append((code, label))
    return avail


def _resolve_engine(engine: str, lang: str) -> tuple[str, str]:
    """Resolve logical (engine, lang) choice into ('winocr'|'tesseract', runtime_lang)."""
    win_langs = get_available_windows_ocr_languages()
    req_win_lang = "en-US" if lang == "eng" else "ru"
    win_ok = ("eng" in win_langs) if lang == "eng" else ("rus" in win_langs)

    if engine == "tesseract":
        return "tesseract", lang
    if engine == "winocr":
        if win_ok:
            return "winocr", req_win_lang
        raise RuntimeError(tr("Языковой пакет Windows OCR ({lang}) не установлен в системе.", lang=req_win_lang))
    # "auto": prefer Windows OCR when language pack is installed (much cleaner on illustrations & dark headers)
    if win_ok:
        return "winocr", req_win_lang
    return "tesseract", lang


def parse_page_range(spec: str, total_pages: int) -> list[int]:
    """Parse a 1-based page range string like '1-5, 8, 12-15' into sorted 0-based indices."""
    total = max(1, int(total_pages))
    cleaned = spec.strip()
    if not cleaned:
        raise ValueError(tr("Укажите номера или диапазон страниц (например: 1-5, 8)."))

    pages: set[int] = set()
    for part in re.split(r"[,;]+", cleaned):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            bounds = token.split("-", 1)
            if len(bounds) != 2 or not bounds[0].strip().isdigit() or not bounds[1].strip().isdigit():
                raise ValueError(tr("Некорректный диапазон страниц: «{token}».", token=token))
            start = int(bounds[0].strip())
            end = int(bounds[1].strip())
            if start > end:
                start, end = end, start
            if start < 1 or end > total:
                raise ValueError(tr("Диапазон «{token}» выходит за пределы документа (1–{total}).", token=token, total=total))
            for p in range(start, end + 1):
                pages.add(p - 1)
        else:
            if not token.isdigit():
                raise ValueError(tr("Некорректный номер страницы: «{token}».", token=token))
            p = int(token)
            if p < 1 or p > total:
                raise ValueError(tr("Страница {page} выходит за пределы документа (1–{total}).", page=p, total=total))
            pages.add(p - 1)

    if not pages:
        raise ValueError(tr("Не выбрано ни одной страницы для распознавания."))
    return sorted(pages)


def _preprocess_pil_for_ocr(img: Image.Image) -> Image.Image:
    """Keep clean RGB colors without aggressive contrast stretching that amplifies illustration hatching."""
    if img.mode == "RGB":
        return img
    return img.convert("RGB")


def _is_cyrillic_char(ch: str) -> bool:
    return "\u0400" <= ch <= "\u04ff"


def _is_ascii_letter(ch: str) -> bool:
    return ("A" <= ch <= "Z") or ("a" <= ch <= "z")


def _filter_ocr_noise_words(words: list[OcrWord], lang: str = "rus", strict: bool = True) -> list[OcrWord]:
    """Filter isolated geometry artifacts, symbol noise, and random engraving hallucinations."""
    if not words:
        return []

    # 1. Per-word geometry & Russian-script filtering
    geom_kept: list[OcrWord] = []
    for w in words:
        txt = w.text.strip()
        if not txt:
            continue
        bw = w.nx1 - w.nx0
        bh = w.ny1 - w.ny0
        if bh < 0.004 or bw < 0.0015:
            continue
        if len(txt) == 1 and (bh / max(1e-6, bw) > 7.0 or bw / max(1e-6, bh) > 12.0):
            continue
        if len(txt) <= 2 and bh > 0.16:
            continue

        if strict and lang == "rus":
            has_latin = any(_is_ascii_letter(ch) for ch in txt)
            has_cyr = any(_is_cyrillic_char(ch) for ch in txt)
            if has_latin and not has_cyr:
                stripped = txt.strip(".,:;!?()[]{}\"'«»-")
                if stripped not in _ROMAN_NUMERALS:
                    continue

        geom_kept.append(w)

    if not geom_kept:
        return []

    # 2. Line-level coherence filtering
    lines: dict[tuple[int, int], list[OcrWord]] = {}
    for w in geom_kept:
        lines.setdefault((w.block_no, w.line_no), []).append(w)

    clean_lines: dict[tuple[int, int], list[OcrWord]] = {}
    for key in sorted(lines):
        line_words = sorted(lines[key], key=lambda item: (item.nx0, item.word_no))
        alnum_indices = [idx for idx, it in enumerate(line_words) if any(c.isalnum() for c in it.text)]
        if not alnum_indices:
            continue

        # Strip symbol-only tokens except dashes sitting cleanly between real words
        filtered_line: list[OcrWord] = []
        first_a, last_a = alnum_indices[0], alnum_indices[-1]
        for idx, it in enumerate(line_words):
            if any(c.isalnum() for c in it.text):
                filtered_line.append(it)
            elif len(alnum_indices) >= 2 and first_a < idx < last_a and it.text in _DASH_TOKENS:
                filtered_line.append(it)

        if not filtered_line:
            continue

        if strict:
            non_space_chars = [ch for it in filtered_line for ch in it.text if not ch.isspace()]
            alnum_count = sum(1 for ch in non_space_chars if ch.isalnum())
            if non_space_chars and (alnum_count / len(non_space_chars)) < 0.55:
                continue

            if len(filtered_line) >= 3:
                alnum_lens = [sum(1 for c in it.text if c.isalnum()) for it in filtered_line]
                avg_len = sum(alnum_lens) / len(alnum_lens)
                single_frac = sum(1 for ln in alnum_lens if ln <= 1) / len(alnum_lens)
                is_spaced_cyr_caps = all(
                    len(it.text) == 1 and _is_cyrillic_char(it.text) and it.text.isupper()
                    for it in filtered_line
                )
                if avg_len < 1.7 and single_frac > 0.6 and not is_spaced_cyr_caps:
                    continue

        clean_lines[key] = filtered_line

    # 3. Drop isolated 1-2 char non-numeric hallucinations standing alone in a block
    blocks: dict[int, list[tuple[int, list[OcrWord]]]] = {}
    for (bno, lno), lw in clean_lines.items():
        blocks.setdefault(bno, []).append((lno, lw))

    result: list[OcrWord] = []
    for bno in sorted(blocks):
        blk_lines = blocks[bno]
        if strict and len(blk_lines) == 1 and len(blk_lines[0][1]) == 1:
            sole = blk_lines[0][1][0]
            alnum_part = "".join(c for c in sole.text if c.isalnum())
            if len(alnum_part) <= 2 and not (alnum_part.isdigit() or alnum_part in _ROMAN_NUMERALS):
                continue
        for _lno, lw in blk_lines:
            result.extend(lw)
    return result


def _words_to_plain_text(words: list[OcrWord]) -> str:
    """Reconstruct readable paragraphs and lines from sorted OcrWord entries."""
    if not words:
        return ""
    blocks: dict[int, dict[int, list[OcrWord]]] = {}
    for w in words:
        blocks.setdefault(w.block_no, {}).setdefault(w.line_no, []).append(w)

    para_texts: list[str] = []
    for b_idx in sorted(blocks):
        lines_map = blocks[b_idx]
        line_strs: list[str] = []
        for l_idx in sorted(lines_map):
            sorted_words = sorted(lines_map[l_idx], key=lambda item: (item.nx0, item.word_no))
            joined = " ".join(w.text for w in sorted_words if w.text).strip()
            if joined:
                line_strs.append(joined)
        if line_strs:
            para_texts.append("\n".join(line_strs))
    return "\n\n".join(para_texts)


_WINOCR_WORKER_PS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.DataWriter, Windows.Foundation, ContentType=WindowsRuntime]

[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -like 'IAsyncOperation*'
})[0]
function Await($op, $type) {
    $m = $asTaskGeneric.MakeGenericMethod($type)
    $t = $m.Invoke($null, @($op))
    $t.Wait()
    return $t.Result
}

$langTag = if ($args.Count -gt 0 -and $args[0]) { $args[0] } else { 'ru' }
$eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage((New-Object Windows.Globalization.Language($langTag)))
if ($null -eq $eng) {
    Write-Output ('ERR:Language not available: ' + $langTag)
    [Console]::Out.Flush()
    exit 2
}

Write-Output 'READY'
[Console]::Out.Flush()

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line -or $line -eq 'EXIT') { break }
    $path = $line.Trim()
    if (-not $path) { continue }
    $stream = $null
    $writer = $null
    $bmp = $null
    try {
        $bytes = [System.IO.File]::ReadAllBytes($path)
        $stream = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
        $writer = New-Object Windows.Storage.Streams.DataWriter($stream)
        $writer.WriteBytes($bytes)
        $null = Await ($writer.StoreAsync()) ([uint32])
        $stream.Seek(0)
        $dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Await ($eng.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
        $linesOut = New-Object System.Collections.ArrayList
        foreach ($ln in $res.Lines) {
            $wordsOut = New-Object System.Collections.ArrayList
            foreach ($wd in $ln.Words) {
                $r = $wd.BoundingRect
                $null = $wordsOut.Add(@{
                    x = [double]$r.X
                    y = [double]$r.Y
                    w = [double]$r.Width
                    h = [double]$r.Height
                    t = [string]$wd.Text
                })
            }
            $null = $linesOut.Add(@{ words = $wordsOut })
        }
        $payload = @{ w = [int]$bmp.PixelWidth; h = [int]$bmp.PixelHeight; lines = $linesOut }
        Write-Output (ConvertTo-Json $payload -Depth 6 -Compress)
    } catch {
        Write-Output ('{"err":' + (ConvertTo-Json $_.Exception.Message -Compress) + '}')
    } finally {
        if ($null -ne $bmp) { $bmp.Dispose() }
        if ($null -ne $writer) { $writer.Dispose() }
        if ($null -ne $stream) { $stream.Dispose() }
        [Console]::Out.Flush()
    }
}
"""


class _WindowsOcrSession:
    """Persistent PowerShell worker hosting Windows.Media.Ocr.OcrEngine across multiple pages."""

    def __init__(self, win_lang: str = "ru", lang_filter: str = "rus") -> None:
        self.win_lang = win_lang
        self.lang_filter = lang_filter
        self._tmp: tempfile.TemporaryDirectory | None = None
        self._proc: subprocess.Popen | None = None

    def __enter__(self) -> _WindowsOcrSession:
        self._tmp = tempfile.TemporaryDirectory(prefix="winocr_sess_", ignore_cleanup_errors=True)
        work = Path(self._tmp.name)
        ps_path = work / "worker.ps1"
        ps_path.write_text(_WINOCR_WORKER_PS.strip(), encoding="utf-8")

        kwargs: dict = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        self._proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_path), self.win_lang],
            **kwargs,
        )
        ready = self._proc.stdout.readline().strip() if self._proc.stdout else ""
        if ready != "READY":
            err_out = ""
            if self._proc.stderr:
                try:
                    err_out = self._proc.stderr.read().strip()
                except Exception:
                    pass
            self.close()
            raise RuntimeError(tr("Не удалось запустить Windows OCR ({lang}): {err}", lang=self.win_lang, err=ready or err_out))
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.poll() is None and proc.stdin is not None:
                    proc.stdin.write("EXIT\n")
                    proc.stdin.flush()
                    proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception:
                        pass
        if self._tmp is not None:
            try:
                self._tmp.cleanup()
            except Exception:
                pass
            self._tmp = None

    def recognize_pil(self, img: Image.Image, apply_filter: bool = True) -> tuple[list[OcrWord], str]:
        if self._proc is None or self._proc.poll() is not None or self._tmp is None:
            raise RuntimeError(tr("Сессия Windows OCR не активна."))

        rgb = img.convert("RGB")
        max_dim = max(rgb.width, rgb.height)
        if max_dim > 3200:
            k = 3200.0 / max_dim
            rgb = rgb.resize(
                (max(64, int(round(rgb.width * k))), max(64, int(round(rgb.height * k)))),
                Image.Resampling.LANCZOS,
            )

        png_path = Path(self._tmp.name) / "page.png"
        rgb.save(str(png_path), format="PNG", compress_level=1)

        assert self._proc.stdin is not None and self._proc.stdout is not None
        self._proc.stdin.write(f"{png_path}\n")
        self._proc.stdin.flush()
        raw_line = self._proc.stdout.readline()
        if not raw_line:
            raise RuntimeError(tr("Воркер Windows OCR неожиданно завершил работу."))

        data = json.loads(raw_line)
        if "err" in data:
            raise RuntimeError(tr("Ошибка Windows OCR: {err}", err=data['err']))

        pw = max(1.0, float(data.get("w") or rgb.width))
        ph = max(1.0, float(data.get("h") or rgb.height))
        raw_lines = data.get("lines") or []
        if isinstance(raw_lines, dict):
            raw_lines = [raw_lines]

        # Build line records first so we can group into paragraph blocks by vertical gap
        parsed_lines: list[tuple[float, float, list[dict]]] = []
        line_heights: list[float] = []
        for ln in raw_lines:
            wds = ln.get("words") or []
            if isinstance(wds, dict):
                wds = [wds]
            valid_wds = [w for w in wds if str(w.get("t", "")).strip()]
            if not valid_wds:
                continue
            y_min = min(float(w["y"]) for w in valid_wds)
            y_max = max(float(w["y"]) + float(w["h"]) for w in valid_wds)
            parsed_lines.append((y_min, y_max, valid_wds))
            line_heights.append(max(4.0, y_max - y_min))

        if not parsed_lines:
            return [], ""

        parsed_lines.sort(key=lambda item: item[0])
        avg_lh = sum(line_heights) / max(1, len(line_heights))

        words: list[OcrWord] = []
        block_no = 0
        prev_y_max = parsed_lines[0][1]
        for l_idx, (y_min, y_max, wds) in enumerate(parsed_lines):
            if l_idx > 0 and (y_min - prev_y_max) > 1.45 * avg_lh:
                block_no += 1
            prev_y_max = max(prev_y_max, y_max)

            for w_idx, w in enumerate(sorted(wds, key=lambda item: float(item["x"]))):
                txt = str(w.get("t", "")).strip()
                if not txt:
                    continue
                nx0 = max(0.0, min(1.0, float(w["x"]) / pw))
                ny0 = max(0.0, min(1.0, float(w["y"]) / ph))
                nx1 = max(0.0, min(1.0, (float(w["x"]) + float(w["w"])) / pw))
                ny1 = max(0.0, min(1.0, (float(w["y"]) + float(w["h"])) / ph))
                if nx1 > nx0 and ny1 > ny0:
                    words.append(
                        OcrWord(
                            nx0=nx0,
                            ny0=ny0,
                            nx1=nx1,
                            ny1=ny1,
                            text=txt,
                            block_no=block_no,
                            line_no=l_idx,
                            word_no=w_idx,
                        )
                    )

        if not apply_filter:
            return words, _words_to_plain_text(words)
        filtered, _stats = smart_clean_ocr_words(words, rgb_arr=np.asarray(rgb), lang=self.lang_filter, strict=True)
        return filtered, _words_to_plain_text(filtered)


def _tesseract_ocr_pixmap(
    pix: pymupdf.Pixmap,
    lang: str = "rus",
    preprocess: bool = True,
    apply_filter: bool = True,
) -> tuple[list[OcrWord], str]:
    tess_dir = get_bundled_tessdata_dir()
    if not tess_dir.exists():
        raise RuntimeError(tr("Не найдены языковые модели OCR в {path}", path=tess_dir))

    parts = [p.strip() for p in lang.split("+") if p.strip()]
    for part in parts:
        if not (tess_dir / f"{part}.traineddata").is_file():
            raise RuntimeError(tr("Не найден языковой файл {part}.traineddata в {path}", part=part, path=tess_dir))

    work_pix = pix
    if work_pix.alpha:
        work_pix = pymupdf.Pixmap(pymupdf.csRGB, work_pix)
    elif work_pix.colorspace is not None and work_pix.colorspace.n != 3:
        work_pix = pymupdf.Pixmap(pymupdf.csRGB, work_pix)

    if preprocess:
        pil = Image.frombytes("RGB", (work_pix.width, work_pix.height), work_pix.samples)
        proc = _preprocess_pil_for_ocr(pil)
        if proc is not pil:
            work_pix = pymupdf.Pixmap(pymupdf.csRGB, proc.width, proc.height, proc.tobytes(), False)

    tess_path = _get_ascii_safe_tessdata_path(tess_dir)
    ocr_bytes = work_pix.pdfocr_tobytes(compress=False, language=lang, tessdata=tess_path)

    ocr_pdf = pymupdf.open(stream=ocr_bytes, filetype="pdf")
    try:
        if len(ocr_pdf) == 0:
            return [], ""
        page = ocr_pdf[0]
        pw = max(1.0, float(page.rect.width))
        ph = max(1.0, float(page.rect.height))
        raw_words = page.get_text("words", sort=True)
        out: list[OcrWord] = []
        for item in raw_words:
            x0, y0, x1, y1, txt, bno, lno, wno = item[:8]
            word = str(txt).strip()
            if not word:
                continue
            nx0 = max(0.0, min(1.0, float(x0) / pw))
            ny0 = max(0.0, min(1.0, float(y0) / ph))
            nx1 = max(0.0, min(1.0, float(x1) / pw))
            ny1 = max(0.0, min(1.0, float(y1) / ph))
            if nx1 > nx0 and ny1 > ny0:
                out.append(
                    OcrWord(
                        nx0=nx0,
                        ny0=ny0,
                        nx1=nx1,
                        ny1=ny1,
                        text=word,
                        block_no=int(bno),
                        line_no=int(lno),
                        word_no=int(wno),
                    )
                )
        if not apply_filter:
            return out, _words_to_plain_text(out)
        rgb_arr = np.frombuffer(work_pix.samples, dtype=np.uint8).reshape(work_pix.height, work_pix.width, 3)
        filtered, _stats = smart_clean_ocr_words(out, rgb_arr=rgb_arr, lang=lang, strict=True)
        return filtered, _words_to_plain_text(filtered)
    finally:
        ocr_pdf.close()


def _has_bundled_tessdata(lang: str) -> bool:
    tess_dir = get_bundled_tessdata_dir()
    if not tess_dir.exists():
        return False
    parts = [p.strip() for p in lang.split("+") if p.strip()]
    return bool(parts) and all((tess_dir / f"{part}.traineddata").is_file() for part in parts)


def _make_rescue_crop_ocr_fn(
    resolved_eng: str,
    lang: str,
    win_session: _WindowsOcrSession | None = None,
):
    """Return a fast crop-OCR callable prioritizing the complementary OCR engine."""
    use_tess = (resolved_eng == "winocr" and _has_bundled_tessdata(lang)) or (
        resolved_eng == "tesseract" and win_session is None and _has_bundled_tessdata(lang)
    )

    def _crop_fn(pil_img: Image.Image) -> list[OcrWord]:
        if use_tess:
            rgb_pil = pil_img.convert("RGB")
            pix = pymupdf.Pixmap(pymupdf.csRGB, rgb_pil.width, rgb_pil.height, rgb_pil.tobytes(), False)
            wds, _ = _tesseract_ocr_pixmap(pix, lang=lang, preprocess=False, apply_filter=False)
            return wds
        if win_session is not None:
            wds, _ = win_session.recognize_pil(pil_img, apply_filter=False)
            return wds
        return []

    return _crop_fn


def _run_ocr_on_rgb_with_smart_pipeline(
    rgb_arr: np.ndarray,
    lang: str,
    resolved_eng: str,
    runtime_lang: str,
    win_session: _WindowsOcrSession | None,
    smart_clean: bool = True,
    smart_rescue: bool = True,
) -> tuple[list[OcrWord], str, dict]:
    """Run primary OCR engine, apply library-aware smart cleanup, and rescue missed regions."""
    arr = np.ascontiguousarray(rgb_arr[:, :, :3], dtype=np.uint8)
    h, w, _ = arr.shape
    if resolved_eng == "winocr":
        if win_session is not None:
            raw_words, _ = win_session.recognize_pil(Image.fromarray(arr, mode="RGB"), apply_filter=False)
        else:
            with _WindowsOcrSession(win_lang=runtime_lang, lang_filter=lang) as sess:
                raw_words, _ = sess.recognize_pil(Image.fromarray(arr, mode="RGB"), apply_filter=False)
    else:
        pix = pymupdf.Pixmap(pymupdf.csRGB, w, h, arr.tobytes(), False)
        raw_words, _ = _tesseract_ocr_pixmap(pix, lang=runtime_lang, preprocess=True, apply_filter=False)

    removed_garbage = 0
    protected_codes = 0
    rescued_words = 0

    if smart_clean:
        words, c_stats = smart_clean_ocr_words(raw_words, rgb_arr=arr, lang=lang, strict=True)
        removed_garbage = c_stats.removed_count
        protected_codes = c_stats.protected_codes_count
    else:
        words = _filter_ocr_noise_words(raw_words, lang=lang, strict=(resolved_eng == "tesseract"))

    if smart_rescue:
        crop_fn = _make_rescue_crop_ocr_fn(resolved_eng, lang, win_session=win_session)
        words, r_stats = rescue_missed_text_regions(
            arr,
            words,
            lang=lang,
            primary_engine=resolved_eng,
            ocr_crop_fn=crop_fn,
        )
        rescued_words = r_stats.rescued_words

    stats = {
        "removed_garbage": removed_garbage,
        "protected_codes": protected_codes,
        "rescued_words": rescued_words,
    }
    return words, _words_to_plain_text(words), stats


def ocr_pixmap(
    pix: pymupdf.Pixmap,
    lang: str = "rus",
    preprocess: bool = True,
    engine: str = "auto",
    win_session: _WindowsOcrSession | None = None,
    smart_clean: bool = True,
    smart_rescue: bool = True,
) -> tuple[list[OcrWord], str]:
    """Recognize text words and reconstruct plain text from a PyMuPDF Pixmap."""
    pil = _pixmap_to_rgb_pil(pix)
    arr = np.asarray(pil, dtype=np.uint8)
    resolved_eng, runtime_lang = _resolve_engine(engine, lang)
    if win_session is not None:
        resolved_eng = "winocr"
        runtime_lang = win_session.win_lang
    words, plain, _stats = _run_ocr_on_rgb_with_smart_pipeline(
        arr,
        lang=lang,
        resolved_eng=resolved_eng,
        runtime_lang=runtime_lang,
        win_session=win_session,
        smart_clean=smart_clean,
        smart_rescue=smart_rescue,
    )
    return words, plain


def _pixmap_to_rgb_pil(pix: pymupdf.Pixmap) -> Image.Image:
    work_pix = pix
    if work_pix.alpha or (work_pix.colorspace is not None and work_pix.colorspace.n != 3):
        work_pix = pymupdf.Pixmap(pymupdf.csRGB, work_pix)
    return Image.frombytes("RGB", (work_pix.width, work_pix.height), work_pix.samples)


def ocr_rgb_array(
    rgb_arr: np.ndarray,
    lang: str = "rus",
    preprocess: bool = True,
    engine: str = "auto",
    win_session: _WindowsOcrSession | None = None,
    smart_clean: bool = True,
    smart_rescue: bool = True,
) -> tuple[list[OcrWord], str]:
    """Recognize text from an RGB numpy array (H, W, 3)."""
    arr = np.ascontiguousarray(rgb_arr[:, :, :3], dtype=np.uint8)
    resolved_eng, runtime_lang = _resolve_engine(engine, lang)
    if win_session is not None:
        resolved_eng = "winocr"
        runtime_lang = win_session.win_lang
    words, plain, _stats = _run_ocr_on_rgb_with_smart_pipeline(
        arr,
        lang=lang,
        resolved_eng=resolved_eng,
        runtime_lang=runtime_lang,
        win_session=win_session,
        smart_clean=smart_clean,
        smart_rescue=smart_rescue,
    )
    return words, plain


def ocr_pil_image(
    img: Image.Image,
    lang: str = "rus",
    preprocess: bool = True,
    engine: str = "auto",
    win_session: _WindowsOcrSession | None = None,
    smart_clean: bool = True,
    smart_rescue: bool = True,
) -> tuple[list[OcrWord], str]:
    """Recognize text from a PIL Image."""
    rgb = img.convert("RGB")
    arr = np.asarray(rgb, dtype=np.uint8)
    return ocr_rgb_array(
        arr,
        lang=lang,
        preprocess=preprocess,
        engine=engine,
        win_session=win_session,
        smart_clean=smart_clean,
        smart_rescue=smart_rescue,
    )


def _get_cyrillic_font_path() -> str:
    for name in ("segoeui.ttf", "arial.ttf", "times.ttf"):
        p = WINDOWS_FONTS_DIR / name
        if p.exists():
            return str(p)
    return ""


def _write_ocr_words_to_pdf_page(page: pymupdf.Page, words: list[OcrWord], ocr_font: pymupdf.Font) -> None:
    """Embed invisible searchable/selectable OCR text onto a PDF page using a shared Font."""
    if not words:
        return
    pw_pt = float(page.rect.width)
    ph_pt = float(page.rect.height)
    tw = pymupdf.TextWriter(page.rect)
    appended = False
    for w in words:
        box_w = max(2.0, (w.nx1 - w.nx0) * pw_pt)
        box_h = max(4.0, (w.ny1 - w.ny0) * ph_pt)
        fs = max(4.0, min(48.0, box_h * 0.86))
        try:
            measured = ocr_font.text_length(w.text, fontsize=fs)
            if measured > box_w * 1.05 and measured > 0.1:
                fs = max(3.5, fs * (box_w / measured))
        except Exception:
            pass
        pt = pymupdf.Point(w.nx0 * pw_pt, w.ny1 * ph_pt - box_h * 0.14)
        try:
            tw.append(pt, w.text, font=ocr_font, fontsize=fs)
            appended = True
        except Exception:
            pass
    if appended:
        tw.write_text(page, render_mode=3)


def _clamp_dpi_for_page(pw_pt: float, ph_pt: float, dpi: int, max_side_px: int) -> int:
    max_pt = max(1.0, max(pw_pt, ph_pt))
    est_px = max_pt * dpi / 72.0
    if est_px <= max_side_px:
        return max(72, dpi)
    return max(72, int(max_side_px * 72.0 / max_pt))


def ocr_pdf_document(
    src_path: Path,
    dst_path: Path,
    page_indices: list[int],
    lang: str = "rus",
    dpi: int = 220,
    skip_existing_text: bool = True,
    replace_existing_text: bool = False,
    progress_cb: ProgressCallback = None,
    cancel_event: threading.Event | None = None,
    defer_replace: bool = False,
    engine: str = "auto",
    smart_clean: bool = True,
    smart_rescue: bool = True,
) -> dict:
    """
    Run OCR on selected pages of a PDF and embed an invisible searchable text layer
    without re-encoding original page images or vectors.
    """
    src = Path(src_path).resolve()
    dst = Path(dst_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)

    resolved_eng, runtime_lang = _resolve_engine(engine, lang)
    font_path = _get_cyrillic_font_path()
    ocr_font = pymupdf.Font(fontfile=font_path) if font_path else pymupdf.Font("helv")

    doc = pymupdf.open(str(src))
    tmp_path: Path | None = None
    win_sess: _WindowsOcrSession | None = None
    processed_pages = 0
    skipped_pages = 0
    total_words = 0
    removed_garbage = 0
    protected_codes = 0
    rescued_words = 0

    try:
        valid_indices = [i for i in page_indices if 0 <= i < len(doc)]
        total = len(valid_indices)
        total_steps = total + 2

        if resolved_eng == "winocr" and total > 0:
            win_sess = _WindowsOcrSession(win_lang=runtime_lang, lang_filter=lang).__enter__()

        for step_idx, pg_idx in enumerate(valid_indices):
            if cancel_event is not None and cancel_event.is_set():
                raise OcrCancelled(tr("Распознавание отменено пользователем"))

            if progress_cb:
                progress_cb(step_idx + 1, total_steps, tr("OCR стр. {page} ({cur} из {total})...", page=pg_idx + 1, cur=step_idx + 1, total=total))

            page = doc[pg_idx]
            existing_txt = page.get_text("text").strip()
            if skip_existing_text and len(existing_txt) >= 20:
                skipped_pages += 1
                continue

            if replace_existing_text and existing_txt:
                page.add_redact_annot(page.rect)
                page.apply_redactions(
                    images=pymupdf.PDF_REDACT_IMAGE_NONE,
                    graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                    text=pymupdf.PDF_REDACT_TEXT_REMOVE,
                )

            eff_dpi = _clamp_dpi_for_page(float(page.rect.width), float(page.rect.height), dpi, 3200)
            pix = page.get_pixmap(dpi=eff_dpi, colorspace=pymupdf.csRGB)
            rgb_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
            words, _plain, p_stats = _run_ocr_on_rgb_with_smart_pipeline(
                rgb_arr,
                lang=lang,
                resolved_eng=resolved_eng,
                runtime_lang=runtime_lang,
                win_session=win_sess,
                smart_clean=smart_clean,
                smart_rescue=smart_rescue,
            )

            if cancel_event is not None and cancel_event.is_set():
                raise OcrCancelled(tr("Распознавание отменено пользователем"))

            if words:
                _write_ocr_words_to_pdf_page(page, words, ocr_font)
                total_words += len(words)
            removed_garbage += int(p_stats.get("removed_garbage", 0))
            protected_codes += int(p_stats.get("protected_codes", 0))
            rescued_words += int(p_stats.get("rescued_words", 0))
            processed_pages += 1

        if cancel_event is not None and cancel_event.is_set():
            raise OcrCancelled(tr("Распознавание отменено пользователем"))

        if progress_cb:
            progress_cb(total + 1, total_steps, tr("Оптимизация шрифтов и запись PDF..."))

        if processed_pages > 0:
            try:
                doc.subset_fonts()
            except Exception:
                pass

        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_ocr_pdf_", suffix=".pdf", dir=str(dst.parent))
        os.close(fd)
        tmp_path = Path(tmp_name)
        doc.save(str(tmp_path), garbage=1, deflate=False)
        doc.close()

        if cancel_event is not None and cancel_event.is_set():
            raise OcrCancelled(tr("Распознавание отменено пользователем"))

        if progress_cb:
            progress_cb(total_steps, total_steps, tr("Готово!"))

        result = {
            "processed_pages": processed_pages,
            "skipped_pages": skipped_pages,
            "total_words": total_words,
            "removed_garbage": removed_garbage,
            "protected_codes": protected_codes,
            "rescued_words": rescued_words,
            "dst_path": str(dst),
            "temp_path": "",
        }
        if defer_replace:
            result["temp_path"] = str(tmp_path)
            tmp_path = None
        else:
            os.replace(str(tmp_path), str(dst))
            tmp_path = None
        return result
    finally:
        if win_sess is not None:
            win_sess.close()
        try:
            if not doc.is_closed:
                doc.close()
        except Exception:
            pass
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def build_djvu_txt_sexpr(pw: int, ph: int, words: list[OcrWord]) -> str:
    """Build a djvused set-txt S-expression converting top-left [0..1] boxes to bottom-left pixel coords."""
    pw = max(1, int(pw))
    ph = max(1, int(ph))
    if not words:
        return f"(page 0 0 {pw} {ph})"

    grouped: dict[tuple[int, int], list[OcrWord]] = {}
    for w in words:
        grouped.setdefault((w.block_no, w.line_no), []).append(w)

    line_blocks: list[str] = []
    for key in sorted(grouped):
        line_words = sorted(grouped[key], key=lambda item: (item.nx0, item.word_no))
        word_sexprs: list[str] = []
        lx0, ly_bot, lx1, ly_top = pw, ph, 0, 0
        for w in line_words:
            x0 = max(0, min(pw - 1, int(round(w.nx0 * pw))))
            x1 = max(x0 + 1, min(pw, int(round(w.nx1 * pw))))
            y_bot = max(0, min(ph - 1, int(round((1.0 - w.ny1) * ph))))
            y_top = max(y_bot + 1, min(ph, int(round((1.0 - w.ny0) * ph))))
            lx0 = min(lx0, x0)
            ly_bot = min(ly_bot, y_bot)
            lx1 = max(lx1, x1)
            ly_top = max(ly_top, y_top)
            word_sexprs.append(f'    (word {x0} {y_bot} {x1} {y_top} "{djvu_escape_str(w.text)}")')
        if word_sexprs:
            line_blocks.append(f"  (line {lx0} {ly_bot} {lx1} {ly_top}\n" + "\n".join(word_sexprs) + ")")

    if not line_blocks:
        return f"(page 0 0 {pw} {ph})"
    return f"(page 0 0 {pw} {ph}\n" + "\n".join(line_blocks) + "\n)"


def _compute_djvu_ocr_render_size(pw_px: int, ph_px: int, native_dpi: int, target_dpi: int) -> tuple[int, int]:
    """Compute proportional pixel dimensions clamped to [600..3200] max side for crisp DjVu OCR."""
    base_dpi = max(72, int(native_dpi or 300))
    scale = float(target_dpi) / float(base_dpi)
    rw = int(round(pw_px * scale))
    rh = int(round(ph_px * scale))
    max_dim = max(1, max(rw, rh))
    if max_dim < 600:
        k = 600.0 / max_dim
        rw, rh = int(round(rw * k)), int(round(rh * k))
    elif max_dim > 3200:
        k = 3200.0 / max_dim
        rw, rh = int(round(rw * k)), int(round(rh * k))
    return max(100, rw), max(100, rh)


def ocr_djvu_document(
    src_path: Path,
    dst_path: Path,
    page_indices: list[int],
    lang: str = "rus",
    dpi: int = 220,
    skip_existing_text: bool = True,
    progress_cb: ProgressCallback = None,
    cancel_event: threading.Event | None = None,
    defer_replace: bool = False,
    engine: str = "auto",
    smart_clean: bool = True,
    smart_rescue: bool = True,
) -> dict:
    """
    Run OCR on selected pages of a DJVU file and inject exact word coordinates into
    its hidden searchable/selectable text layer via a batched djvused script.
    """
    src = Path(src_path).resolve()
    dst = Path(dst_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)

    resolved_eng, runtime_lang = _resolve_engine(engine, lang)
    tmp_dst_path: Path | None = None
    win_sess: _WindowsOcrSession | None = None
    processed_pages = 0
    skipped_pages = 0
    total_words = 0
    removed_garbage = 0
    protected_codes = 0
    rescued_words = 0

    try:
        with tempfile.TemporaryDirectory(prefix="djvu_ocr_batch_", ignore_cleanup_errors=True) as td:
            work = Path(td)
            ascii_file = work / "doc.djvu"
            shutil.copy2(src, ascii_file)

            djvu_doc = DjVuDocument(ascii_file)
            ocr_scripts: dict[int, str] = {}
            try:
                valid_indices = [i for i in page_indices if 0 <= i < djvu_doc.page_count]
                total = len(valid_indices)
                total_steps = total + 2

                if resolved_eng == "winocr" and total > 0:
                    win_sess = _WindowsOcrSession(win_lang=runtime_lang, lang_filter=lang).__enter__()

                for step_idx, pg_idx in enumerate(valid_indices):
                    if cancel_event is not None and cancel_event.is_set():
                        raise OcrCancelled(tr("Распознавание отменено пользователем"))

                    if progress_cb:
                        progress_cb(step_idx + 1, total_steps, tr("OCR стр. {page} ({cur} из {total})...", page=pg_idx + 1, cur=step_idx + 1, total=total))

                    if skip_existing_text:
                        existing_words = djvu_doc.get_page_words(pg_idx, crop_margins=False)
                        if sum(len(w[4]) for w in existing_words) >= 20:
                            skipped_pages += 1
                            continue

                    pw_px, ph_px, native_dpi = djvu_doc._get_page_pixel_info(pg_idx)
                    rw, rh = _compute_djvu_ocr_render_size(pw_px, ph_px, native_dpi, dpi)

                    rgb = djvu_doc.render_page_rgb(pg_idx, rw, rh, crop_margins=False)
                    words, _plain, p_stats = _run_ocr_on_rgb_with_smart_pipeline(
                        rgb,
                        lang=lang,
                        resolved_eng=resolved_eng,
                        runtime_lang=runtime_lang,
                        win_session=win_sess,
                        smart_clean=smart_clean,
                        smart_rescue=smart_rescue,
                    )

                    if cancel_event is not None and cancel_event.is_set():
                        raise OcrCancelled(tr("Распознавание отменено пользователем"))

                    ocr_scripts[pg_idx] = build_djvu_txt_sexpr(pw_px, ph_px, words)
                    total_words += len(words)
                    removed_garbage += int(p_stats.get("removed_garbage", 0))
                    protected_codes += int(p_stats.get("protected_codes", 0))
                    rescued_words += int(p_stats.get("rescued_words", 0))
                    processed_pages += 1
            finally:
                djvu_doc.close()

            if cancel_event is not None and cancel_event.is_set():
                raise OcrCancelled(tr("Распознавание отменено пользователем"))

            if ocr_scripts:
                if progress_cb:
                    progress_cb(len(valid_indices) + 1, len(valid_indices) + 2, tr("Запись текстового слоя в DJVU..."))

                cmds: list[str] = []
                for pg_idx in sorted(ocr_scripts):
                    cmds.append(f"select {pg_idx + 1}")
                    cmds.append(f"set-txt\n{ocr_scripts[pg_idx]}\n.")
                cmds.append("save")

                script_file = work / "apply_ocr.dsed"
                script_file.write_text("\n".join(cmds) + "\n", encoding="utf-8")
                _run_djvu_tool("djvused.exe", ["-f", str(script_file), str(ascii_file)], timeout=600)

            if cancel_event is not None and cancel_event.is_set():
                raise OcrCancelled(tr("Распознавание отменено пользователем"))

            fd, tmp_name = tempfile.mkstemp(prefix=".tmp_ocr_djvu_", suffix=".djvu", dir=str(dst.parent))
            os.close(fd)
            tmp_dst_path = Path(tmp_name)
            shutil.copy2(ascii_file, tmp_dst_path)

            if progress_cb:
                progress_cb(len(valid_indices) + 2, len(valid_indices) + 2, tr("Готово!"))

            result = {
                "processed_pages": processed_pages,
                "skipped_pages": skipped_pages,
                "total_words": total_words,
                "removed_garbage": removed_garbage,
                "protected_codes": protected_codes,
                "rescued_words": rescued_words,
                "dst_path": str(dst),
                "temp_path": "",
            }
            if defer_replace:
                result["temp_path"] = str(tmp_dst_path)
                tmp_dst_path = None
            else:
                os.replace(str(tmp_dst_path), str(dst))
                tmp_dst_path = None
            return result
    finally:
        if win_sess is not None:
            win_sess.close()
        if tmp_dst_path is not None:
            tmp_dst_path.unlink(missing_ok=True)


def _find_newly_rescued_words(merged: list[OcrWord], base: list[OcrWord]) -> list[OcrWord]:
    """Return words present in merged that did not exist in base."""
    base_sig = {(w.text, round(w.nx0, 4), round(w.ny0, 4), round(w.nx1, 4), round(w.ny1, 4)) for w in base}
    out: list[OcrWord] = []
    for w in merged:
        sig = (w.text, round(w.nx0, 4), round(w.ny0, 4), round(w.nx1, 4), round(w.ny1, 4))
        if sig not in base_sig:
            out.append(w)
    return out


def smart_fix_pdf_document(
    src_path: Path,
    dst_path: Path,
    page_indices: list[int],
    lang: str = "rus",
    dpi: int = 220,
    smart_clean: bool = True,
    smart_rescue: bool = True,
    progress_cb: ProgressCallback = None,
    cancel_event: threading.Event | None = None,
    defer_replace: bool = False,
    engine: str = "auto",
) -> dict:
    """
    Post-OCR smart cleanup & missed-text rescue on an existing PDF without re-encoding images
    and without removing visible native vector text.
    """
    src = Path(src_path).resolve()
    dst = Path(dst_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)

    resolved_eng, runtime_lang = _resolve_engine(engine, lang)
    font_path = _get_cyrillic_font_path()
    ocr_font = pymupdf.Font(fontfile=font_path) if font_path else pymupdf.Font("helv")

    doc = pymupdf.open(str(src))
    tmp_path: Path | None = None
    win_sess: _WindowsOcrSession | None = None
    processed_pages = 0
    modified_pages = 0
    total_words = 0
    removed_garbage = 0
    protected_codes = 0
    rescued_words = 0

    try:
        valid_indices = [i for i in page_indices if 0 <= i < len(doc)]
        total = len(valid_indices)
        total_steps = total + 2

        if resolved_eng == "winocr" and total > 0 and smart_rescue:
            win_sess = _WindowsOcrSession(win_lang=runtime_lang, lang_filter=lang).__enter__()
        rescue_fn = _make_rescue_crop_ocr_fn(resolved_eng, lang, win_session=win_sess) if smart_rescue else None

        for step_idx, pg_idx in enumerate(valid_indices):
            if cancel_event is not None and cancel_event.is_set():
                raise OcrCancelled(tr("Операция отменена пользователем"))

            if progress_cb:
                progress_cb(step_idx + 1, total_steps, tr("Умная коррекция стр. {page} ({cur} из {total})...", page=pg_idx + 1, cur=step_idx + 1, total=total))

            page = doc[pg_idx]
            pw_pt = max(1.0, float(page.rect.width))
            ph_pt = max(1.0, float(page.rect.height))

            traces = page.get_texttrace()
            has_visible_text = any(tr.get("type", 0) != 3 and tr.get("chars") for tr in traces)
            invis_rects = [pymupdf.Rect(tr["bbox"]) for tr in traces if tr.get("type", 0) == 3 and tr.get("chars")]
            vis_rects = [pymupdf.Rect(tr["bbox"]) for tr in traces if tr.get("type", 0) != 3 and tr.get("chars")]

            raw_words = page.get_text("words", sort=True)
            existing_words: list[OcrWord] = []
            for item in raw_words:
                x0, y0, x1, y1, txt = item[:5]
                word_txt = str(txt).strip()
                if not word_txt:
                    continue
                nx0 = max(0.0, min(1.0, float(x0) / pw_pt))
                ny0 = max(0.0, min(1.0, float(y0) / ph_pt))
                nx1 = max(0.0, min(1.0, float(x1) / pw_pt))
                ny1 = max(0.0, min(1.0, float(y1) / ph_pt))
                if nx1 > nx0 and ny1 > ny0:
                    existing_words.append(
                        OcrWord(nx0=nx0, ny0=ny0, nx1=nx1, ny1=ny1, text=word_txt)
                    )
            existing_words = regroup_ocr_words(existing_words)

            eff_dpi = _clamp_dpi_for_page(pw_pt, ph_pt, dpi, 3200)
            pix = page.get_pixmap(dpi=eff_dpi, colorspace=pymupdf.csRGB)
            rgb_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)

            c_stats = SmartCleanStats(kept_count=len(existing_words))
            cleaned = existing_words
            if smart_clean and existing_words:
                cleaned, c_stats = smart_clean_ocr_words(existing_words, rgb_arr=rgb_arr, lang=lang, strict=True)

            r_stats = SmartRescueStats()
            merged = cleaned
            if smart_rescue and rescue_fn is not None:
                merged, r_stats = rescue_missed_text_regions(
                    rgb_arr,
                    cleaned,
                    lang=lang,
                    primary_engine=resolved_eng,
                    ocr_crop_fn=rescue_fn,
                )

            if cancel_event is not None and cancel_event.is_set():
                raise OcrCancelled(tr("Операция отменена пользователем"))

            removed_this_page = c_stats.removed_count
            rescued_this_page = r_stats.rescued_words
            protected_codes += c_stats.protected_codes_count

            if has_visible_text:
                # Preserve all visible native text; redact only invisible (type==3) garbage boxes
                cleaned_sig = {(w.text, round(w.nx0, 4), round(w.ny0, 4), round(w.nx1, 4), round(w.ny1, 4)) for w in cleaned}
                removed_words = [
                    w for w in existing_words
                    if (w.text, round(w.nx0, 4), round(w.ny0, 4), round(w.nx1, 4), round(w.ny1, 4)) not in cleaned_sig
                ]
                redacted_cnt = 0
                for rw in removed_words:
                    wrect = pymupdf.Rect(rw.nx0 * pw_pt, rw.ny0 * ph_pt, rw.nx1 * pw_pt, rw.ny1 * ph_pt)
                    if any(wrect.intersects(ir) for ir in invis_rects) and not any(wrect.intersects(vr) for vr in vis_rects):
                        page.add_redact_annot(wrect)
                        redacted_cnt += 1
                if redacted_cnt > 0:
                    page.apply_redactions(
                        images=pymupdf.PDF_REDACT_IMAGE_NONE,
                        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
                    )
                rescued_only = _find_newly_rescued_words(merged, cleaned) if rescued_this_page > 0 else []
                if rescued_only:
                    _write_ocr_words_to_pdf_page(page, rescued_only, ocr_font)
                actual_removed = redacted_cnt
                page_changed = actual_removed > 0 or bool(rescued_only)
                total_words += max(0, len(existing_words) - actual_removed) + len(rescued_only)
                removed_garbage += actual_removed
                rescued_words += len(rescued_only)
            else:
                page_changed = removed_this_page > 0 or rescued_this_page > 0
                if page_changed:
                    if existing_words:
                        page.add_redact_annot(page.rect)
                        page.apply_redactions(
                            images=pymupdf.PDF_REDACT_IMAGE_NONE,
                            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                            text=pymupdf.PDF_REDACT_TEXT_REMOVE,
                        )
                    if merged:
                        _write_ocr_words_to_pdf_page(page, merged, ocr_font)
                total_words += len(merged)
                removed_garbage += removed_this_page
                rescued_words += rescued_this_page

            if page_changed:
                modified_pages += 1
            processed_pages += 1

        if cancel_event is not None and cancel_event.is_set():
            raise OcrCancelled(tr("Операция отменена пользователем"))

        if progress_cb:
            progress_cb(total + 1, total_steps, tr("Оптимизация шрифтов и запись PDF..."))

        if modified_pages > 0:
            try:
                doc.subset_fonts()
            except Exception:
                pass

        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_fix_pdf_", suffix=".pdf", dir=str(dst.parent))
        os.close(fd)
        tmp_path = Path(tmp_name)
        doc.save(str(tmp_path), garbage=1, deflate=False)
        doc.close()

        if progress_cb:
            progress_cb(total_steps, total_steps, tr("Готово!"))

        result = {
            "processed_pages": processed_pages,
            "modified_pages": modified_pages,
            "skipped_pages": 0,
            "total_words": total_words,
            "removed_garbage": removed_garbage,
            "protected_codes": protected_codes,
            "rescued_words": rescued_words,
            "dst_path": str(dst),
            "temp_path": "",
        }
        if defer_replace:
            result["temp_path"] = str(tmp_path)
            tmp_path = None
        else:
            os.replace(str(tmp_path), str(dst))
            tmp_path = None
        return result
    finally:
        if win_sess is not None:
            win_sess.close()
        try:
            if not doc.is_closed:
                doc.close()
        except Exception:
            pass
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def smart_fix_djvu_document(
    src_path: Path,
    dst_path: Path,
    page_indices: list[int],
    lang: str = "rus",
    dpi: int = 220,
    smart_clean: bool = True,
    smart_rescue: bool = True,
    progress_cb: ProgressCallback = None,
    cancel_event: threading.Event | None = None,
    defer_replace: bool = False,
    engine: str = "auto",
) -> dict:
    """Post-OCR smart cleanup & missed-text rescue on an existing DJVU text layer."""
    src = Path(src_path).resolve()
    dst = Path(dst_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)

    resolved_eng, runtime_lang = _resolve_engine(engine, lang)
    tmp_dst_path: Path | None = None
    win_sess: _WindowsOcrSession | None = None
    processed_pages = 0
    modified_pages = 0
    total_words = 0
    removed_garbage = 0
    protected_codes = 0
    rescued_words = 0

    try:
        with tempfile.TemporaryDirectory(prefix="djvu_fix_batch_", ignore_cleanup_errors=True) as td:
            work = Path(td)
            ascii_file = work / "doc.djvu"
            shutil.copy2(src, ascii_file)

            djvu_doc = DjVuDocument(ascii_file)
            ocr_scripts: dict[int, str] = {}
            try:
                valid_indices = [i for i in page_indices if 0 <= i < djvu_doc.page_count]
                total = len(valid_indices)
                total_steps = total + 2

                if resolved_eng == "winocr" and total > 0 and smart_rescue:
                    win_sess = _WindowsOcrSession(win_lang=runtime_lang, lang_filter=lang).__enter__()
                rescue_fn = _make_rescue_crop_ocr_fn(resolved_eng, lang, win_session=win_sess) if smart_rescue else None

                for step_idx, pg_idx in enumerate(valid_indices):
                    if cancel_event is not None and cancel_event.is_set():
                        raise OcrCancelled(tr("Операция отменена пользователем"))

                    if progress_cb:
                        progress_cb(step_idx + 1, total_steps, tr("Умная коррекция стр. {page} ({cur} из {total})...", page=pg_idx + 1, cur=step_idx + 1, total=total))

                    raw_tuples = djvu_doc.get_page_words(pg_idx, crop_margins=False)
                    existing_words = regroup_ocr_words(
                        [OcrWord(nx0=x0, ny0=y0, nx1=x1, ny1=y1, text=txt) for x0, y0, x1, y1, txt in raw_tuples]
                    )

                    pw_px, ph_px, native_dpi = djvu_doc._get_page_pixel_info(pg_idx)
                    rw, rh = _compute_djvu_ocr_render_size(pw_px, ph_px, native_dpi, dpi)
                    rgb = djvu_doc.render_page_rgb(pg_idx, rw, rh, crop_margins=False)

                    c_stats = SmartCleanStats(kept_count=len(existing_words))
                    cleaned = existing_words
                    if smart_clean and existing_words:
                        cleaned, c_stats = smart_clean_ocr_words(existing_words, rgb_arr=rgb, lang=lang, strict=True)

                    r_stats = SmartRescueStats()
                    merged = cleaned
                    if smart_rescue and rescue_fn is not None:
                        merged, r_stats = rescue_missed_text_regions(
                            rgb,
                            cleaned,
                            lang=lang,
                            primary_engine=resolved_eng,
                            ocr_crop_fn=rescue_fn,
                        )

                    if cancel_event is not None and cancel_event.is_set():
                        raise OcrCancelled(tr("Операция отменена пользователем"))

                    protected_codes += c_stats.protected_codes_count
                    removed_garbage += c_stats.removed_count
                    rescued_words += r_stats.rescued_words
                    total_words += len(merged)

                    if c_stats.removed_count > 0 or r_stats.rescued_words > 0:
                        ocr_scripts[pg_idx] = build_djvu_txt_sexpr(pw_px, ph_px, merged)
                        modified_pages += 1
                    processed_pages += 1
            finally:
                djvu_doc.close()

            if cancel_event is not None and cancel_event.is_set():
                raise OcrCancelled(tr("Операция отменена пользователем"))

            if ocr_scripts:
                if progress_cb:
                    progress_cb(len(valid_indices) + 1, len(valid_indices) + 2, tr("Обновление текстового слоя DJVU..."))

                cmds: list[str] = []
                for pg_idx in sorted(ocr_scripts):
                    cmds.append(f"select {pg_idx + 1}")
                    cmds.append(f"set-txt\n{ocr_scripts[pg_idx]}\n.")
                cmds.append("save")

                script_file = work / "apply_fix.dsed"
                script_file.write_text("\n".join(cmds) + "\n", encoding="utf-8")
                _run_djvu_tool("djvused.exe", ["-f", str(script_file), str(ascii_file)], timeout=600)

            fd, tmp_name = tempfile.mkstemp(prefix=".tmp_fix_djvu_", suffix=".djvu", dir=str(dst.parent))
            os.close(fd)
            tmp_dst_path = Path(tmp_name)
            shutil.copy2(ascii_file, tmp_dst_path)

            if progress_cb:
                progress_cb(len(valid_indices) + 2, len(valid_indices) + 2, tr("Готово!"))

            result = {
                "processed_pages": processed_pages,
                "modified_pages": modified_pages,
                "skipped_pages": 0,
                "total_words": total_words,
                "removed_garbage": removed_garbage,
                "protected_codes": protected_codes,
                "rescued_words": rescued_words,
                "dst_path": str(dst),
                "temp_path": "",
            }
            if defer_replace:
                result["temp_path"] = str(tmp_dst_path)
                tmp_dst_path = None
            else:
                os.replace(str(tmp_dst_path), str(dst))
                tmp_dst_path = None
            return result
    finally:
        if win_sess is not None:
            win_sess.close()
        if tmp_dst_path is not None:
            tmp_dst_path.unlink(missing_ok=True)


def extract_ocr_text_from_document(
    src_path: Path,
    page_indices: list[int],
    lang: str = "rus",
    dpi: int = 220,
    progress_cb: ProgressCallback = None,
    cancel_event: threading.Event | None = None,
    engine: str = "auto",
    smart_clean: bool = True,
    smart_rescue: bool = True,
    stats_out: dict | None = None,
) -> tuple[str, int]:
    """Recognize text from PDF or DJVU pages without modifying the source file."""
    src = Path(src_path).resolve()
    fmt = detect_book_format(src)
    resolved_eng, runtime_lang = _resolve_engine(engine, lang)
    chunks: list[str] = []
    total_words = 0
    agg_stats = {"removed_garbage": 0, "protected_codes": 0, "rescued_words": 0}
    multi = len(page_indices) > 1
    win_sess: _WindowsOcrSession | None = None

    try:
        if fmt == "PDF":
            doc = pymupdf.open(str(src))
            try:
                valid = [i for i in page_indices if 0 <= i < len(doc)]
                total = len(valid)
                if resolved_eng == "winocr" and total > 0:
                    win_sess = _WindowsOcrSession(win_lang=runtime_lang, lang_filter=lang).__enter__()
                for idx, pg_idx in enumerate(valid):
                    if cancel_event is not None and cancel_event.is_set():
                        raise OcrCancelled(tr("Распознавание отменено пользователем"))
                    if progress_cb:
                        progress_cb(idx + 1, total, tr("Распознавание стр. {page} ({cur} из {total})...", page=pg_idx + 1, cur=idx + 1, total=total))
                    page = doc[pg_idx]
                    eff_dpi = _clamp_dpi_for_page(float(page.rect.width), float(page.rect.height), dpi, 3200)
                    pix = page.get_pixmap(dpi=eff_dpi, colorspace=pymupdf.csRGB)
                    rgb_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
                    words, plain, p_stats = _run_ocr_on_rgb_with_smart_pipeline(
                        rgb_arr,
                        lang=lang,
                        resolved_eng=resolved_eng,
                        runtime_lang=runtime_lang,
                        win_session=win_sess,
                        smart_clean=smart_clean,
                        smart_rescue=smart_rescue,
                    )
                    total_words += len(words)
                    for k in agg_stats:
                        agg_stats[k] += int(p_stats.get(k, 0))
                    if plain:
                        if multi:
                            chunks.append(f"=== {tr('Страница {page}', page=pg_idx + 1)} ===\n{plain}")
                        else:
                            chunks.append(plain)
            finally:
                doc.close()
        elif fmt == "DJVU":
            djvu_doc = DjVuDocument(src)
            try:
                valid = [i for i in page_indices if 0 <= i < djvu_doc.page_count]
                total = len(valid)
                if resolved_eng == "winocr" and total > 0:
                    win_sess = _WindowsOcrSession(win_lang=runtime_lang, lang_filter=lang).__enter__()
                for idx, pg_idx in enumerate(valid):
                    if cancel_event is not None and cancel_event.is_set():
                        raise OcrCancelled(tr("Распознавание отменено пользователем"))
                    if progress_cb:
                        progress_cb(idx + 1, total, tr("Распознавание стр. {page} ({cur} из {total})...", page=pg_idx + 1, cur=idx + 1, total=total))
                    pw_px, ph_px, native_dpi = djvu_doc._get_page_pixel_info(pg_idx)
                    rw, rh = _compute_djvu_ocr_render_size(pw_px, ph_px, native_dpi, dpi)
                    rgb = djvu_doc.render_page_rgb(pg_idx, rw, rh, crop_margins=False)
                    words, plain, p_stats = _run_ocr_on_rgb_with_smart_pipeline(
                        rgb,
                        lang=lang,
                        resolved_eng=resolved_eng,
                        runtime_lang=runtime_lang,
                        win_session=win_sess,
                        smart_clean=smart_clean,
                        smart_rescue=smart_rescue,
                    )
                    total_words += len(words)
                    for k in agg_stats:
                        agg_stats[k] += int(p_stats.get(k, 0))
                    if plain:
                        if multi:
                            chunks.append(f"=== {tr('Страница {page}', page=pg_idx + 1)} ===\n{plain}")
                        else:
                            chunks.append(plain)
            finally:
                djvu_doc.close()
        else:
            raise ValueError(tr("OCR поддерживается только для форматов PDF и DJVU (получен {fmt}).", fmt=fmt or src.suffix))
    finally:
        if win_sess is not None:
            win_sess.close()

    if stats_out is not None:
        stats_out.update(agg_stats)
    return "\n\n".join(chunks), total_words


def save_extracted_text_to_docx(text: str, dst_path: Path, title: str = "") -> None:
    """Save extracted OCR text into a formatted .docx document."""
    import docx

    dst = Path(dst_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    doc = docx.Document()
    if title.strip():
        doc.add_heading(title.strip(), level=1)
    for block in text.replace("\r\n", "\n").split("\n\n"):
        cleaned = block.strip()
        if cleaned:
            doc.add_paragraph(cleaned)
    doc.save(str(dst))
