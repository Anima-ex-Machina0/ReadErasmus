"""PDF Editor: bake visual annotations, text replacements, page management, and TOC editing."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pymupdf
from PIL import Image

from app.editor.annotations import PageAnnotationStore, bake_annotations_to_pdf_page
from app.i18n import tr
from app.models import TocItem


def _atomic_save_pdf(doc: pymupdf.Document, dst_path: Path) -> None:
    dst_path = Path(dst_path).resolve()
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_pdf_", suffix=".pdf", dir=str(dst_path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        doc.save(str(tmp_path), garbage=3, deflate=True)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    doc.close()
    os.replace(str(tmp_path), str(dst_path))


def save_pdf_with_annotations(src_path: Path, dst_path: Path, store: PageAnnotationStore) -> None:
    """Bake annotations from PageAnnotationStore into PDF and save atomically."""
    src = Path(src_path).resolve()
    dst = Path(dst_path).resolve()
    doc = pymupdf.open(str(src))
    try:
        for page_idx in store.modified_pages():
            if 0 <= page_idx < len(doc):
                bake_annotations_to_pdf_page(doc[page_idx], store.get_page(page_idx))
        _atomic_save_pdf(doc, dst)
    except Exception:
        try:
            doc.close()
        except Exception:
            pass
        raise


def _draw_vector_note_page(doc: pymupdf.Document, style: str, w: float, h: float) -> None:
    page = doc.new_page(width=w, height=h)
    if style == "blank":
        return
    shape = page.new_shape()
    step = max(18.0, w / 25.0)
    grid_color = (0.83, 0.88, 0.94)
    if style == "lined":
        y = step * 2.0
        while y < h - step:
            shape.draw_line(pymupdf.Point(0, y), pymupdf.Point(w, y))
            y += step
        shape.finish(color=grid_color, width=0.6)
        shape.commit()
        margin_shape = page.new_shape()
        mx = w * 0.12
        margin_shape.draw_line(pymupdf.Point(mx, 0), pymupdf.Point(mx, h))
        margin_shape.finish(color=(0.94, 0.68, 0.68), width=0.8)
        margin_shape.commit()
    elif style == "grid":
        x = step
        while x < w:
            shape.draw_line(pymupdf.Point(x, 0), pymupdf.Point(x, h))
            x += step
        y = step
        while y < h:
            shape.draw_line(pymupdf.Point(0, y), pymupdf.Point(w, y))
            y += step
        shape.finish(color=grid_color, width=0.5)
        shape.commit()


def apply_pdf_page_plan(src_path: Path, dst_path: Path, page_ops: list[dict]) -> None:
    """
    Rebuild a PDF according to page_ops:
      - {"kind": "source", "src_idx": int, "rotation": int}
      - {"kind": "note", "style": "blank"|"lined"|"grid", "w": float, "h": float}
      - {"kind": "image", "image_path": str}
      - {"kind": "external_pdf", "file_path": str, "src_idx": int}
    """
    src_doc = pymupdf.open(str(src_path))
    out_doc = pymupdf.open()
    ext_docs: dict[str, pymupdf.Document] = {}
    try:
        for op in page_ops:
            kind = op.get("kind")
            if kind == "source":
                idx = int(op["src_idx"])
                if 0 <= idx < len(src_doc):
                    out_doc.insert_pdf(src_doc, from_page=idx, to_page=idx)
                    rot = int(op.get("rotation", 0)) % 360
                    if rot:
                        pg = out_doc[-1]
                        pg.set_rotation((pg.rotation + rot) % 360)
            elif kind == "note":
                w = float(op.get("w", 595.0))
                h = float(op.get("h", 842.0))
                _draw_vector_note_page(out_doc, str(op.get("style", "lined")), w, h)
            elif kind == "image":
                img_path = Path(op["image_path"])
                with Image.open(img_path) as im:
                    iw, ih = im.size
                pw = float(iw) * 72.0 / 150.0
                ph = float(ih) * 72.0 / 150.0
                pg = out_doc.new_page(width=max(100.0, pw), height=max(100.0, ph))
                pg.insert_image(pg.rect, filename=str(img_path))
            elif kind == "external_pdf":
                fpath = str(op["file_path"])
                if fpath not in ext_docs:
                    ext_docs[fpath] = pymupdf.open(fpath)
                edoc = ext_docs[fpath]
                s_idx = int(op.get("src_idx", -1))
                if s_idx < 0:
                    out_doc.insert_pdf(edoc)
                elif 0 <= s_idx < len(edoc):
                    out_doc.insert_pdf(edoc, from_page=s_idx, to_page=s_idx)

        src_doc.close()
        for ed in ext_docs.values():
            ed.close()
        _atomic_save_pdf(out_doc, dst_path)
    except Exception:
        for d in [src_doc, out_doc, *ext_docs.values()]:
            try:
                d.close()
            except Exception:
                pass
        raise


def extract_pdf_pages(src_path: Path, dst_path: Path, page_indices: list[int]) -> None:
    """Save selected 0-based pages from src_path into a new PDF file dst_path."""
    ops = [{"kind": "source", "src_idx": i, "rotation": 0} for i in page_indices]
    apply_pdf_page_plan(src_path, dst_path, ops)


def save_pdf_toc(src_path: Path, dst_path: Path, toc_items: list[TocItem]) -> None:
    """Save edited TOC bookmarks directly into the PDF file."""
    doc = pymupdf.open(str(src_path))
    try:
        max_pg = max(1, len(doc))
        toc_rows = [
            [max(1, int(it.level)), it.title.strip() or tr("Раздел"), max(1, min(max_pg, int(it.page) + 1))]
            for it in toc_items
        ]
        doc.set_toc(toc_rows)
        _atomic_save_pdf(doc, dst_path)
    except Exception:
        try:
            doc.close()
        except Exception:
            pass
        raise
