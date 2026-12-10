"""Smart automatic Table of Contents generator for PDF and DJVU documents."""

from __future__ import annotations

import re
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import pymupdf
from PIL import Image

from app.config import detect_book_format
from app.editor.ocr_engine import (
    _WindowsOcrSession,
    _clamp_dpi_for_page,
    _compute_djvu_ocr_render_size,
    _resolve_engine,
    _run_ocr_on_rgb_with_smart_pipeline,
)
from app.editor.smart_ocr import OcrWord, regroup_ocr_words
from app.engine.djvu_engine import DjVuDocument
from app.i18n import tr
from app.models import TocItem

ProgressCallback = Callable[[int, int, str], None] | None


@dataclass
class VisualLine:
    """Single visual text line on a page with normalized coordinates and median glyph height."""

    page_idx: int
    text: str
    nx0: float
    ny0: float
    nx1: float
    ny1: float
    height: float
    word_count: int


@dataclass
class SmartTocResult:
    """Result returned by smart TOC generation."""

    items: list[TocItem]
    strategy_used: str  # "printed_toc" | "headings" | "none"
    summary: str
    offset_applied: int = 0


_ROMAN_SET = {
    "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X",
    "XI", "XII", "XIII", "XIV", "XV", "XVI", "XVII", "XVIII", "XIX", "XX",
    "XXI", "XXII", "XXIII", "XXIV", "XXV", "XXVI", "XXVII", "XXVIII", "XXIX", "XXX",
}
_ACRONYMS_KEEP = {"СССР", "РФ", "США", "РАН", "АН", "ББК", "УДК", "ISBN", "ISSN", "ГОСТ", "МГУ", "ООН", "ЕС"}
_ABBREV_DOT_END = ("г.", "в.", "вв.", "н. э.", "н.э.", "др.", "пр.", "ст.", "гл.", "см.", "рис.", "табл.")

_RE_TOC_BANNER = re.compile(
    r"^(?:ОГЛАВЛЕНИЕ|СОДЕРЖАНИЕ|CONTENTS|TABLE\s+OF\s+CONTENTS)\.?$",
    re.IGNORECASE,
)
_RE_TOC_ENTRY = re.compile(r"^(.*?)(?:[\.\u2026·•_\-—–]{2,}|\s+)\s*(\d{1,4})\s*$")
_RE_PAGE_FOLIO = re.compile(r"^(?:[-—–]\s*)?(?:(?:Стр\.?|стр\.?|p\.?|С\.?)\s*)?(\d{1,4})(?:\s*[-—–])?$")

_RE_PART = re.compile(
    r"^(?:ЧАСТЬ|РАЗДЕЛ|КНИГА|ТОМ|PART|SECTION|BOOK)\s+"
    r"(?:[IVXLCDM]+|\d+|ПЕРВ\w+|ВТОР\w+|ТРЕТ\w+|ЧЕТВЕРТ\w+|ПЯТ\w+|ШЕСТ\w+|СЕДЬМ\w+|ВОСЬМ\w+|ДЕВЯТ\w+|ДЕСЯТ\w+)\b",
    re.IGNORECASE,
)
_RE_CHAPTER = re.compile(
    r"^(?:ГЛАВА|ГЛ\.|CHAPTER)\s+"
    r"(?:[IVXLCDM]+|\d+|ПЕРВ\w+|ВТОР\w+|ТРЕТ\w+|ЧЕТВЕРТ\w+|ПЯТ\w+|ШЕСТ\w+|СЕДЬМ\w+|ВОСЬМ\w+|ДЕВЯТ\w+|ДЕСЯТ\w+)\b",
    re.IGNORECASE,
)
_RE_SUBSECTION = re.compile(r"^(?:§\s*\d+|ПАРАГРАФ\s+\d+|\d+\.\d+(?:\.\d+)?\.?\s+\S)", re.IGNORECASE)
_RE_FRONT_BACK = re.compile(
    r"^(?:ВВЕДЕНИЕ|ПРЕДИСЛОВИЕ|ОТ\s+АВТОРА|ОТ\s+РЕДАКЦИИ|ОТ\s+ИЗДАТЕЛЬСТВА|"
    r"ЗАКЛЮЧЕНИЕ|ПОСЛЕСЛОВИЕ|ПРИМЕЧАНИЯ|КОММЕНТАРИИ|ПРИЛОЖЕНИЕ(?:\s+[А-ЯЁA-Z0-9]+)?|ПРИЛОЖЕНИЯ|"
    r"СПИСОК\s+ЛИТЕРАТУРЫ|ЛИТЕРАТУРА|БИБЛИОГРАФИЯ|ИМЕННОЙ\s+УКАЗАТЕЛЬ|УКАЗАТЕЛЬ\s+ИМ[ЕЁ]Н|"
    r"ПРЕДМЕТНЫЙ\s+УКАЗАТЕЛЬ|УКАЗАТЕЛЬ|СОДЕРЖАНИЕ|ОГЛАВЛЕНИЕ|СЛОВАРЬ|ХРОНОЛОГИЯ|"
    r"INTRODUCTION|PREFACE|CONCLUSION|APPENDIX|REFERENCES|BIBLIOGRAPHY|INDEX|CONTENTS)\.?$",
    re.IGNORECASE,
)
_RE_ROMAN_HEADING = re.compile(r"^(?:[IVXLCDM]{1,5})\.\s+[А-ЯЁA-Z].{2,90}$")
_RE_COPYRIGHT_META = re.compile(
    r"(?:\bББК\b|\bУДК\b|\bISBN\b|\bISSN\b|©|\bТираж\b|\bПодписано\s+в\s+печать\b|"
    r"\bФормат\s+\d|\bИздательство\b|\bПеч\.\s*л\.|\bУч\.-изд\.\s*л\.)",
    re.IGNORECASE,
)


def _normalize_spaced_caps(text: str) -> str:
    """Collapse spaced-out uppercase typography like 'О Г Л А В Л Е Н И Е' -> 'ОГЛАВЛЕНИЕ'."""
    s = re.sub(r"\s+", " ", text).strip()
    tokens = s.split(" ")
    if len(tokens) < 3:
        return s

    out: list[str] = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if len(t) == 1 and t.isalpha() and t.isupper():
            # Group consecutive single Cyrillic or Latin uppercase letters (excluding isolated Roman I before space+word)
            is_cyr = "\u0400" <= t <= "\u04ff"
            j = i + 1
            while j < len(tokens):
                tj = tokens[j]
                if len(tj) == 1 and tj.isalpha() and tj.isupper() and (("\u0400" <= tj <= "\u04ff") == is_cyr):
                    j += 1
                else:
                    break
            run_len = j - i
            if run_len >= 3:
                out.append("".join(tokens[i:j]))
                i = j
                continue
        out.append(t)
        i += 1
    return " ".join(out)


def _format_toc_title(text: str) -> str:
    """Clean leaders/punctuation and normalize screaming ALL-CAPS titles into readable Sentence case."""
    s = _normalize_spaced_caps(text)
    s = re.sub(r"[\.\u2026·•]{2,}\s*$", "", s)
    s = re.sub(r"\s+", " ", s).strip(" \t\r\n—–-")
    if not s:
        return ""

    low_check = s.lower()
    if s.endswith(".") and not any(low_check.endswith(ab) for ab in _ABBREV_DOT_END):
        # Keep period if ending with a single-letter initial like "А. С."
        if not re.search(r"(?:^|\s)[А-ЯЁA-Z]\.$", s):
            s = s[:-1].rstrip()

    letters = [c for c in s if c.isalpha()]
    if len(letters) >= 4 and all(c.isupper() for c in letters):
        # Convert ALL-CAPS title while preserving Roman numerals and acronyms
        parts = s.split(" ")
        converted: list[str] = []
        capitalize_next = True
        for tok in parts:
            core = tok.strip(".,:;!?()[]{}\"'«»")
            if core in _ROMAN_SET or core in _ACRONYMS_KEEP:
                converted.append(tok)
                capitalize_next = tok.endswith((".", ":", "!", "?"))
            elif capitalize_next:
                # Uppercase first alphabetic char, lowercase the rest
                chars = list(tok.lower())
                for k, ch in enumerate(chars):
                    if ch.isalpha():
                        chars[k] = ch.upper()
                        break
                new_tok = "".join(chars)
                converted.append(new_tok)
                capitalize_next = new_tok.endswith((".", ":", "!", "?"))
            else:
                converted.append(tok.lower())
                capitalize_next = tok.endswith((".", ":", "!", "?"))
        s = " ".join(converted)

    return s[:160].strip()


def _words_to_visual_lines(page_idx: int, raw_words: list[tuple[float, float, float, float, str]]) -> list[VisualLine]:
    """Convert raw word boxes [(nx0, ny0, nx1, ny1, txt)] into sorted VisualLine records."""
    if not raw_words:
        return []
    ocr_words = [
        OcrWord(nx0=x0, ny0=y0, nx1=x1, ny1=y1, text=txt.strip())
        for x0, y0, x1, y1, txt in raw_words
        if txt and txt.strip()
    ]
    if not ocr_words:
        return []
    grouped = regroup_ocr_words(ocr_words)

    by_line: dict[int, list[OcrWord]] = {}
    for w in grouped:
        by_line.setdefault(w.line_no, []).append(w)

    lines: list[VisualLine] = []
    for l_idx in sorted(by_line):
        lw = sorted(by_line[l_idx], key=lambda item: (item.nx0, item.word_no))
        txt = " ".join(w.text for w in lw if w.text).strip()
        if not txt:
            continue
        nx0 = min(w.nx0 for w in lw)
        ny0 = min(w.ny0 for w in lw)
        nx1 = max(w.nx1 for w in lw)
        ny1 = max(w.ny1 for w in lw)
        heights = [max(0.002, w.ny1 - w.ny0) for w in lw]
        med_h = float(np.median(heights))
        lines.append(
            VisualLine(
                page_idx=page_idx,
                text=txt,
                nx0=nx0,
                ny0=ny0,
                nx1=nx1,
                ny1=ny1,
                height=med_h,
                word_count=len(lw),
            )
        )
    lines.sort(key=lambda ln: (ln.ny0, ln.nx0))
    return lines


class _DocWordsReader:
    """Unified PDF/DJVU page-word reader with optional cached OCR fallback."""

    def __init__(self, src_path: Path, lang: str = "rus") -> None:
        self.src_path = Path(src_path).resolve()
        self.fmt = detect_book_format(self.src_path)
        self.lang = lang
        self._pdf: pymupdf.Document | None = None
        self._djvu: DjVuDocument | None = None
        self._words_cache: dict[int, list[tuple[float, float, float, float, str]]] = {}
        self._ocr_cache: dict[int, list[tuple[float, float, float, float, str]]] = {}

        if self.fmt == "PDF":
            self._pdf = pymupdf.open(str(self.src_path))
            self.page_count = len(self._pdf)
        elif self.fmt == "DJVU":
            self._djvu = DjVuDocument(self.src_path)
            self.page_count = self._djvu.page_count
        else:
            raise ValueError(tr("Умное оглавление поддерживается только для PDF и DJVU (получен {fmt}).", fmt=self.fmt))

    def close(self) -> None:
        if self._pdf is not None:
            try:
                self._pdf.close()
            except Exception:
                pass
            self._pdf = None
        if self._djvu is not None:
            try:
                self._djvu.close()
            except Exception:
                pass
            self._djvu = None

    def __enter__(self) -> _DocWordsReader:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def get_page_words(self, page_idx: int) -> list[tuple[float, float, float, float, str]]:
        if page_idx < 0 or page_idx >= self.page_count:
            return []
        if page_idx in self._ocr_cache:
            return self._ocr_cache[page_idx]
        if page_idx in self._words_cache:
            return self._words_cache[page_idx]

        words: list[tuple[float, float, float, float, str]] = []
        if self._pdf is not None:
            page = self._pdf[page_idx]
            pw = max(1.0, float(page.rect.width))
            ph = max(1.0, float(page.rect.height))
            for item in page.get_text("words", sort=True):
                x0, y0, x1, y1, txt = item[:5]
                stxt = str(txt).strip()
                if not stxt:
                    continue
                nx0 = max(0.0, min(1.0, float(x0) / pw))
                ny0 = max(0.0, min(1.0, float(y0) / ph))
                nx1 = max(0.0, min(1.0, float(x1) / pw))
                ny1 = max(0.0, min(1.0, float(y1) / ph))
                if nx1 > nx0 and ny1 > ny0:
                    words.append((nx0, ny0, nx1, ny1, stxt))
        elif self._djvu is not None:
            words = self._djvu.get_page_words(page_idx, crop_margins=False)

        self._words_cache[page_idx] = words
        return words

    def render_page_rgb(self, page_idx: int, dpi: int = 180) -> np.ndarray:
        if self._pdf is not None:
            page = self._pdf[page_idx]
            eff_dpi = _clamp_dpi_for_page(float(page.rect.width), float(page.rect.height), dpi, 2400)
            pix = page.get_pixmap(dpi=eff_dpi, colorspace=pymupdf.csRGB)
            return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()
        if self._djvu is not None:
            pw_px, ph_px, native_dpi = self._djvu._get_page_pixel_info(page_idx)
            rw, rh = _compute_djvu_ocr_render_size(pw_px, ph_px, native_dpi, dpi)
            return self._djvu.render_page_rgb(page_idx, rw, rh, crop_margins=False)
        return np.zeros((10, 10, 3), dtype=np.uint8)

    def ocr_page_if_empty(
        self,
        page_idx: int,
        resolved_eng: str,
        runtime_lang: str,
        win_sess: _WindowsOcrSession | None,
    ) -> list[tuple[float, float, float, float, str]]:
        existing = self.get_page_words(page_idx)
        if len(existing) >= 8:
            return existing
        if page_idx in self._ocr_cache:
            return self._ocr_cache[page_idx]
        rgb = self.render_page_rgb(page_idx, dpi=180)
        ocr_words, _plain, _st = _run_ocr_on_rgb_with_smart_pipeline(
            rgb,
            lang=self.lang,
            resolved_eng=resolved_eng,
            runtime_lang=runtime_lang,
            win_session=win_sess,
            smart_clean=True,
            smart_rescue=False,
        )
        tuples = [(w.nx0, w.ny0, w.nx1, w.ny1, w.text) for w in ocr_words]
        self._ocr_cache[page_idx] = tuples
        return tuples


# ── Strategy 1: Printed Table of Contents Parser + Offset Calibration ──────────


def _parse_printed_toc_entries(
    lines: list[VisualLine],
    total_pages: int,
) -> list[tuple[int, str, int]]:
    """
    Parse lines from printed TOC pages into [(level, title, 1based_printed_page)].
    Uses structural keywords + left-indent nx0 clustering and merges wrapped lines.
    """
    raw_entries: list[tuple[str, int, float]] = []  # (title, printed_page, nx0)
    pending_unnumbered: list[tuple[str, float]] = []  # (text, nx0)
    pending_sections: list[tuple[str, float, int]] = []  # unnumbered Part headers tied to next entry

    for ln in lines:
        norm = _normalize_spaced_caps(ln.text)
        if not norm or _RE_TOC_BANNER.match(norm):
            continue
        if _RE_COPYRIGHT_META.search(norm):
            continue
        # Skip standalone page number of the TOC page itself
        if re.match(r"^\d{1,4}$", norm):
            continue

        m = _RE_TOC_ENTRY.match(norm)
        if m:
            raw_title = m.group(1).strip()
            num_str = m.group(2)
            printed_num = int(num_str)
            has_leader = bool(re.search(r"[\.\u2026·•_\-—–]{2,}", m.group(0)))

            # Reject absurd page numbers or trailing year numbers without dotted leaders
            looks_like_year = (1800 <= printed_num <= 2099 and total_pages < 1500 and not has_leader)
            if printed_num < 1 or printed_num > total_pages + 50 or looks_like_year or len(raw_title) < 2:
                pending_unnumbered.clear()
                continue

            # Prepend wrapped continuation line if present
            if pending_unnumbered:
                wrapped = " ".join(t for t, _x in pending_unnumbered)
                raw_title = f"{wrapped} {raw_title}".strip()
                base_nx0 = pending_unnumbered[0][1]
                pending_unnumbered.clear()
            else:
                base_nx0 = ln.nx0

            # Flush any pending unnumbered Part header using this entry's printed page
            while pending_sections:
                sec_title, sec_x0, _ = pending_sections.pop(0)
                clean_sec = _format_toc_title(sec_title)
                if clean_sec:
                    raw_entries.append((clean_sec, printed_num, sec_x0))

            clean_title = _format_toc_title(raw_title)
            if clean_title:
                raw_entries.append((clean_title, printed_num, base_nx0))
        else:
            # No trailing page number: check if it is a Part/Section header or a wrapped line
            if _RE_PART.match(norm) or _RE_FRONT_BACK.match(norm):
                if len(norm) <= 90:
                    pending_sections.append((norm, ln.nx0, len(raw_entries)))
                    pending_unnumbered.clear()
            elif len(pending_unnumbered) < 2 and len(norm) <= 90 and not norm[0].islower():
                pending_unnumbered.append((norm, ln.nx0))
            else:
                pending_unnumbered.clear()

    if len(raw_entries) < 3:
        return []

    has_parts = any(_RE_PART.match(t) for t, _p, _x in raw_entries)
    indents = sorted(x for _t, _p, x in raw_entries)
    base_indent = indents[0]

    result: list[tuple[int, str, int]] = []
    for title, pnum, nx0 in raw_entries:
        if _RE_PART.match(title):
            lvl = 1
        elif _RE_SUBSECTION.match(title):
            lvl = 3 if has_parts else 2
        elif _RE_CHAPTER.match(title):
            lvl = 2 if has_parts else 1
        else:
            lvl = 2 if (nx0 - base_indent) > 0.035 else 1
            if has_parts and lvl == 1 and not _RE_FRONT_BACK.match(title):
                lvl = 2
        result.append((max(1, min(3, lvl)), title, pnum))
    return result


def _extract_folio_from_lines(lines: list[VisualLine], total_pages: int) -> int | None:
    """Return printed folio page number if found clearly in top or bottom 12% margin."""
    candidates: list[int] = []
    for ln in lines:
        if ln.ny0 < 0.12 or ln.ny1 > 0.88:
            if ln.word_count <= 3 and len(ln.text) <= 14:
                m = _RE_PAGE_FOLIO.match(ln.text.strip())
                if m:
                    num = int(m.group(1))
                    if 1 <= num <= total_pages + 40 and not (1800 <= num <= 2099 and total_pages < 1500):
                        candidates.append(num)
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        return candidates[0]
    return None


def _calibrate_page_offset(
    reader: _DocWordsReader,
    parsed_entries: list[tuple[int, str, int]],
    allow_ocr_fallback: bool,
    resolved_eng: str,
    runtime_lang: str,
    win_sess: _WindowsOcrSession | None,
) -> int:
    """Estimate printed_page -> physical_page offset using margin folios and title cross-matching."""
    n = reader.page_count
    if n <= 1:
        return 0

    step = max(1, n // 24)
    sample_indices = list(range(0, n, step))[:24]
    offset_votes: Counter[int] = Counter()

    for idx in sample_indices:
        words = reader.get_page_words(idx)
        if not words:
            continue
        lines = _words_to_visual_lines(idx, words)
        folio = _extract_folio_from_lines(lines, n)
        if folio is not None:
            off = (idx + 1) - folio
            if -20 <= off <= 60:
                offset_votes[off] += 1

    # OCR fallback on 6 interior strips if document had no text layer on interior pages
    if not offset_votes and allow_ocr_fallback and n >= 4:
        probe_indices = [max(0, min(n - 1, int(round(f * (n - 1))))) for f in (0.15, 0.30, 0.45, 0.60, 0.75, 0.88)]
        for idx in dict.fromkeys(probe_indices):
            words = reader.ocr_page_if_empty(idx, resolved_eng, runtime_lang, win_sess)
            lines = _words_to_visual_lines(idx, words)
            folio = _extract_folio_from_lines(lines, n)
            if folio is not None:
                off = (idx + 1) - folio
                if -20 <= off <= 60:
                    offset_votes[off] += 1

    candidate_offsets = [off for off, _cnt in offset_votes.most_common(3)]
    if 0 not in candidate_offsets:
        candidate_offsets.append(0)

    # Cross-verify candidates by matching significant words of sampled TOC titles against target pages
    probe_entries = parsed_entries[: min(8, len(parsed_entries))]
    best_off = 0
    best_score = -1.0

    for off in candidate_offsets:
        title_hits = 0.0
        for _lvl, title, pnum in probe_entries:
            sig_words = [
                tok.lower().strip(".,:;!?()[]{}\"'«»")
                for tok in title.split()
                if len(tok.strip(".,:;!?()[]{}\"'«»")) >= 4 and not _RE_CHAPTER.match(tok) and not _RE_PART.match(tok)
            ]
            if not sig_words:
                sig_words = [
                    tok.lower().strip(".,:;!?()[]{}\"'«»")
                    for tok in title.split()
                    if len(tok.strip(".,:;!?()[]{}\"'«»")) >= 3
                ]
            if not sig_words:
                continue

            target_idx = pnum + off - 1
            if not (0 <= target_idx < n):
                continue

            for delta, weight in ((0, 1.0), (-1, 0.4), (1, 0.4)):
                cand_idx = target_idx + delta
                if not (0 <= cand_idx < n):
                    continue
                pwords = reader.get_page_words(cand_idx)
                if not pwords:
                    continue
                # Focus on top 60% of page where headings usually appear
                top_text = " ".join(w[4].lower() for w in pwords if w[1] < 0.65)
                if sum(1 for sw in sig_words if sw in top_text) >= min(2, len(sig_words)):
                    title_hits += weight
                    break

        score = title_hits * 3.0 + float(offset_votes.get(off, 0))
        if score > best_score:
            best_score = score
            best_off = off

    return best_off


def _extract_from_printed_toc(
    reader: _DocWordsReader,
    allow_ocr_fallback: bool,
    lang: str,
    progress_cb: ProgressCallback = None,
    cancel_event: threading.Event | None = None,
) -> SmartTocResult | None:
    n = reader.page_count
    if n == 0:
        return None

    front = list(range(0, min(15, n)))
    back = list(range(max(0, n - 15), n))
    scan_order = list(dict.fromkeys([*front, *back]))

    # Check if document has a usable text layer on candidate front/back pages
    total_text_words = sum(len(reader.get_page_words(i)) for i in scan_order)
    win_sess: _WindowsOcrSession | None = None
    resolved_eng, runtime_lang = _resolve_engine("auto", lang)

    try:
        need_ocr = allow_ocr_fallback and total_text_words < 40
        if need_ocr:
            ocr_pages = list(dict.fromkeys([*range(0, min(8, n)), *range(max(0, n - 8), n)]))
            if resolved_eng == "winocr":
                win_sess = _WindowsOcrSession(win_lang=runtime_lang, lang_filter=lang).__enter__()
            for step_i, pg in enumerate(ocr_pages):
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError(tr("Отменено пользователем"))
                if progress_cb:
                    progress_cb(step_i + 1, len(ocr_pages) + 2, tr("Поиск печатного «Содержания» (OCR стр. {page})...", page=pg + 1))
                reader.ocr_page_if_empty(pg, resolved_eng, runtime_lang, win_sess)

        # Find first page containing a printed TOC banner in upper 45%
        toc_start_idx = -1
        for pg in scan_order:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Отменено пользователем")
            lines = _words_to_visual_lines(pg, reader.get_page_words(pg))
            for ln in lines:
                if ln.ny0 < 0.45 and _RE_TOC_BANNER.match(_normalize_spaced_caps(ln.text)):
                    toc_start_idx = pg
                    break
            if toc_start_idx >= 0:
                break

        if toc_start_idx < 0:
            return None

        # Collect lines from TOC start page and up to 5 continuation pages
        toc_lines: list[VisualLine] = []
        for pg in range(toc_start_idx, min(n, toc_start_idx + 6)):
            words = reader.get_page_words(pg)
            if not words and need_ocr:
                words = reader.ocr_page_if_empty(pg, resolved_eng, runtime_lang, win_sess)
            pg_lines = _words_to_visual_lines(pg, words)
            if pg == toc_start_idx:
                banner_y = 0.0
                for ln in pg_lines:
                    if ln.ny0 < 0.45 and _RE_TOC_BANNER.match(_normalize_spaced_caps(ln.text)):
                        banner_y = ln.ny0
                        break
                pg_lines = [ln for ln in pg_lines if ln.ny0 >= banner_y]
            else:
                numbered_cnt = sum(1 for ln in pg_lines if _RE_TOC_ENTRY.match(_normalize_spaced_caps(ln.text)))
                if numbered_cnt < 2:
                    break
            toc_lines.extend(pg_lines)

        parsed = _parse_printed_toc_entries(toc_lines, n)
        if len(parsed) < 3:
            return None

        if progress_cb:
            progress_cb(1, 2, tr("Калибровка нумерации страниц оглавления..."))

        best_offset = _calibrate_page_offset(
            reader, parsed, allow_ocr_fallback, resolved_eng, runtime_lang, win_sess
        )

        items = [
            TocItem(
                level=lvl,
                title=title,
                page=max(0, min(n - 1, pnum + best_offset - 1)),
            )
            for lvl, title, pnum in parsed
        ]
        if best_offset != 0:
            summary_txt = tr("Найдено {count} разд. (печатное оглавление, смещение {offset:+d})", count=len(items), offset=best_offset)
        else:
            summary_txt = tr("Найдено {count} разд. (печатное оглавление)", count=len(items))
        return SmartTocResult(
            items=items,
            strategy_used="printed_toc",
            summary=summary_txt,
            offset_applied=best_offset,
        )
    finally:
        if win_sess is not None:
            win_sess.close()


# ── Strategy 2: Full-Document Structural & Typographic Heading Analyzer ─────────


def _extract_from_headings(
    reader: _DocWordsReader,
    allow_ocr_fallback: bool,
    lang: str,
    progress_cb: ProgressCallback = None,
    cancel_event: threading.Event | None = None,
) -> SmartTocResult:
    n = reader.page_count
    if n == 0:
        return SmartTocResult([], "none", tr("Документ не содержит страниц."))

    all_page_lines: list[list[VisualLine]] = []
    body_heights: list[float] = []
    margin_counter: Counter[str] = Counter()

    for pg in range(n):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Отменено пользователем")
        if progress_cb and (pg == 0 or pg == n - 1 or pg % 10 == 0):
            progress_cb(pg + 1, n, tr("Анализ структуры заголовков: стр. {page} из {total}...", page=pg + 1, total=n))

        lines = _words_to_visual_lines(pg, reader.get_page_words(pg))
        all_page_lines.append(lines)
        seen_on_page: set[str] = set()
        for ln in lines:
            if ln.word_count >= 4:
                body_heights.append(ln.height)
            if ln.ny0 < 0.11 or ln.ny1 > 0.89:
                # Normalize digits out so running headers with alternating page numbers match
                cleaned = re.sub(r"\d+", "", _normalize_spaced_caps(ln.text)).strip(" .—–-")
                if len(cleaned) >= 4 and cleaned not in seen_on_page:
                    seen_on_page.add(cleaned)
                    margin_counter[cleaned] += 1

    # If document has almost no text layer at all, bail early with helpful message
    if sum(len(pl) for pl in all_page_lines) < 5:
        return SmartTocResult(
            [],
            "none",
            tr("В документе нет текстового слоя — сначала выполните оцифровку (OCR)."),
        )

    body_h = float(np.median(body_heights)) if body_heights else 0.014
    running_headers = {k for k, cnt in margin_counter.items() if n >= 6 and cnt >= 3}

    # Tuple: (raw_level_kind, formatted_title, page_idx, is_structural)
    candidates: list[tuple[str, str, int, bool]] = []

    for pg, pg_lines in enumerate(all_page_lines):
        idx = 0
        m_len = len(pg_lines)
        while idx < m_len:
            ln = pg_lines[idx]
            norm = _normalize_spaced_caps(ln.text)
            norm_no_digits = re.sub(r"\d+", "", norm).strip(" .—–-")

            if not norm or norm_no_digits in running_headers:
                idx += 1
                continue
            if _RE_COPYRIGHT_META.search(norm) or re.match(r"^\d{1,4}$", norm):
                idx += 1
                continue
            if _RE_TOC_ENTRY.match(norm):
                # Inside a printed TOC block — skip individual TOC rows as headings
                idx += 1
                continue

            kind = ""
            is_structural = True
            prev_y1 = pg_lines[idx - 1].ny1 if idx > 0 else 0.0
            next_y0 = pg_lines[idx + 1].ny0 if idx + 1 < m_len else 1.0
            gap_above = max(0.0, ln.ny0 - prev_y1)
            gap_below = max(0.0, next_y0 - ln.ny1)
            center_x = 0.5 * (ln.nx0 + ln.nx1)
            is_centered = abs(center_x - 0.5) <= 0.11

            if _RE_PART.match(norm) and len(norm) <= 95:
                kind = "part"
            elif _RE_CHAPTER.match(norm) and len(norm) <= 95:
                kind = "chapter"
            elif _RE_SUBSECTION.match(norm) and len(norm) <= 95 and not norm.endswith((",", ";")):
                kind = "subsection"
            elif _RE_FRONT_BACK.match(norm) and (idx == 0 or gap_above >= 0.8 * body_h or ln.height >= 1.12 * body_h):
                kind = "frontback"
            elif _RE_ROMAN_HEADING.match(norm) and (is_centered or ln.height >= 1.15 * body_h or gap_above >= 1.1 * body_h):
                kind = "chapter"
            else:
                is_structural = False
                # Typographic heuristic
                if (
                    4 <= len(norm) <= 95
                    and not norm.endswith((",", ";"))
                    and not norm[0].islower()
                    and not norm.startswith(("«", "\"", "(", "-"))
                ):
                    letters = [c for c in norm if c.isalpha()]
                    all_caps = len(letters) >= 5 and all(c.isupper() for c in letters)
                    is_isolated_top = (idx == 0 and ln.ny0 < 0.35) or gap_above >= 1.2 * body_h
                    big_font = ln.height >= 1.32 * body_h and is_isolated_top
                    centered_caps = (
                        abs(center_x - 0.5) <= 0.09
                        and all_caps
                        and ((idx == 0) or gap_above >= 1.4 * body_h)
                        and gap_below >= 0.8 * body_h
                    )
                    if big_font or centered_caps:
                        kind = "typographic"

            if not kind:
                idx += 1
                continue

            # Merge 1-2 short multi-line title lines immediately following the matched heading
            merged_parts = [norm]
            cur_last = ln
            look = idx + 1
            while look < m_len and len(merged_parts) < 3:
                nxt = pg_lines[look]
                nxt_norm = _normalize_spaced_caps(nxt.text)
                if not nxt_norm or _RE_COPYRIGHT_META.search(nxt_norm) or re.match(r"^\d{1,4}$", nxt_norm):
                    break
                if _RE_PART.match(nxt_norm) or _RE_CHAPTER.match(nxt_norm) or _RE_SUBSECTION.match(nxt_norm) or _RE_FRONT_BACK.match(nxt_norm):
                    break
                gap_nxt = nxt.ny0 - cur_last.ny1
                nxt_center = abs(0.5 * (nxt.nx0 + nxt.nx1) - 0.5) <= 0.14
                nxt_letters = [c for c in nxt_norm if c.isalpha()]
                nxt_caps = len(nxt_letters) >= 3 and all(c.isupper() for c in nxt_letters)
                same_height = nxt.height >= 0.82 * cur_last.height
                bare_marker = len(merged_parts) == 1 and bool(
                    re.match(r"^(?:ГЛАВА|ГЛ\.|ЧАСТЬ|РАЗДЕЛ|КНИГА|CHAPTER|PART)\s+[IVXLCDM\d]+\.?$", norm, re.IGNORECASE)
                )
                if (
                    len(nxt_norm) <= 95
                    and gap_nxt <= 1.25 * max(cur_last.height, nxt.height)
                    and not nxt_norm[0].islower()
                    and (bare_marker or ((nxt_caps or same_height) and nxt_center))
                ):
                    merged_parts.append(nxt_norm)
                    cur_last = nxt
                    look += 1
                else:
                    break

            if len(merged_parts) >= 2 and merged_parts[0][-1] not in (".", ":", "!", "?"):
                joined = f"{merged_parts[0]}. " + " ".join(merged_parts[1:])
            else:
                joined = " ".join(merged_parts)

            clean_title = _format_toc_title(joined)
            if clean_title:
                candidates.append((kind, clean_title, pg, is_structural))
            idx = look

    # Prevent absurd typographic false-positive floods on stylized documents
    typo_count = sum(1 for k, _t, _p, st in candidates if not st)
    if n >= 20 and typo_count > max(12, int(0.6 * n)):
        filtered_cands = [c for c in candidates if c[3]]
        if len(filtered_cands) >= 2:
            candidates = filtered_cands

    if not candidates:
        return SmartTocResult([], "none", tr("Подходящие заголовки и печатное оглавление не найдены."))

    has_parts = any(k == "part" for k, _t, _p, _st in candidates)
    seen_per_page: set[tuple[int, str]] = set()
    items: list[TocItem] = []

    for kind, title, pg, _st in candidates:
        key = (pg, title.lower())
        if key in seen_per_page:
            continue
        seen_per_page.add(key)
        if kind == "part":
            lvl = 1
        elif kind == "chapter" or kind == "typographic":
            lvl = 2 if has_parts else 1
        elif kind == "frontback":
            lvl = 1
        else:
            lvl = 3 if has_parts else 2
        items.append(TocItem(level=max(1, min(3, lvl)), title=title, page=pg))

    return SmartTocResult(
        items=items,
        strategy_used="headings",
        summary=tr("Найдено {count} разд. (анализ заголовков по книге)", count=len(items)),
        offset_applied=0,
    )


def generate_smart_toc(
    src_path: Path,
    strategy: str = "auto",
    allow_ocr_fallback: bool = True,
    lang: str = "rus",
    progress_cb: ProgressCallback = None,
    cancel_event: threading.Event | None = None,
) -> SmartTocResult:
    """
    Generate a structured Table of Contents for a PDF or DJVU document.

    strategy:
      - "auto": tries Strategy 1 (printed TOC + offset calibration) first, falls back to Strategy 2 (heading analysis).
      - "printed_toc": runs Strategy 1 only.
      - "headings": runs Strategy 2 only.
    """
    with _DocWordsReader(Path(src_path), lang=lang) as reader:
        if strategy == "printed_toc":
            res1 = _extract_from_printed_toc(reader, allow_ocr_fallback, lang, progress_cb, cancel_event)
            if res1 is not None and res1.items:
                return res1
            return SmartTocResult([], "none", tr("Печатное «Оглавление / Содержание» не обнаружено."))

        if strategy == "headings":
            return _extract_from_headings(reader, allow_ocr_fallback, lang, progress_cb, cancel_event)

        # "auto"
        res1 = _extract_from_printed_toc(reader, allow_ocr_fallback, lang, progress_cb, cancel_event)
        if res1 is not None and len(res1.items) >= 3:
            return res1

        res2 = _extract_from_headings(reader, allow_ocr_fallback, lang, progress_cb, cancel_event)
        if res2.items:
            return res2
        if res1 is not None and res1.items:
            return res1
        return res2
