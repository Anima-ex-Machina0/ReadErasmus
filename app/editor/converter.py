"""Universal Format Converter & Document Merger (DJVU->PDF, Books->PDF, Merge PDF/DJVU, Export PNG)."""

from __future__ import annotations

import io
import os
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Callable

import pymupdf
from PIL import Image

from app.config import WINDOWS_FONTS_DIR, detect_book_format
from app.editor.djvu_editor import _assemble_djvu_pages, _batch_save_djvu_pages_with
from app.engine.djvu_engine import DjVuDocument
from app.engine.document_engine import BookDocument
from app.i18n import tr
from app.models import ReaderSettings

ProgressCallback = Callable[[int, int, str], None] | None


class ConversionCancelled(InterruptedError):
    """Raised when the user cancels a long-running document conversion."""


def _get_cyrillic_font_path() -> str:
    for name in ("segoeui.ttf", "arial.ttf", "times.ttf"):
        p = WINDOWS_FONTS_DIR / name
        if p.exists():
            return str(p)
    return ""


def convert_djvu_to_pdf(
    djvu_path: Path,
    pdf_path: Path,
    dpi: int = 150,
    jpeg_quality: int = 82,
    progress_cb: ProgressCallback = None,
    cancel_event: threading.Event | None = None,
) -> None:
    """
    Convert a DJVU file into a searchable PDF with a single shared embedded OCR font,
    fast O(N) final save, and TOC bookmarks.
    """
    djvu_doc = DjVuDocument(djvu_path)
    out_pdf = pymupdf.open()
    font_path = _get_cyrillic_font_path()
    ocr_font = pymupdf.Font(fontfile=font_path) if font_path else pymupdf.Font("helv")

    pdf_path = Path(pdf_path).resolve()
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None

    try:
        total = djvu_doc.page_count
        total_steps = total + 3
        for i in range(total):
            if cancel_event is not None and cancel_event.is_set():
                raise ConversionCancelled(tr("Конвертация отменена пользователем"))

            if progress_cb:
                progress_cb(i + 1, total_steps, tr("Конвертация стр. {page} из {total}...", page=i + 1, total=total))

            pw_pt, ph_pt = djvu_doc.get_page_size_pt(i, crop_margins=False)
            w_px = max(120, int(round(pw_pt * dpi / 72.0)))
            h_px = max(120, int(round(ph_pt * dpi / 72.0)))

            rgb = djvu_doc.render_page_rgb(i, w_px, h_px, crop_margins=False)
            pil_img = Image.fromarray(rgb, mode="RGB")
            img_buf = io.BytesIO()
            pil_img.save(img_buf, format="JPEG", quality=max(50, min(95, jpeg_quality)), optimize=False)

            page = out_pdf.new_page(width=pw_pt, height=ph_pt)
            page.insert_image(page.rect, stream=img_buf.getvalue())

            # Embed invisible searchable OCR text layer using ONE shared Font + TextWriter per page
            words = djvu_doc.get_page_words(i, crop_margins=False)
            if words:
                tw = pymupdf.TextWriter(page.rect)
                for nx0, ny0, nx1, ny1, wtxt in words:
                    box_h = max(6.0, (ny1 - ny0) * ph_pt)
                    fs = max(5.0, min(36.0, box_h * 0.85))
                    pt = pymupdf.Point(nx0 * pw_pt, ny1 * ph_pt - box_h * 0.12)
                    try:
                        tw.append(pt, wtxt, font=ocr_font, fontsize=fs)
                    except Exception:
                        pass
                try:
                    tw.write_text(page, render_mode=3)
                except Exception:
                    pass

        if cancel_event is not None and cancel_event.is_set():
            raise ConversionCancelled("Конвертация отменена пользователем")

        # Copy native outline bookmarks safely
        if progress_cb:
            progress_cb(total + 1, total_steps, tr("Перенос оглавления..."))
        try:
            toc = djvu_doc.get_toc()
            if toc:
                out_pdf.set_toc([[t.level, t.title, max(1, min(total, t.page + 1))] for t in toc])
        except Exception:
            pass

        if cancel_event is not None and cancel_event.is_set():
            raise ConversionCancelled("Конвертация отменена пользователем")

        # Subset the single shared font & write PDF fast (O(N), no JPEG zlib recompression)
        if progress_cb:
            progress_cb(total + 2, total_steps, tr("Оптимизация шрифтов и запись PDF на диск..."))
        try:
            out_pdf.subset_fonts()
        except Exception:
            pass

        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_conv_", suffix=".pdf", dir=str(pdf_path.parent))
        os.close(fd)
        tmp_path = Path(tmp_name)
        out_pdf.save(str(tmp_path), garbage=1, deflate=False)
        out_pdf.close()
        os.replace(str(tmp_path), str(pdf_path))
        tmp_path = None

        if progress_cb:
            progress_cb(total_steps, total_steps, tr("Готово!"))
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        try:
            if not out_pdf.is_closed:
                out_pdf.close()
        except Exception:
            pass
        djvu_doc.close()


def convert_document_to_pdf(
    src_path: Path,
    pdf_path: Path,
    dpi: int = 150,
    jpeg_quality: int = 82,
    progress_cb: ProgressCallback = None,
    cancel_event: threading.Event | None = None,
) -> None:
    """Convert any supported document (DJVU, FB2, EPUB, DOCX, RTF, TXT, MOBI, CBZ, Images) to PDF."""
    src_path = Path(src_path).resolve()
    pdf_path = Path(pdf_path).resolve()
    pdf_path.parent.mkdir(parents=True, exist_ok=True)

    ext = src_path.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"):
        with Image.open(src_path) as im:
            iw, ih = im.size
        doc = pymupdf.open()
        pw = float(iw) * 72.0 / 150.0
        ph = float(ih) * 72.0 / 150.0
        pg = doc.new_page(width=max(100.0, pw), height=max(100.0, ph))
        pg.insert_image(pg.rect, filename=str(src_path))
        doc.save(str(pdf_path), garbage=1, deflate=False)
        doc.close()
        return

    fmt = detect_book_format(src_path)
    if fmt == "PDF":
        if src_path != pdf_path:
            shutil.copy2(src_path, pdf_path)
        return
    if fmt == "DJVU":
        convert_djvu_to_pdf(
            src_path,
            pdf_path,
            dpi=dpi,
            jpeg_quality=jpeg_quality,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
        return

    # Reflowable books / DOCX / FB2 / EPUB / TXT / RTF / CBZ / XPS
    settings = ReaderSettings(theme="day", font_family="Georgia", font_size=14, margin_horizontal=42, margin_vertical=36)
    bdoc = BookDocument(src_path, settings)
    try:
        # Layout reflowable books to crisp A4 dimensions (595 x 842 pt)
        if not bdoc.is_fixed_layout:
            bdoc.update_layout(settings, 595.0, 842.0)

        # Fast native MuPDF convert_to_pdf when available for vector output
        if bdoc._doc is not None and not bdoc.format == "CBZ":
            try:
                pdf_bytes = bdoc._doc.convert_to_pdf()
                out_doc = pymupdf.open("pdf", pdf_bytes)
                toc = bdoc.get_toc()
                if toc and len(out_doc) > 0:
                    out_doc.set_toc([[t.level, t.title, max(1, min(len(out_doc), t.page + 1))] for t in toc])
                out_doc.save(str(pdf_path), garbage=1, deflate=True)
                out_doc.close()
                return
            except Exception:
                pass

        # Fallback page-by-page rasterization (CBZ/CBR/etc.)
        out_doc = pymupdf.open()
        total = bdoc.page_count
        total_steps = total + 1
        for i in range(total):
            if cancel_event is not None and cancel_event.is_set():
                raise ConversionCancelled(tr("Конвертация отменена пользователем"))
            if progress_cb:
                progress_cb(i + 1, total_steps, tr("Страница {page} из {total}...", page=i + 1, total=total))
            pw, ph = bdoc.get_page_size(i)
            qimg = bdoc.render_page(i, max(100, int(pw * dpi / 72.0)), max(100, int(ph * dpi / 72.0)))
            ba_bytes = bytes(qimg.bits())
            pil = Image.frombytes("RGB", (qimg.width(), qimg.height()), ba_bytes)
            buf = io.BytesIO()
            pil.save(buf, format="JPEG", quality=max(50, min(95, jpeg_quality)), optimize=False)
            pg = out_doc.new_page(width=pw, height=ph)
            pg.insert_image(pg.rect, stream=buf.getvalue())
        if progress_cb:
            progress_cb(total_steps, total_steps, tr("Запись PDF на диск..."))
        out_doc.save(str(pdf_path), garbage=1, deflate=False)
        out_doc.close()
    finally:
        bdoc.close()


def merge_documents_to_pdf(
    input_paths: list[Path],
    dst_pdf: Path,
    dpi: int = 150,
    progress_cb: ProgressCallback = None,
    cancel_event: threading.Event | None = None,
) -> None:
    """Merge multiple PDF / DJVU / DOCX / FB2 / EPUB / Image files into a single PDF."""
    if not input_paths:
        raise ValueError(tr("Не выбраны файлы для объединения"))

    dst_pdf = Path(dst_pdf).resolve()
    dst_pdf.parent.mkdir(parents=True, exist_ok=True)
    merged = pymupdf.open()
    merged_toc: list[list] = []

    with tempfile.TemporaryDirectory(prefix="readerasmus_merge_") as td:
        tmp_dir = Path(td)
        total = len(input_paths)
        for idx, p in enumerate(input_paths):
            if cancel_event is not None and cancel_event.is_set():
                raise ConversionCancelled(tr("Объединение отменено пользователем"))
            if progress_cb:
                progress_cb(idx + 1, total + 1, tr("Добавление {name}...", name=p.name))
            fmt = detect_book_format(p)
            if fmt == "PDF":
                part_path = p
            else:
                part_path = tmp_dir / f"part_{idx}.pdf"
                convert_document_to_pdf(p, part_path, dpi=dpi, cancel_event=cancel_event)

            part_doc = pymupdf.open(str(part_path))
            try:
                offset = len(merged)
                merged.insert_pdf(part_doc)
                part_toc = part_doc.get_toc(simple=True) or []
                if part_toc:
                    for row in part_toc:
                        merged_toc.append([row[0], row[1], row[2] + offset])
                else:
                    merged_toc.append([1, p.stem, offset + 1])
            finally:
                part_doc.close()

    if merged_toc:
        merged.set_toc(merged_toc)

    if progress_cb:
        progress_cb(len(input_paths) + 1, len(input_paths) + 1, tr("Запись объединённого PDF..."))

    fd, tmp_out = tempfile.mkstemp(prefix=".tmp_merged_", suffix=".pdf", dir=str(dst_pdf.parent))
    os.close(fd)
    merged.save(tmp_out, garbage=1, deflate=False)
    merged.close()
    os.replace(tmp_out, str(dst_pdf))


def merge_djvu_files(input_paths: list[Path], dst_djvu: Path, progress_cb: ProgressCallback = None) -> None:
    """Merge multiple .djvu files directly into one multi-page .djvu using djvm."""
    if not input_paths:
        raise ValueError(tr("Не выбраны файлы DJVU"))
    dst_djvu = Path(dst_djvu).resolve()
    dst_djvu.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="djvu_merge_", ignore_cleanup_errors=True) as td:
        work = Path(td)
        page_files: list[Path] = []
        counter = 0
        for idx, p in enumerate(input_paths):
            if progress_cb:
                progress_cb(idx + 1, len(input_paths), tr("Объединение {name}...", name=p.name))
            ascii_in = work / f"in_{idx}.djvu"
            shutil.copy2(p, ascii_in)
            doc = DjVuDocument(ascii_in)
            n = doc.page_count
            doc.close()
            items: list[tuple[int, str]] = []
            for pi in range(n):
                out_p = work / f"p_{counter:05d}.djvu"
                items.append((pi, out_p.name))
                page_files.append(out_p)
                counter += 1
            _batch_save_djvu_pages_with(ascii_in, items, work)

        out_ascii = work / "merged.djvu"
        _assemble_djvu_pages(page_files, out_ascii)
        fd, tmp_out = tempfile.mkstemp(prefix=".tmp_djvu_", suffix=".djvu", dir=str(dst_djvu.parent))
        os.close(fd)
        shutil.copy2(out_ascii, tmp_out)
        os.replace(tmp_out, str(dst_djvu))


def export_pages_to_images(
    src_path: Path,
    out_dir: Path,
    page_indices: list[int] | None = None,
    fmt: str = "png",
    dpi: int = 150,
) -> list[Path]:
    """Export selected (or all) pages of any supported document to PNG/JPG images."""
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    bdoc = BookDocument(src_path, ReaderSettings(theme="day"))
    saved: list[Path] = []
    try:
        indices = page_indices if page_indices is not None else list(range(bdoc.page_count))
        stem = src_path.stem
        for idx in indices:
            if 0 <= idx < bdoc.page_count:
                pw, ph = bdoc.get_page_size(idx)
                w_px = max(120, int(round(pw * dpi / 72.0)))
                h_px = max(120, int(round(ph * dpi / 72.0)))
                qimg = bdoc.render_page(idx, w_px, h_px)
                out_file = out_dir / f"{stem}_page_{idx + 1:03d}.{fmt.lower()}"
                qimg.save(str(out_file), fmt.upper())
                saved.append(out_file)
    finally:
        bdoc.close()
    return saved
