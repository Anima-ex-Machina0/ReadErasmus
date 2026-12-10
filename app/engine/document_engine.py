"""Unified BookDocument rendering engine (PyMuPDF + Comics + DjVu) with LRU cache."""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from collections import OrderedDict
from pathlib import Path
from typing import Any

import pymupdf
import numpy as np
from PIL import Image
from app.qt_compat.QtGui import QImage

from app.config import FIXED_LAYOUT_FORMATS, WINDOWS_FONTS_DIR, detect_book_format, get_available_fonts
from app.engine.converters import docx_to_html, fb2_to_html, rtf_to_html, txt_to_html
from app.i18n import tr
from app.models import ReaderSettings, SearchMatch, TocItem
from app.themes import ReadingTheme, apply_theme_to_rgb_array, get_theme

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}


def _natural_sort_key(text: str) -> list[Any]:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text)]


def _pil_to_qimage(img: Image.Image) -> QImage:
    rgb = img.convert("RGB")
    w, h = rgb.size
    data = rgb.tobytes("raw", "RGB")
    qimg = QImage(data, w, h, w * 3, QImage.Format.Format_RGB888)
    return qimg.copy()


def _rgb_array_to_qimage(arr: np.ndarray) -> QImage:
    h, w, _ = arr.shape
    c_arr = np.ascontiguousarray(arr, dtype=np.uint8)
    qimg = QImage(c_arr.tobytes(), w, h, w * 3, QImage.Format.Format_RGB888)
    return qimg.copy()


def build_reflow_css(settings: ReaderSettings, use_archive_font_names: bool = True) -> str:
    """Build custom CSS with Windows TTF @font-face declarations and ReadErasmus theme."""
    theme = get_theme(settings.theme)
    fonts = get_available_fonts()
    font_entry = next((f for f in fonts if f["name"].lower() == settings.font_family.lower()), None)
    if not font_entry and fonts:
        font_entry = fonts[0]

    font_face_css = ""
    family_css = "serif"
    if font_entry:
        def _url(variant_key: str) -> str:
            if use_archive_font_names:
                return Path(font_entry[f"{variant_key}_path"]).name
            return Path(font_entry[f"{variant_key}_path"]).as_posix()

        family_css = f"'BookFont', '{font_entry['name']}', serif"
        font_face_css = f"""
        @font-face {{
            font-family: 'BookFont';
            src: url('{_url("regular")}');
            font-weight: normal;
            font-style: normal;
        }}
        @font-face {{
            font-family: 'BookFont';
            src: url('{_url("bold")}');
            font-weight: bold;
            font-style: normal;
        }}
        @font-face {{
            font-family: 'BookFont';
            src: url('{_url("italic")}');
            font-weight: normal;
            font-style: italic;
        }}
        @font-face {{
            font-family: 'BookFont';
            src: url('{_url("bold_italic")}');
            font-weight: bold;
            font-style: italic;
        }}
        """

    align = "justify" if settings.text_align == "justify" else "left"
    indent = f"{settings.paragraph_indent:.2f}em"
    lh = f"{settings.line_height:.2f}"
    mh = max(12, min(140, int(settings.margin_horizontal)))
    mv = max(12, min(100, int(settings.margin_vertical)))

    return f"""
    {font_face_css}
    @page {{
        margin: {mv}pt {mh}pt {mv}pt {mh}pt;
        background-color: {theme.page_bg};
    }}
    html, body {{
        background-color: {theme.page_bg} !important;
        color: {theme.text_color} !important;
        font-family: {family_css} !important;
        line-height: {lh} !important;
        margin: 0;
        padding: 0;
    }}
    body, p, div, span, li, td, th, blockquote {{
        color: {theme.text_color} !important;
        font-family: {family_css} !important;
        background-color: transparent !important;
    }}
    p {{
        text-align: {align} !important;
        text-indent: {indent} !important;
        margin-top: 0.22em !important;
        margin-bottom: 0.35em !important;
        line-height: {lh} !important;
    }}
    h1, h2, h3, h4 {{
        color: {theme.text_color} !important;
        font-family: {family_css} !important;
        text-align: center !important;
        text-indent: 0 !important;
        margin-top: 1.0em !important;
        margin-bottom: 0.6em !important;
        page-break-after: avoid;
    }}
    h1.book-title {{
        font-size: 1.55em !important;
        margin-top: 1.4em !important;
    }}
    p.book-author {{
        text-align: center !important;
        text-indent: 0 !important;
        color: {theme.muted_text} !important;
        font-style: italic;
    }}
    blockquote, .epigraph, .cite {{
        margin: 0.8em 1.6em !important;
        padding-left: 0.8em !important;
        border-left: 2pt solid {theme.accent} !important;
        font-style: italic;
    }}
    .epigraph {{
        margin-left: 25% !important;
        border-left: none !important;
    }}
    .poem, .stanza {{
        margin: 0.6em 1.8em !important;
    }}
    p.verse, p.text-author, p.empty-line {{
        text-indent: 0 !important;
        text-align: left !important;
    }}
    p.text-author {{
        text-align: right !important;
        font-style: italic;
    }}
    a, .fb2-link {{
        color: {theme.accent} !important;
        text-decoration: none;
    }}
    img {{
        max-width: 100% !important;
        height: auto !important;
    }}
    .img-wrap, .cover-page {{
        text-align: center !important;
        margin: 0.6em 0 !important;
    }}
    table {{
        border-collapse: collapse;
        width: 100%;
        margin: 0.6em 0;
    }}
    td, th {{
        border: 0.5pt solid {theme.divider};
        padding: 4pt 6pt;
    }}
    """


class BookDocument:
    """
    Unified book document interface supporting:
    - Fixed layout: PDF, XPS, CBZ, CBR, DJVU
    - Reflowable: EPUB, FB2, FB2.ZIP, MOBI, AZW/AZW3, TXT, DOCX, RTF
    """

    def __init__(self, file_path: str | Path, settings: ReaderSettings) -> None:
        self.file_path = Path(file_path).resolve()
        self.format = detect_book_format(self.file_path) or "PDF"
        self.is_fixed_layout = self.format in FIXED_LAYOUT_FORMATS
        self.settings = ReaderSettings.from_dict(settings.to_dict())

        self._doc: pymupdf.Document | None = None
        self._font_archive = pymupdf.Archive(str(WINDOWS_FONTS_DIR)) if WINDOWS_FONTS_DIR.exists() else None
        self._html_bytes: bytes | None = None
        self._html_toc_anchors: list[tuple[int, str, str]] = []
        self._comic_files: list[str] = []
        self._comic_zip: zipfile.ZipFile | None = None
        self._comic_rar: Any = None
        self._djvu_doc: Any = None
        self._djvu_error: str | None = None

        self._layout_w: float = 640.0
        self._layout_h: float = 880.0

        self._pixmap_cache: OrderedDict[tuple, QImage] = OrderedDict()
        self._crop_cache: dict[int, pymupdf.Rect] = {}
        self._words_cache: OrderedDict[tuple[int, bool], list[tuple[float, float, float, float, str]]] = OrderedDict()
        self._toc_cache: list[TocItem] | None = None

        self._open_document()

    def _open_document(self) -> None:
        if self.format in ("CBZ", "CBR"):
            self._open_comic()
        elif self.format == "DJVU":
            self._open_djvu()
        elif self.format in ("FB2", "TXT", "DOCX", "RTF"):
            self._open_converted_html()
        else:
            # Native PyMuPDF: PDF, EPUB, MOBI, AZW, AZW3, XPS
            self._open_native_mupdf()

    def _open_native_mupdf(self) -> None:
        if not self.is_fixed_layout:
            css = build_reflow_css(self.settings, use_archive_font_names=False)
            pymupdf.mupdf.fz_set_user_css(css)
            pymupdf.mupdf.fz_set_use_document_css(0)
        self._doc = pymupdf.open(str(self.file_path))
        if self._doc.is_reflowable:
            self.is_fixed_layout = False
            self._doc.layout(
                rect=pymupdf.Rect(0, 0, self._layout_w, self._layout_h),
                fontsize=float(self.settings.font_size),
            )
        else:
            self.is_fixed_layout = True

    def _open_converted_html(self) -> None:
        if self.format == "FB2":
            html_str, toc_anchors = fb2_to_html(self.file_path)
        elif self.format == "TXT":
            html_str, toc_anchors = txt_to_html(self.file_path)
        elif self.format == "DOCX":
            html_str, toc_anchors = docx_to_html(self.file_path)
        elif self.format == "RTF":
            html_str, toc_anchors = rtf_to_html(self.file_path)
        else:
            raise ValueError(tr("Неподдерживаемый формат: {fmt}", fmt=self.format))

        self._html_toc_anchors = toc_anchors
        self._html_bytes = html_str.encode("utf-8")
        self.is_fixed_layout = False
        self._reopen_html_with_css()

    def _reopen_html_with_css(self) -> None:
        if self._doc is not None:
            self._doc.close()
        css = build_reflow_css(self.settings, use_archive_font_names=True)
        styled = self._html_bytes.decode("utf-8")
        style_tag = f"<style>{css}</style>"
        if "</head>" in styled:
            styled = styled.replace("</head>", f"{style_tag}</head>", 1)
        else:
            styled = style_tag + styled
        pymupdf.mupdf.fz_set_user_css("")
        pymupdf.mupdf.fz_set_use_document_css(1)
        self._doc = pymupdf.open(
            stream=styled.encode("utf-8"),
            filetype="html",
            archive=self._font_archive,
            rect=pymupdf.Rect(0, 0, self._layout_w, self._layout_h),
            fontsize=float(self.settings.font_size),
        )
        self._clear_caches()

    def _open_comic(self) -> None:
        self.is_fixed_layout = True
        if self.format == "CBZ":
            self._comic_zip = zipfile.ZipFile(self.file_path, "r")
            self._comic_files = sorted(
                (
                    n for n in self._comic_zip.namelist()
                    if not n.endswith("/") and Path(n).suffix.lower() in IMAGE_EXTS
                ),
                key=_natural_sort_key,
            )
        elif self.format == "CBR":
            import rarfile
            self._comic_rar = rarfile.RarFile(str(self.file_path))
            self._comic_files = sorted(
                (
                    n for n in self._comic_rar.namelist()
                    if Path(n).suffix.lower() in IMAGE_EXTS
                ),
                key=_natural_sort_key,
            )

    def _open_djvu(self) -> None:
        self.is_fixed_layout = True
        try:
            from app.engine.djvu_engine import DjVuDocument
            self._djvu_doc = DjVuDocument(self.file_path)
        except Exception as exc:
            self._djvu_error = tr("Не удалось открыть DJVU файл:\n{err}", err=exc)

    def _clear_caches(self) -> None:
        self._pixmap_cache.clear()
        self._crop_cache.clear()
        self._words_cache.clear()
        self._toc_cache = None

    def close(self) -> None:
        if self._doc is not None:
            try:
                self._doc.close()
            except Exception:
                pass
            self._doc = None
        if self._comic_zip is not None:
            self._comic_zip.close()
            self._comic_zip = None
        if self._comic_rar is not None:
            self._comic_rar.close()
            self._comic_rar = None
        if self._djvu_doc is not None:
            try:
                self._djvu_doc.close()
            except Exception:
                pass
            self._djvu_doc = None
        self._clear_caches()

    # ── Page count & Reflow ───────────────────────────────────────────────────

    @property
    def page_count(self) -> int:
        if self._doc is not None:
            return len(self._doc)
        if self._djvu_doc is not None:
            return self._djvu_doc.page_count
        if self._comic_files:
            return len(self._comic_files)
        if self._djvu_error:
            return 1
        return 0

    def update_layout(self, settings: ReaderSettings, page_w: float, page_h: float) -> bool:
        """
        Apply updated ReaderSettings and target viewport page dimensions (in pt).
        Returns True if document pagination changed (reflowable relayout occurred).
        """
        old = self.settings
        self.settings = ReaderSettings.from_dict(settings.to_dict())

        page_w = max(280.0, float(page_w))
        page_h = max(360.0, float(page_h))

        if self.is_fixed_layout:
            if old.theme != self.settings.theme or old.tint_pdf_with_theme != self.settings.tint_pdf_with_theme:
                self._pixmap_cache.clear()
            return False

        needs_css_reload = (
            old.theme != self.settings.theme
            or old.font_family != self.settings.font_family
            or old.line_height != self.settings.line_height
            or old.margin_horizontal != self.settings.margin_horizontal
            or old.margin_vertical != self.settings.margin_vertical
            or old.text_align != self.settings.text_align
            or old.paragraph_indent != self.settings.paragraph_indent
        )
        size_changed = (
            abs(page_w - self._layout_w) > 12.0
            or abs(page_h - self._layout_h) > 12.0
            or old.font_size != self.settings.font_size
        )

        self._layout_w = page_w
        self._layout_h = page_h

        if not (needs_css_reload or size_changed):
            return False

        if self._html_bytes is not None:
            self._reopen_html_with_css()
            return True

        if self._doc is not None and self._doc.is_reflowable:
            if needs_css_reload:
                self._doc.close()
                css = build_reflow_css(self.settings, use_archive_font_names=False)
                pymupdf.mupdf.fz_set_user_css(css)
                pymupdf.mupdf.fz_set_use_document_css(0)
                self._doc = pymupdf.open(str(self.file_path))
            self._doc.layout(
                rect=pymupdf.Rect(0, 0, self._layout_w, self._layout_h),
                fontsize=float(self.settings.font_size),
            )
            self._clear_caches()
            return True

        return False

    # ── Page Geometry & Auto Margin Crop ──────────────────────────────────────

    def _get_crop_rect(self, page_idx: int) -> pymupdf.Rect:
        """Detect tight content bounding box on PDF page to trim white margins."""
        assert self._doc is not None
        if page_idx in self._crop_cache:
            return self._crop_cache[page_idx]

        page = self._doc[page_idx]
        full = page.rect
        if not self.is_fixed_layout or full.width <= 0 or full.height <= 0:
            self._crop_cache[page_idx] = full
            return full

        # Render fast low-res grayscale thumbnail to catch both vector text & scanned pages
        scale = 0.25
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
        non_white = arr < 246
        ys, xs = np.where(non_white)
        if len(xs) < 10 or len(ys) < 10:
            self._crop_cache[page_idx] = full
            return full

        pad = 10.0  # comfortable breathing room in pt
        x0 = max(full.x0, float(xs.min()) / scale - pad)
        y0 = max(full.y0, float(ys.min()) / scale - pad)
        x1 = min(full.x1, float(xs.max() + 1) / scale + pad)
        y1 = min(full.y1, float(ys.max() + 1) / scale + pad)

        # Guard against degenerate crops
        if (x1 - x0) < full.width * 0.25 or (y1 - y0) < full.height * 0.2:
            rect = full
        else:
            rect = pymupdf.Rect(x0, y0, x1, y1)

        self._crop_cache[page_idx] = rect
        return rect

    def get_page_size(self, page_idx: int, crop_margins: bool = False) -> tuple[float, float]:
        if page_idx < 0 or page_idx >= self.page_count:
            return (600.0, 800.0)
        if self._doc is not None:
            rect = self._get_crop_rect(page_idx) if (crop_margins and self.is_fixed_layout) else self._doc[page_idx].rect
            return (max(1.0, rect.width), max(1.0, rect.height))
        if self._djvu_doc is not None:
            return self._djvu_doc.get_page_size_pt(page_idx, crop_margins=crop_margins)
        if self._comic_files:
            img = self._load_comic_pil(page_idx)
            return (float(img.width), float(img.height))
        return (640.0, 860.0)

    # ── Page Rendering (HiDPI + Theme Tinting + LRU Cache) ────────────────────

    def _load_comic_pil(self, page_idx: int) -> Image.Image:
        name = self._comic_files[page_idx]
        if self._comic_zip is not None:
            raw = self._comic_zip.read(name)
        else:
            raw = self._comic_rar.read(name)
        return Image.open(io.BytesIO(raw)).convert("RGB")

    def render_page(
        self,
        page_idx: int,
        target_width_px: int,
        target_height_px: int,
        crop_margins: bool = False,
    ) -> QImage:
        """Render page at exact pixel size with LRU caching and theme tinting."""
        theme = get_theme(self.settings.theme)
        use_crop = bool(crop_margins and self.is_fixed_layout)
        tint_fixed = bool(self.is_fixed_layout and self.settings.tint_pdf_with_theme and self.format not in ("CBZ", "CBR"))

        w_px = max(32, int(target_width_px))
        h_px = max(32, int(target_height_px))
        cache_key = (page_idx, w_px, h_px, theme.id, use_crop, tint_fixed)

        if cache_key in self._pixmap_cache:
            self._pixmap_cache.move_to_end(cache_key)
            return self._pixmap_cache[cache_key]

        if self._djvu_error:
            qimg = self._render_error_page(w_px, h_px, self._djvu_error, theme)
        elif self._doc is not None:
            page = self._doc[page_idx]
            clip = self._get_crop_rect(page_idx) if use_crop else page.rect
            sx = w_px / max(1.0, clip.width)
            sy = h_px / max(1.0, clip.height)
            mat = pymupdf.Matrix(sx, sy)
            pix = page.get_pixmap(matrix=mat, clip=clip, alpha=False)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
            if tint_fixed and theme.id != "day":
                arr = apply_theme_to_rgb_array(arr, theme)
            qimg = _rgb_array_to_qimage(arr)
        elif self._djvu_doc is not None:
            arr = self._djvu_doc.render_page_rgb(page_idx, w_px, h_px, crop_margins=use_crop)
            if tint_fixed and theme.id != "day":
                arr = apply_theme_to_rgb_array(arr, theme)
            qimg = _rgb_array_to_qimage(arr)
        elif self._comic_files:
            img = self._load_comic_pil(page_idx)
            img = img.resize((w_px, h_px), Image.Resampling.LANCZOS)
            qimg = _pil_to_qimage(img)
        else:
            qimg = self._render_error_page(w_px, h_px, tr("Пустой документ"), theme)

        self._pixmap_cache[cache_key] = qimg
        while len(self._pixmap_cache) > 64:
            self._pixmap_cache.popitem(last=False)
        return qimg

    def _render_error_page(self, w: int, h: int, message: str, theme: ReadingTheme) -> QImage:
        from PIL import ImageDraw, ImageFont
        from app.themes import hex_to_rgb

        bg = hex_to_rgb(theme.page_bg)
        fg = hex_to_rgb(theme.text_color)
        img = Image.new("RGB", (w, h), bg)
        draw = ImageDraw.Draw(img)
        font = ImageFont.load_default()
        try:
            font = ImageFont.truetype(r"C:\Windows\Fonts\segoeui.ttf", max(16, w // 38))
        except Exception:
            pass
        draw.multiline_text((48, h // 3), message, fill=fg, font=font, spacing=10)
        return _pil_to_qimage(img)

    # ── Words & Text Selection ────────────────────────────────────────────────

    def get_page_words(
        self,
        page_idx: int,
        crop_margins: bool = False,
    ) -> list[tuple[float, float, float, float, str]]:
        """
        Return normalized word boxes [(nx0, ny0, nx1, ny1, word_text), ...] in [0..1]
        coordinates relative to the rendered (possibly cropped) page rect.
        """
        if self._djvu_doc is not None:
            if page_idx < 0 or page_idx >= self._djvu_doc.page_count:
                return []
            return self._djvu_doc.get_page_words(page_idx, crop_margins=bool(crop_margins))

        if self._doc is None or page_idx < 0 or page_idx >= len(self._doc):
            return []

        use_crop = bool(crop_margins and self.is_fixed_layout)
        key = (page_idx, use_crop)
        if key in self._words_cache:
            self._words_cache.move_to_end(key)
            return self._words_cache[key]

        page = self._doc[page_idx]
        clip = self._get_crop_rect(page_idx) if use_crop else page.rect
        cw = max(1.0, clip.width)
        ch = max(1.0, clip.height)

        raw_words = page.get_text("words", clip=clip)
        result: list[tuple[float, float, float, float, str]] = []
        for w in raw_words:
            x0, y0, x1, y1, txt = w[0], w[1], w[2], w[3], w[4]
            nx0 = max(0.0, min(1.0, (x0 - clip.x0) / cw))
            ny0 = max(0.0, min(1.0, (y0 - clip.y0) / ch))
            nx1 = max(0.0, min(1.0, (x1 - clip.x0) / cw))
            ny1 = max(0.0, min(1.0, (y1 - clip.y0) / ch))
            if txt and nx1 > nx0 and ny1 > ny0:
                result.append((nx0, ny0, nx1, ny1, txt))

        self._words_cache[key] = result
        while len(self._words_cache) > 16:
            self._words_cache.popitem(last=False)
        return result

    # ── Table of Contents ─────────────────────────────────────────────────────

    def get_toc(self) -> list[TocItem]:
        if self._toc_cache is not None:
            return self._toc_cache

        items: list[TocItem] = []
        if self._djvu_doc is not None:
            items = self._djvu_doc.get_toc()
        elif self._doc is not None:
            raw_toc = self._doc.get_toc(simple=True) or []
            for entry in raw_toc:
                if len(entry) >= 3:
                    lvl, title, pg = int(entry[0]), str(entry[1]).strip(), int(entry[2]) - 1
                    if title:
                        items.append(TocItem(level=max(1, lvl), title=title, page=max(0, min(pg, self.page_count - 1))))

            # If HTML converter extracted headings but MuPDF TOC is empty, map headings to pages
            if not items and self._html_toc_anchors:
                last_pg = 0
                for lvl, title, _anchor in self._html_toc_anchors[:250]:
                    needle = title[:36].strip()
                    if not needle:
                        continue
                    found_pg = None
                    for p in range(last_pg, len(self._doc)):
                        if self._doc[p].search_for(needle):
                            found_pg = p
                            last_pg = p
                            break
                    if found_pg is not None:
                        items.append(TocItem(level=lvl, title=title, page=found_pg))

        self._toc_cache = items
        return items

    def get_chapter_for_page(self, page_idx: int) -> str:
        toc = self.get_toc()
        current = ""
        for item in toc:
            if item.page <= page_idx:
                current = item.title
            else:
                break
        return current

    # ── Full-Text Search ──────────────────────────────────────────────────────

    def search(self, query: str, crop_margins: bool = False, max_results: int = 250) -> list[SearchMatch]:
        q = query.strip()
        if not q:
            return []
        if self._djvu_doc is not None:
            return self._djvu_doc.search(q, crop_margins=crop_margins, max_results=max_results)
        if self._doc is None:
            return []

        matches: list[SearchMatch] = []
        use_crop = bool(crop_margins and self.is_fixed_layout)
        q_lower = q.lower()

        for page_idx in range(len(self._doc)):
            if len(matches) >= max_results:
                break
            page = self._doc[page_idx]
            clip = self._get_crop_rect(page_idx) if use_crop else page.rect
            rects = page.search_for(q, clip=clip)
            if not rects:
                continue

            cw = max(1.0, clip.width)
            ch = max(1.0, clip.height)
            norm_rects = [
                (
                    max(0.0, min(1.0, (r.x0 - clip.x0) / cw)),
                    max(0.0, min(1.0, (r.y0 - clip.y0) / ch)),
                    max(0.0, min(1.0, (r.x1 - clip.x0) / cw)),
                    max(0.0, min(1.0, (r.y1 - clip.y0) / ch)),
                )
                for r in rects
            ]

            full_text = re.sub(r"\s+", " ", page.get_text("text", clip=clip)).strip()
            pos = full_text.lower().find(q_lower)
            if pos >= 0:
                start = max(0, pos - 45)
                end = min(len(full_text), pos + len(q) + 65)
                snippet = ("…" if start > 0 else "") + full_text[start:end] + ("…" if end < len(full_text) else "")
            else:
                snippet = full_text[:110]

            matches.append(SearchMatch(page=page_idx, snippet=snippet, rects=norm_rects))

        return matches
