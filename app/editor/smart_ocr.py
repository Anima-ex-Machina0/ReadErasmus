"""Smart OCR post-processing: library-aware noise cleanup & visual missed-text rescue."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

import numpy as np
from PIL import Image, ImageFilter, ImageOps


@dataclass
class OcrWord:
    """Single recognized word with normalized top-left [0..1] page coordinates."""

    nx0: float
    ny0: float
    nx1: float
    ny1: float
    text: str
    block_no: int = 0
    line_no: int = 0
    word_no: int = 0


@dataclass
class SmartCleanStats:
    """Detailed counters produced by smart_clean_ocr_words."""

    kept_count: int = 0
    removed_count: int = 0
    protected_codes_count: int = 0
    removed_border: int = 0
    removed_graphic: int = 0
    removed_gibberish: int = 0


@dataclass
class SmartRescueStats:
    """Summary of missed-text visual detection and dual-engine rescue."""

    candidate_regions: int = 0
    rescued_words: int = 0


_ROMAN_NUMERALS = {
    "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X",
    "XI", "XII", "XIII", "XIV", "XV", "XVI", "XVII", "XVIII", "XIX", "XX",
    "XXI", "XXII", "XXIII", "XXIV", "XXV", "XXVI", "XXVII", "XXVIII", "XXIX", "XXX",
    "XXXI", "XXXII", "XXXIII", "XXXIV", "XXXV", "XXXVI", "XXXVII", "XXXVIII", "XXXIX",
}
_DASH_TOKENS = {"-", "—", "–"}
_RU_VOWELS = set("аеёиоуыэюяАЕЁИОУЫЭЮЯ")
_RU_CONSONANTS = set("бвгджзйклмнпрстфхцчшщБВГДЖЗЙКЛМНПРСТФХЦЧШЩ")

_LIBRARY_KEYWORDS = {
    "ББК", "УДК", "ISBN", "ISSN", "DOI", "ГОСТ", "ОСТ", "БЗ", "ИБ", "ЛР",
    "ГРНТИ", "ФГОС", "КБК", "РАН", "АН", "СССР", "РФ", "МГУ", "СПБГУ", "ЛГУ",
    "С", "СТР", "Т", "Ч", "ГЛ", "КН", "ВЫП", "РИС", "ТАБЛ", "ИЗД", "№", "§",
}

_STRIP_OUTER_PUNCT = ".,:;!?()[]{}\"'«»"

_RE_CUTTER_MARK = re.compile(r"^[А-ЯЁ]\-?\d{2,3}[а-яё]?$")
_RE_CUTTER_LETTER = re.compile(r"^[А-ЯЁ]$")
_RE_CUTTER_NUM = re.compile(r"^\d{2,3}[а-яё]?$")
_RE_BBK_UDK_DOT = re.compile(r"^\d{1,3}(?:\.\d+)+(?:\([^)]*\))?[\dА-Яа-яЁёA-Za-z=\-\+/:]*$")
_RE_BBK_UDK_PAREN = re.compile(r"^\d{1,3}\([^)]+\)[\dА-Яа-яЁёA-Za-z=\-\+/:]*$")
_RE_BBK_SLASH = re.compile(r"^\d{1,3}/\d{1,3}$")
_RE_ISBN = re.compile(r"^(?:97[89][-\s]?)?\d{1,5}[-\s]?\d{1,7}[-\s]?\d{1,7}[-\s]?[\dXxХх]$")
_RE_ISSN = re.compile(r"^\d{4}-\d{3}[\dXxХх]$")
_RE_INT_PAGE = re.compile(r"^\d{1,4}$")
_RE_YEAR_RANGE = re.compile(r"^\d{4}[–\-]\d{2,4}$")
_RE_CYR_INITIAL = re.compile(r"^[А-ЯЁ]\.$")
_RE_REPEAT_4 = re.compile(r"(.)\1{3,}")
_RE_CAPITALIZED_CYR = re.compile(r"^[А-ЯЁ][А-Яа-яЁё\-]{1,}$")


def _is_cyrillic_char(ch: str) -> bool:
    return "\u0400" <= ch <= "\u04ff"


def _is_ascii_letter(ch: str) -> bool:
    return ("A" <= ch <= "Z") or ("a" <= ch <= "z")


def _strip_edge_punct(tok: str) -> str:
    return tok.strip(_STRIP_OUTER_PUNCT)


def _line_has_library_header(line_texts: list[str] | None) -> bool:
    if not line_texts:
        return False
    for lt in line_texts:
        upper = _strip_edge_punct(lt).upper()
        if upper in ("ББК", "УДК", "ISBN", "ISSN", "ГОСТ", "КБК", "DOI"):
            return True
    return False


def is_protected_book_token(text: str, line_texts: list[str] | None = None) -> bool:
    """Return True if token is a library cataloging code (ББК, УДК, А47, ISBN), Roman numeral, page number, or initial."""
    raw = text.strip()
    if not raw:
        return False

    inner = raw.strip(".,:;!?\"'«»")
    core = _strip_edge_punct(raw)
    if not core and raw not in ("№", "§"):
        return False

    upper_core = core.upper()
    if upper_core in _LIBRARY_KEYWORDS or raw in ("№", "§"):
        return True

    # Author Cutter mark (e.g. А47, А-47, К65, С23а)
    if _RE_CUTTER_MARK.match(core) or _RE_CUTTER_MARK.match(inner):
        return True

    # Split 2-token Cutter mark ("А" "47") on short cataloging lines
    if line_texts and len(line_texts) <= 3:
        cleaned_line = [_strip_edge_punct(t) for t in line_texts if _strip_edge_punct(t)]
        if len(cleaned_line) == 2:
            a, b = cleaned_line
            if (_RE_CUTTER_LETTER.match(a) and _RE_CUTTER_NUM.match(b)) or (
                _RE_CUTTER_LETTER.match(b) and _RE_CUTTER_NUM.match(a)
            ):
                if core == a or core == b:
                    return True

    # BBK / UDK codes (keep inner parens like 63.3(2)43, 84(2Рос=Рус)6-4)
    for cand in (inner, core):
        if _RE_BBK_UDK_DOT.match(cand) or _RE_BBK_UDK_PAREN.match(cand) or _RE_BBK_SLASH.match(cand):
            return True

    # ISBN / ISSN
    for cand in (inner, core):
        if _RE_ISBN.match(cand) or _RE_ISSN.match(cand):
            return True

    # Any 2+ alnum token sharing a line with a bibliographic header (ББК / УДК / ISBN / ГОСТ)
    alnum_count = sum(1 for c in inner if c.isalnum())
    if alnum_count >= 2 and _line_has_library_header(line_texts):
        return True

    # Roman numerals I..XXXIX
    if core in _ROMAN_NUMERALS:
        return True

    # Plain numbers / page numbers / year ranges
    if _RE_INT_PAGE.match(core) or _RE_YEAR_RANGE.match(core):
        return True

    # Cyrillic initials like "Ю." or "Г." when accompanied by another initial or capitalized surname/name
    if _RE_CYR_INITIAL.match(raw) and line_texts and len(line_texts) >= 2:
        others = [t.strip() for t in line_texts if t.strip() and t.strip() != raw]
        for ot in others:
            ot_core = _strip_edge_punct(ot)
            if _RE_CYR_INITIAL.match(ot) or _RE_CAPITALIZED_CYR.match(ot_core):
                return True

    return False


def regroup_ocr_words(words: list[OcrWord]) -> list[OcrWord]:
    """Cluster words into ordered visual lines and paragraph blocks using normalized coordinates."""
    if not words:
        return []

    sorted_in = sorted(words, key=lambda w: (w.ny0, w.nx0, w.word_no))
    # Each line entry: [words_list, cy_sum, h_sum]
    lines: list[tuple[list[OcrWord], float, float]] = []

    for w in sorted_in:
        bh = max(1e-5, w.ny1 - w.ny0)
        cy = 0.5 * (w.ny0 + w.ny1)
        best_idx = -1
        best_dist = 1e9

        # Search recent candidate lines (backward from bottom for speed)
        for idx in range(len(lines) - 1, max(-1, len(lines) - 20), -1):
            lw, cy_sum, h_sum = lines[idx]
            cnt = len(lw)
            l_cy = cy_sum / cnt
            l_h = h_sum / cnt
            min_h = min(bh, l_h)

            ly0 = min(item.ny0 for item in lw)
            ly1 = max(item.ny1 for item in lw)
            v_overlap = min(w.ny1, ly1) - max(w.ny0, ly0)

            if v_overlap >= 0.4 * min_h or abs(cy - l_cy) <= 0.52 * min_h:
                d = abs(cy - l_cy)
                if d < best_dist:
                    best_dist = d
                    best_idx = idx

        if best_idx >= 0:
            lw, cy_sum, h_sum = lines[best_idx]
            lw.append(w)
            lines[best_idx] = (lw, cy_sum + cy, h_sum + bh)
        else:
            lines.append(([w], cy, bh))

    # Order lines top-to-bottom and words left-to-right
    ordered_lines: list[tuple[float, float, float, list[OcrWord]]] = []
    heights: list[float] = []
    for lw, _cs, _hs in lines:
        lw_sorted = sorted(lw, key=lambda item: (item.nx0, item.word_no))
        y0 = min(it.ny0 for it in lw_sorted)
        y1 = max(it.ny1 for it in lw_sorted)
        cy = sum(0.5 * (it.ny0 + it.ny1) for it in lw_sorted) / len(lw_sorted)
        lh = max(1e-4, y1 - y0)
        heights.append(lh)
        ordered_lines.append((cy, y0, y1, lw_sorted))

    ordered_lines.sort(key=lambda item: (item[0], item[3][0].nx0))
    med_h = float(np.median(heights)) if heights else 0.015

    result: list[OcrWord] = []
    block_no = 0
    prev_y1 = ordered_lines[0][2]

    for l_idx, (_cy, y0, y1, lw_sorted) in enumerate(ordered_lines):
        if l_idx > 0 and (y0 - prev_y1) > max(0.010, 1.45 * med_h):
            block_no += 1
        prev_y1 = max(prev_y1, y1)
        for w_idx, w in enumerate(lw_sorted):
            result.append(
                OcrWord(
                    nx0=w.nx0,
                    ny0=w.ny0,
                    nx1=w.nx1,
                    ny1=w.ny1,
                    text=w.text,
                    block_no=block_no,
                    line_no=l_idx,
                    word_no=w_idx,
                )
            )
    return result


def _has_impossible_russian_consonant_soup(token: str) -> bool:
    core = _strip_edge_punct(token)
    cyr_chars = [c for c in core if _is_cyrillic_char(c)]
    if len(cyr_chars) < 5:
        return False
    # Allow ALL-CAPS acronyms (e.g. ГРНТИ, ВЦИК, МГИМО)
    if all(c.isupper() for c in cyr_chars):
        return False
    if not any(c in _RU_VOWELS for c in cyr_chars):
        return True
    consec = 0
    for c in cyr_chars:
        if c in _RU_CONSONANTS:
            consec += 1
            if consec >= 6:
                return True
        else:
            consec = 0
    return False


def _is_strong_linguistic_line(line_words: list[OcrWord]) -> bool:
    """Return True if a line contains >= 2 normal words with 4+ letters each."""
    good = 0
    for w in line_words:
        core = _strip_edge_punct(w.text)
        cyr = [c for c in core if _is_cyrillic_char(c)]
        lat = [c for c in core if _is_ascii_letter(c)]
        if len(cyr) >= 4 and not _has_impossible_russian_consonant_soup(core):
            good += 1
        elif len(lat) >= 4 and not cyr:
            good += 1
    return good >= 2


def _make_gray_small(rgb_arr: np.ndarray, max_width: int = 640) -> np.ndarray:
    arr = np.asarray(rgb_arr)
    if arr.ndim == 2:
        gray = arr.astype(np.float32)
    else:
        gray = (
            0.299 * arr[:, :, 0].astype(np.float32)
            + 0.587 * arr[:, :, 1].astype(np.float32)
            + 0.114 * arr[:, :, 2].astype(np.float32)
        )
    h, w = gray.shape
    if w > max_width:
        step_x = max(1, int(round(w / max_width)))
        # Downsample uniformly via PIL for clean anti-aliased intensity estimates
        tw = max(32, max_width)
        th = max(32, int(round(h * (tw / float(w)))))
        pil = Image.fromarray(np.clip(gray, 0, 255).astype(np.uint8), mode="L")
        pil = pil.resize((tw, th), Image.Resampling.BILINEAR)
        return np.asarray(pil, dtype=np.float32)
    return gray


def _is_drop_cap_word(w: OcrWord, line_keys: list[tuple[int, int]], lines_map: dict[tuple[int, int], list[OcrWord]]) -> bool:
    txt = w.text.strip()
    if len(txt) != 1 or not (_is_cyrillic_char(txt) and txt.isupper()):
        return False
    for k in line_keys:
        lw = lines_map[k]
        if len(lw) >= 2:
            first = lw[0]
            if abs(first.ny0 - w.ny0) <= 0.04 and 0.0 <= (first.nx0 - w.nx1) <= 0.06:
                return True
    return False


def smart_clean_ocr_words(
    words: list[OcrWord],
    rgb_arr: np.ndarray | None = None,
    lang: str = "rus",
    strict: bool = True,
) -> tuple[list[OcrWord], SmartCleanStats]:
    """
    Filter OCR hallucinations (border shadows, engraving strokes, gibberish)
    while preserving legitimate Russian cataloging codes (ББК, УДК, А47, ISBN) and prose.
    """
    stats = SmartCleanStats()
    if not words:
        return [], stats

    # Regroup if block/line structure is unpopulated
    if len(words) > 1 and all(w.block_no == 0 and w.line_no == 0 for w in words):
        working = regroup_ocr_words(words)
    else:
        working = list(words)

    raw_lines: dict[tuple[int, int], list[OcrWord]] = {}
    for w in working:
        raw_lines.setdefault((w.block_no, w.line_no), []).append(w)

    sorted_line_keys = sorted(raw_lines)
    for k in sorted_line_keys:
        raw_lines[k].sort(key=lambda item: (item.nx0, item.word_no))

    # Stage 1: Word-level geometry & script filtering with library-code protection
    stage1_lines: dict[tuple[int, int], tuple[list[OcrWord], set[int]]] = {}
    for key in sorted_line_keys:
        lw = raw_lines[key]
        line_texts = [item.text for item in lw if item.text.strip()]
        kept_line: list[OcrWord] = []
        protected_ids: set[int] = set()

        for w in lw:
            txt = w.text.strip()
            if not txt:
                stats.removed_count += 1
                stats.removed_gibberish += 1
                continue

            bw = max(0.0, w.nx1 - w.nx0)
            bh = max(0.0, w.ny1 - w.ny0)

            is_prot = is_protected_book_token(txt, line_texts)
            if is_prot and bh >= 0.003 and bw >= 0.001:
                kept_line.append(w)
                protected_ids.add(id(w))
                stats.protected_codes_count += 1
                continue

            # Micro-speckle
            if bh < 0.004 or bw < 0.0015:
                stats.removed_count += 1
                stats.removed_gibberish += 1
                continue

            # Extreme thin stroke aspect ratio for 1-2 char hallucinations
            if len(txt) <= 2 and (bh / max(1e-6, bw) > 7.5 or bw / max(1e-6, bh) > 12.0):
                stats.removed_count += 1
                stats.removed_gibberish += 1
                continue

            # Giant isolated glyph noise (except real drop cap)
            if len(txt) <= 2 and bh > 0.14 and not _is_drop_cap_word(w, sorted_line_keys, raw_lines):
                stats.removed_count += 1
                stats.removed_gibberish += 1
                continue

            # 4+ identical repeated characters (except ellipsis)
            if txt not in ("...", "....") and _RE_REPEAT_4.search(txt):
                if not txt.isdigit():
                    stats.removed_count += 1
                    stats.removed_gibberish += 1
                    continue

            if strict and lang == "rus":
                has_latin = any(_is_ascii_letter(c) for c in txt)
                has_cyr = any(_is_cyrillic_char(c) for c in txt)
                has_digit = any(c.isdigit() for c in txt)

                if has_latin and not has_cyr:
                    stats.removed_count += 1
                    stats.removed_gibberish += 1
                    continue

                if has_latin and has_cyr and not has_digit:
                    stats.removed_count += 1
                    stats.removed_gibberish += 1
                    continue

                if _has_impossible_russian_consonant_soup(txt):
                    stats.removed_count += 1
                    stats.removed_gibberish += 1
                    continue

            if strict and len(txt) >= 3:
                alnum = sum(1 for c in txt if c.isalnum())
                if (alnum / len(txt)) < 0.45:
                    stats.removed_count += 1
                    stats.removed_gibberish += 1
                    continue

            kept_line.append(w)

        if kept_line:
            stage1_lines[key] = (kept_line, protected_ids)

    if not stage1_lines:
        return [], stats

    # Optional grayscale thumbnail for visual border/illustration checks
    gray_small = _make_gray_small(rgb_arr, max_width=640) if rgb_arr is not None else None
    gh, gw = gray_small.shape if gray_small is not None else (0, 0)

    # Stage 2: Line-level coherence, border shadows, and illustration/engraving detection
    clean_lines: dict[tuple[int, int], tuple[list[OcrWord], set[int]]] = {}
    for key in sorted(stage1_lines):
        lw, prot_ids = stage1_lines[key]
        alnum_indices = [
            idx for idx, it in enumerate(lw)
            if (id(it) in prot_ids) or any(c.isalnum() for c in it.text)
        ]
        if not alnum_indices:
            stats.removed_count += len(lw)
            stats.removed_gibberish += len(lw)
            continue

        # Strip symbol-only tokens except dashes between real words and protected symbols
        filtered_line: list[OcrWord] = []
        first_a, last_a = alnum_indices[0], alnum_indices[-1]
        for idx, it in enumerate(lw):
            if (id(it) in prot_ids) or any(c.isalnum() for c in it.text):
                filtered_line.append(it)
            elif len(alnum_indices) >= 2 and first_a < idx < last_a and it.text in _DASH_TOKENS:
                filtered_line.append(it)
            else:
                stats.removed_count += 1
                stats.removed_gibberish += 1

        if not filtered_line:
            continue

        has_protected = any(id(it) in prot_ids for it in filtered_line)

        if strict and not has_protected:
            non_space = [ch for it in filtered_line for ch in it.text if not ch.isspace()]
            alnum_count = sum(1 for ch in non_space if ch.isalnum())
            if non_space and (alnum_count / len(non_space)) < 0.52:
                stats.removed_count += len(filtered_line)
                stats.removed_gibberish += len(filtered_line)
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
                    stats.removed_count += len(filtered_line)
                    stats.removed_gibberish += len(filtered_line)
                    continue

        if gray_small is not None and gw > 0 and gh > 0:
            # 2a. Dark scan border / binding shadow noise
            after_border: list[OcrWord] = []
            for it in filtered_line:
                if id(it) not in prot_ids and (
                    it.nx1 < 0.028 or it.nx0 > 0.972 or it.ny1 < 0.018 or it.ny0 > 0.982
                ):
                    px0 = max(0, min(gw - 1, int(it.nx0 * gw)))
                    py0 = max(0, min(gh - 1, int(it.ny0 * gh)))
                    px1 = max(px0 + 1, min(gw, int(np.ceil(it.nx1 * gw))))
                    py1 = max(py0 + 1, min(gh, int(np.ceil(it.ny1 * gh))))
                    if float(gray_small[py0:py1, px0:px1].mean()) < 120.0:
                        stats.removed_count += 1
                        stats.removed_border += 1
                        continue
                after_border.append(it)
            filtered_line = after_border
            if not filtered_line:
                continue

            # 2b. Illustration / engraving / photo hallucination filter for non-strong lines
            has_protected = any(id(it) in prot_ids for it in filtered_line)
            if not has_protected and not _is_strong_linguistic_line(filtered_line):
                lx0 = max(0, min(gw - 2, int(min(it.nx0 for it in filtered_line) * gw) - 2))
                ly0 = max(0, min(gh - 2, int(min(it.ny0 for it in filtered_line) * gh) - 2))
                lx1 = max(lx0 + 2, min(gw, int(np.ceil(max(it.nx1 for it in filtered_line) * gw)) + 2))
                ly1 = max(ly0 + 2, min(gh, int(np.ceil(max(it.ny1 for it in filtered_line) * gh)) + 2))
                patch = gray_small[ly0:ly1, lx0:lx1]
                if patch.size >= 16:
                    p10, p50, p85, p90 = np.percentile(patch, [10, 50, 85, 90])
                    p95 = float(np.percentile(patch, 95))
                    p15 = float(np.percentile(patch, 15))
                    # Dark low-contrast photo/plate area (skip crisp white-on-dark titles with high contrast)
                    if p50 < 135.0 and (p90 - p10) < 75.0 and (p95 - p15) < 95.0:
                        stats.removed_count += len(filtered_line)
                        stats.removed_graphic += len(filtered_line)
                        continue
                    # Continuous artwork/engraving strokes crossing top or bottom border of the box
                    dark = patch < min(210.0, float(p85) - 22.0)
                    top_cov = float(dark[0, :].mean())
                    bot_cov = float(dark[-1, :].mean())
                    if top_cov > 0.58 or bot_cov > 0.58:
                        stats.removed_count += len(filtered_line)
                        stats.removed_graphic += len(filtered_line)
                        continue

        clean_lines[key] = (filtered_line, prot_ids)

    # Stage 3: Drop isolated 1-2 char non-protected tokens standing alone in a block
    blocks: dict[int, list[tuple[int, list[OcrWord], set[int]]]] = {}
    for (bno, lno), (lw, pids) in clean_lines.items():
        blocks.setdefault(bno, []).append((lno, lw, pids))

    kept_words: list[OcrWord] = []
    for bno in sorted(blocks):
        blk_lines = blocks[bno]
        if strict and len(blk_lines) == 1 and len(blk_lines[0][1]) == 1:
            sole = blk_lines[0][1][0]
            pids = blk_lines[0][2]
            if id(sole) not in pids:
                alnum_part = "".join(c for c in sole.text if c.isalnum())
                if len(alnum_part) <= 2:
                    stats.removed_count += 1
                    stats.removed_gibberish += 1
                    continue
        for _lno, lw, _pids in blk_lines:
            kept_words.extend(lw)

    regrouped = regroup_ocr_words(kept_words)
    stats.kept_count = len(regrouped)
    return regrouped, stats


# ── Visual Missed-Text Detection & Dual-Engine Crop Rescue ────────────────────


def _fast_adaptive_ink_mask(gray: np.ndarray, radius: int = 10, delta: float = 16.0) -> np.ndarray:
    """Compute O(N) adaptive dark-ink boolean mask via 2D integral sum."""
    h, w = gray.shape
    padded = np.pad(gray.astype(np.float64), radius, mode="edge")
    cs = np.zeros((padded.shape[0] + 1, padded.shape[1] + 1), dtype=np.float64)
    cs[1:, 1:] = np.cumsum(np.cumsum(padded, axis=0), axis=1)

    k = 2 * radius + 1
    total = (
        cs[k : k + h, k : k + w]
        - cs[:h, k : k + w]
        - cs[k : k + h, :w]
        + cs[:h, :w]
    )
    local_mean = total / float(k * k)
    return (gray < (local_mean - delta)) & (gray < 212.0)


def _dilate_bool_2d(mask: np.ndarray, rx: int, ry: int) -> np.ndarray:
    """Exact separable rectangular morphological dilation using 1D cumsum."""
    h, w = mask.shape
    if rx > 0:
        px = np.pad(mask.astype(np.int32), ((0, 0), (rx, rx)), mode="constant", constant_values=0)
        cs_x = np.zeros((h, px.shape[1] + 1), dtype=np.int32)
        cs_x[:, 1:] = np.cumsum(px, axis=1)
        kw = 2 * rx + 1
        horiz = (cs_x[:, kw : kw + w] - cs_x[:, :w]) > 0
    else:
        horiz = mask

    if ry > 0:
        py = np.pad(horiz.astype(np.int32), ((ry, ry), (0, 0)), mode="constant", constant_values=0)
        cs_y = np.zeros((py.shape[0] + 1, w), dtype=np.int32)
        cs_y[1:, :] = np.cumsum(py, axis=0)
        kh = 2 * ry + 1
        return (cs_y[kh : kh + h, :] - cs_y[:h, :]) > 0
    return horiz


def _connected_component_boxes(mask: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Fast connected-component bounding boxes via row run-length union-find."""
    h, w = mask.shape
    parent: list[int] = []
    boxes: list[list[int]] = []  # [x0, y0, x1, y1]

    def find(u: int) -> int:
        while parent[u] != u:
            parent[u] = parent[parent[u]]
            u = parent[u]
        return u

    def union(a: int, b: int) -> int:
        ra, rb = find(a), find(b)
        if ra == rb:
            return ra
        if ra > rb:
            ra, rb = rb, ra
        parent[rb] = ra
        ba, bb = boxes[ra], boxes[rb]
        ba[0] = min(ba[0], bb[0])
        ba[1] = min(ba[1], bb[1])
        ba[2] = max(ba[2], bb[2])
        ba[3] = max(ba[3], bb[3])
        return ra

    prev_runs: list[tuple[int, int, int]] = []  # (x0, x1, comp_id)
    for y in range(h):
        row = mask[y]
        if not row.any():
            prev_runs = []
            continue
        padded = np.empty(w + 2, dtype=np.uint8)
        padded[0] = 0
        padded[1:-1] = row.astype(np.uint8)
        padded[-1] = 0
        diffs = padded[1:].astype(np.int8) - padded[:-1].astype(np.int8)
        starts = np.flatnonzero(diffs == 1)
        ends = np.flatnonzero(diffs == -1)

        cur_runs: list[tuple[int, int, int]] = []
        p_idx = 0
        n_prev = len(prev_runs)
        for xs, xe in zip(starts.tolist(), ends.tolist()):
            while p_idx < n_prev and prev_runs[p_idx][1] <= xs:
                p_idx += 1
            cid = -1
            k = p_idx
            while k < n_prev and prev_runs[k][0] < xe:
                pc = prev_runs[k][2]
                cid = pc if cid < 0 else union(cid, pc)
                k += 1
            if cid < 0:
                cid = len(parent)
                parent.append(cid)
                boxes.append([xs, y, xe, y + 1])
            else:
                cid = find(cid)
                b = boxes[cid]
                b[0] = min(b[0], xs)
                b[2] = max(b[2], xe)
                b[3] = max(b[3], y + 1)
            cur_runs.append((xs, xe, cid))
        prev_runs = cur_runs

    roots: dict[int, tuple[int, int, int, int]] = {}
    for idx in range(len(parent)):
        r = find(idx)
        if r not in roots:
            bx = boxes[r]
            roots[r] = (bx[0], bx[1], bx[2], bx[3])
    return list(roots.values())


def _box_overlap_ratio(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix0 = max(a[0], b[0])
    iy0 = max(a[1], b[1])
    ix1 = min(a[2], b[2])
    iy1 = min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max(1e-9, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1e-9, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / min(area_a, area_b)


def detect_missed_text_regions(
    rgb_arr: np.ndarray,
    existing_words: list[OcrWord],
    max_regions: int = 8,
) -> list[tuple[float, float, float, float]]:
    """Detect high-contrast ink bands that look like text lines missing from existing_words."""
    gray = _make_gray_small(rgb_arr, max_width=640)
    gh, gw = gray.shape
    if gw < 32 or gh < 32:
        return []

    ink = _fast_adaptive_ink_mask(gray, radius=10, delta=16.0)

    # Zero outer 1.2% margin if border is dark scan edge
    mx = max(1, int(round(gw * 0.012)))
    my = max(1, int(round(gh * 0.012)))
    if float(gray[:, :mx].mean()) < 150.0:
        ink[:, :mx] = False
    if float(gray[:, -mx:].mean()) < 150.0:
        ink[:, -mx:] = False
    if float(gray[:my, :].mean()) < 150.0:
        ink[:my, :] = False
    if float(gray[-my:, :].mean()) < 150.0:
        ink[-my:, :] = False

    # Mask out already recognized word boxes (+ padding)
    for w in existing_words:
        x0 = max(0, int(w.nx0 * gw) - 4)
        y0 = max(0, int(w.ny0 * gh) - 3)
        x1 = min(gw, int(np.ceil(w.nx1 * gw)) + 4)
        y1 = min(gh, int(np.ceil(w.ny1 * gh)) + 3)
        if x1 > x0 and y1 > y0:
            ink[y0:y1, x0:x1] = False

    # Suppress dense photo/illustration 32x32 tiles
    tile = 32
    for ty in range(0, gh, tile):
        y1 = min(gh, ty + tile)
        for tx in range(0, gw, tile):
            x1 = min(gw, tx + tile)
            sub = ink[ty:y1, tx:x1]
            if sub.size >= 64 and float(sub.mean()) > 0.56:
                sub[:] = False

    # Suppress tall continuous vertical lines/frames/engraving edges (> 15% page height)
    min_vert_run = max(18, int(0.15 * gh))
    col_sums = ink.sum(axis=0)
    tall_cols = np.flatnonzero(col_sums >= min_vert_run)
    for x in tall_cols.tolist():
        col = ink[:, x]
        run = 0
        start = 0
        for y in range(gh):
            if col[y]:
                if run == 0:
                    start = y
                run += 1
            else:
                if run >= min_vert_run:
                    ink[start:y, x] = False
                run = 0
        if run >= min_vert_run:
            ink[start:gh, x] = False

    if not ink.any():
        return []

    dil_w = max(5, int(round(gw * 0.018)))
    dil = _dilate_bool_2d(ink, rx=dil_w, ry=2)
    raw_boxes = _connected_component_boxes(dil)

    # Precompute existing word normalized rects for overlap check
    ex_rects = [(w.nx0, w.ny0, w.nx1, w.ny1) for w in existing_words]

    # Scored candidates: (nx0, ny0, nx1, ny1, transitions, score)
    candidates: list[tuple[float, float, float, float, int]] = []
    for x0, y0, x1, y1 in raw_boxes:
        bw = (x1 - x0) / float(gw)
        bh = (y1 - y0) / float(gh)
        if not (0.014 <= bw <= 0.92 and 0.008 <= bh <= 0.16):
            continue

        sub_ink = ink[y0:y1, x0:x1]
        if sub_ink.size == 0:
            continue
        dens = float(sub_ink.mean())
        if not (0.03 <= dens <= 0.48):
            continue

        # Count horizontal ink transitions along 30%, 50%, 70% rows (reject straight horizontal lines)
        sh = sub_ink.shape[0]
        max_tr = 0
        for frac in (0.30, 0.50, 0.70):
            ry = min(sh - 1, max(0, int(round(frac * (sh - 1)))))
            r = sub_ink[ry]
            if r.size >= 2:
                tr = int(np.count_nonzero(r[1:] != r[:-1]))
                if tr > max_tr:
                    max_tr = tr
        if max_tr < 4:
            continue

        rect = (x0 / float(gw), y0 / float(gh), x1 / float(gw), y1 / float(gh))
        rect_area = max(1e-9, bw * bh)
        ov_area = 0.0
        for er in ex_rects:
            ix0 = max(rect[0], er[0])
            iy0 = max(rect[1], er[1])
            ix1 = min(rect[2], er[2])
            iy1 = min(rect[3], er[3])
            if ix1 > ix0 and iy1 > iy0:
                ov_area += (ix1 - ix0) * (iy1 - iy0)
        if (ov_area / rect_area) >= 0.45:
            continue

        candidates.append((rect[0], rect[1], rect[2], rect[3], max_tr))

    if not candidates:
        return []

    # Merge vertically adjacent candidate lines belonging to the same missed block
    candidates.sort(key=lambda c: (c[1], c[0]))
    merged: list[list[float | int]] = []  # [nx0, ny0, nx1, ny1, sum_tr]
    for nx0, ny0, nx1, ny1, tr in candidates:
        placed = False
        h_cur = ny1 - ny0
        for m in reversed(merged):
            mx0, my0, mx1, my1, m_tr = float(m[0]), float(m[1]), float(m[2]), float(m[3]), int(m[4])
            horiz_overlap = min(nx1, mx1) - max(nx0, mx0)
            v_gap = ny0 - my1
            new_h = max(ny1, my1) - min(ny0, my0)
            if horiz_overlap > 0.0 and v_gap <= 1.25 * max(h_cur, my1 - my0) and new_h <= 0.28:
                m[0] = min(mx0, nx0)
                m[1] = min(my0, ny0)
                m[2] = max(mx1, nx1)
                m[3] = max(my1, ny1)
                m[4] = m_tr + tr
                placed = True
                break
        if not placed:
            merged.append([nx0, ny0, nx1, ny1, tr])

    scored: list[tuple[float, tuple[float, float, float, float]]] = []
    for mx0, my0, mx1, my1, m_tr in merged:
        area = max(1e-9, (float(mx1) - float(mx0)) * (float(my1) - float(my0)))
        score = float(m_tr) * (area ** 0.5)
        scored.append((score, (float(mx0), float(my0), float(mx1), float(my1))))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [rect for _sc, rect in scored[:max(1, max_regions)]]


def _enhance_crop_for_rescue(crop_rgb: np.ndarray) -> tuple[Image.Image, int, int, int, int, int, int]:
    """
    Invert white-on-dark titles, upscale small text lines, sharpen contrast, and add white border padding.
    Returns (padded_pil, pad_left, pad_top, scaled_w, scaled_h, total_w, total_h).
    """
    arr = np.ascontiguousarray(crop_rgb[:, :, :3], dtype=np.uint8)
    gray_med = float(np.median(0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]))
    if gray_med < 105.0:
        arr = 255 - arr

    pil = Image.fromarray(arr, mode="RGB")
    sw, sh = pil.size
    if sh < 100:
        scale = min(3.0, 120.0 / max(1.0, float(sh)))
        sw = max(16, int(round(sw * scale)))
        sh = max(16, int(round(sh * scale)))
        pil = pil.resize((sw, sh), Image.Resampling.LANCZOS)

    pil = ImageOps.autocontrast(pil, cutoff=1)
    pil = pil.filter(ImageFilter.UnsharpMask(radius=1.1, percent=125, threshold=3))

    pad = 24
    total_w = max(64, sw + 2 * pad)
    total_h = max(64, sh + 2 * pad)
    pad_left = max(pad, (total_w - sw) // 2)
    pad_top = max(pad, (total_h - sh) // 2)

    canvas = Image.new("RGB", (total_w, total_h), (255, 255, 255))
    canvas.paste(pil, (pad_left, pad_top))
    return canvas, pad_left, pad_top, sw, sh, total_w, total_h


def rescue_missed_text_regions(
    rgb_arr: np.ndarray,
    existing_words: list[OcrWord],
    lang: str = "rus",
    primary_engine: str = "winocr",
    ocr_crop_fn: Callable[[Image.Image], list[OcrWord]] | None = None,
    max_regions: int = 8,
) -> tuple[list[OcrWord], SmartRescueStats]:
    """
    Visually detect un-recognized text blocks on rgb_arr, run enhanced dual-engine OCR
    on each crop, validate via smart_clean_ocr_words, and merge back without duplicates.
    """
    stats = SmartRescueStats()
    if ocr_crop_fn is None:
        return list(existing_words), stats

    img_h, img_w = rgb_arr.shape[:2]
    if img_w < 32 or img_h < 32:
        return list(existing_words), stats

    regions = detect_missed_text_regions(rgb_arr, existing_words, max_regions=max_regions)
    stats.candidate_regions = len(regions)
    if not regions:
        return list(existing_words), stats

    rescued: list[OcrWord] = []
    known_boxes = [(w.nx0, w.ny0, w.nx1, w.ny1) for w in existing_words]

    for nx0, ny0, nx1, ny1 in regions:
        rx0 = int(round(nx0 * img_w))
        ry0 = int(round(ny0 * img_h))
        rx1 = int(round(nx1 * img_w))
        ry1 = int(round(ny1 * img_h))
        ch = max(4, ry1 - ry0)
        pad_src = max(8, int(round(0.30 * ch)))

        cx0 = max(0, rx0 - pad_src)
        cy0 = max(0, ry0 - pad_src)
        cx1 = min(img_w, rx1 + pad_src)
        cy1 = min(img_h, ry1 + pad_src)
        cw = cx1 - cx0
        ch_crop = cy1 - cy0
        if cw < 8 or ch_crop < 8:
            continue

        crop_rgb = rgb_arr[cy0:cy1, cx0:cx1]
        padded_pil, pad_left, pad_top, sw, sh, tot_w, tot_h = _enhance_crop_for_rescue(crop_rgb)

        try:
            raw_crop_words = ocr_crop_fn(padded_pil)
        except Exception:
            raw_crop_words = []

        if not raw_crop_words:
            continue

        mapped: list[OcrWord] = []
        for w in raw_crop_words:
            fx0 = (w.nx0 * tot_w - pad_left) / float(max(1, sw))
            fy0 = (w.ny0 * tot_h - pad_top) / float(max(1, sh))
            fx1 = (w.nx1 * tot_w - pad_left) / float(max(1, sw))
            fy1 = (w.ny1 * tot_h - pad_top) / float(max(1, sh))
            fcx = 0.5 * (fx0 + fx1)
            fcy = 0.5 * (fy0 + fy1)
            if not (-0.02 <= fcx <= 1.02 and -0.02 <= fcy <= 1.02):
                continue

            px0 = max(0.0, min(1.0, (cx0 + fx0 * cw) / float(img_w)))
            py0 = max(0.0, min(1.0, (cy0 + fy0 * ch_crop) / float(img_h)))
            px1 = max(0.0, min(1.0, (cx0 + fx1 * cw) / float(img_w)))
            py1 = max(0.0, min(1.0, (cy0 + fy1 * ch_crop) / float(img_h)))
            if px1 > px0 and py1 > py0:
                mapped.append(
                    OcrWord(
                        nx0=px0,
                        ny0=py0,
                        nx1=px1,
                        ny1=py1,
                        text=w.text,
                        block_no=w.block_no,
                        line_no=w.line_no,
                        word_no=w.word_no,
                    )
                )

        cleaned_crop, _cs = smart_clean_ocr_words(mapped, rgb_arr=None, lang=lang, strict=True)
        for cw_item in cleaned_crop:
            c_box = (cw_item.nx0, cw_item.ny0, cw_item.nx1, cw_item.ny1)
            if any(_box_overlap_ratio(c_box, kb) > 0.35 for kb in known_boxes):
                continue
            rescued.append(cw_item)
            known_boxes.append(c_box)

    if not rescued:
        return list(existing_words), stats

    stats.rescued_words = len(rescued)
    merged = regroup_ocr_words([*existing_words, *rescued])
    return merged, stats
