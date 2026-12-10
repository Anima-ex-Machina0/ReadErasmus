"""Visual markup annotation models, hit-testing, PIL rendering, and PDF baking."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf
from PIL import Image, ImageDraw, ImageFont

from app.config import WINDOWS_FONTS_DIR


def _hex_to_rgb_tuple(hex_color: str) -> tuple[int, int, int]:
    h = (hex_color or "#EF4444").lstrip("#")
    if len(h) != 6:
        return (239, 68, 68)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _hex_to_mupdf_rgb(hex_color: str) -> tuple[float, float, float]:
    r, g, b = _hex_to_rgb_tuple(hex_color)
    return (r / 255.0, g / 255.0, b / 255.0)


def _get_cyrillic_font_path() -> str:
    for name in ("segoeui.ttf", "arial.ttf", "times.ttf"):
        p = WINDOWS_FONTS_DIR / name
        if p.exists():
            return str(p)
    return ""


@dataclass
class StrokeItem:
    kind: str  # "pen" | "highlighter"
    points: list[tuple[float, float]] = field(default_factory=list)
    color: str = "#EF4444"
    width: float = 0.0035  # normalized to page width
    opacity: float = 1.0


@dataclass
class ShapeItem:
    kind: str  # "rect" | "ellipse" | "line" | "arrow" | "whiteout"
    x0: float = 0.0
    y0: float = 0.0
    x1: float = 0.0
    y1: float = 0.0
    color: str = "#EF4444"
    fill_color: str | None = None
    width: float = 0.0035


@dataclass
class TextBoxItem:
    x: float = 0.0
    y: float = 0.0
    w: float = 0.35
    h: float = 0.12
    text: str = ""
    color: str = "#EF4444"
    bg_color: str | None = None
    font_size: float = 14.0  # pt on a ~600pt page


@dataclass
class TextReplaceItem:
    x0: float = 0.0
    y0: float = 0.0
    x1: float = 0.0
    y1: float = 0.0
    new_text: str = ""
    font_size: float = 12.0
    color: str = "#111317"
    bg_color: str = "#FFFFFF"


AnnotationItem = StrokeItem | ShapeItem | TextBoxItem | TextReplaceItem


class PageAnnotationStore:
    """Stores per-page visual annotations with multi-step Undo/Redo support."""

    def __init__(self) -> None:
        self._pages: dict[int, list[AnnotationItem]] = {}
        self._undo_stack: list[tuple[str, int, Any]] = []
        self._redo_stack: list[tuple[str, int, Any]] = []

    def get_page(self, page_idx: int) -> list[AnnotationItem]:
        return list(self._pages.get(page_idx, []))

    def add_item(self, page_idx: int, item: AnnotationItem) -> None:
        lst = self._pages.setdefault(page_idx, [])
        lst.append(item)
        self._undo_stack.append(("add", page_idx, len(lst) - 1))
        self._redo_stack.clear()

    def remove_item(self, page_idx: int, index: int) -> AnnotationItem | None:
        lst = self._pages.get(page_idx)
        if not lst or index < 0 or index >= len(lst):
            return None
        removed = lst.pop(index)
        if not lst:
            self._pages.pop(page_idx, None)
        self._undo_stack.append(("remove", page_idx, (index, removed)))
        self._redo_stack.clear()
        return removed

    def clear_page(self, page_idx: int) -> None:
        lst = self._pages.pop(page_idx, None)
        if lst:
            self._undo_stack.append(("clear_page", page_idx, lst))
            self._redo_stack.clear()

    def undo(self) -> int | None:
        if not self._undo_stack:
            return None
        op, page_idx, payload = self._undo_stack.pop()
        if op == "add":
            lst = self._pages.get(page_idx, [])
            if 0 <= payload < len(lst):
                item = lst.pop(payload)
                if not lst:
                    self._pages.pop(page_idx, None)
                self._redo_stack.append(("add", page_idx, (payload, item)))
        elif op == "remove":
            idx, item = payload
            lst = self._pages.setdefault(page_idx, [])
            idx = max(0, min(len(lst), idx))
            lst.insert(idx, item)
            self._redo_stack.append(("remove", page_idx, idx))
        elif op == "clear_page":
            self._pages[page_idx] = list(payload)
            self._redo_stack.append(("clear_page", page_idx, None))
        return page_idx

    def redo(self) -> int | None:
        if not self._redo_stack:
            return None
        op, page_idx, payload = self._redo_stack.pop()
        if op == "add":
            idx, item = payload
            lst = self._pages.setdefault(page_idx, [])
            idx = max(0, min(len(lst), idx))
            lst.insert(idx, item)
            self._undo_stack.append(("add", page_idx, idx))
        elif op == "remove":
            lst = self._pages.get(page_idx, [])
            if 0 <= payload < len(lst):
                item = lst.pop(payload)
                if not lst:
                    self._pages.pop(page_idx, None)
                self._undo_stack.append(("remove", page_idx, (payload, item)))
        elif op == "clear_page":
            old = self._pages.pop(page_idx, [])
            self._undo_stack.append(("clear_page", page_idx, old))
        return page_idx

    @property
    def can_undo(self) -> bool:
        return bool(self._undo_stack)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo_stack)

    @property
    def has_changes(self) -> bool:
        return any(bool(v) for v in self._pages.values())

    def modified_pages(self) -> list[int]:
        return sorted(p for p, items in self._pages.items() if items)

    def clear_all(self) -> None:
        self._pages.clear()
        self._undo_stack.clear()
        self._redo_stack.clear()


def _dist_point_to_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx = bx - ax
    dy = by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def hit_test_annotation(items: list[AnnotationItem], nx: float, ny: float, tol: float = 0.018) -> int | None:
    """Return top-most item index hit by normalized coordinate (nx, ny), or None."""
    for idx in range(len(items) - 1, -1, -1):
        it = items[idx]
        if isinstance(it, StrokeItem):
            pts = it.points
            if len(pts) == 1:
                if math.hypot(nx - pts[0][0], ny - pts[0][1]) <= tol + it.width:
                    return idx
            for i in range(len(pts) - 1):
                if _dist_point_to_segment(nx, ny, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]) <= tol + it.width:
                    return idx
        elif isinstance(it, ShapeItem):
            if it.kind in ("line", "arrow"):
                if _dist_point_to_segment(nx, ny, it.x0, it.y0, it.x1, it.y1) <= tol + it.width:
                    return idx
            else:
                lo_x, hi_x = min(it.x0, it.x1), max(it.x0, it.x1)
                lo_y, hi_y = min(it.y0, it.y1), max(it.y0, it.y1)
                if it.kind == "whiteout" or it.fill_color:
                    if (lo_x - tol) <= nx <= (hi_x + tol) and (lo_y - tol) <= ny <= (hi_y + tol):
                        return idx
                else:
                    # Border hit or inside near edge
                    in_outer = (lo_x - tol) <= nx <= (hi_x + tol) and (lo_y - tol) <= ny <= (hi_y + tol)
                    in_inner = (lo_x + tol) < nx < (hi_x - tol) and (lo_y + tol) < ny < (hi_y - tol)
                    if in_outer and not in_inner:
                        return idx
        elif isinstance(it, TextBoxItem):
            if (it.x - tol) <= nx <= (it.x + it.w + tol) and (it.y - tol) <= ny <= (it.y + it.h + tol):
                return idx
        elif isinstance(it, TextReplaceItem):
            lo_x, hi_x = min(it.x0, it.x1), max(it.x0, it.x1)
            lo_y, hi_y = min(it.y0, it.y1), max(it.y0, it.y1)
            if (lo_x - tol) <= nx <= (hi_x + tol) and (lo_y - tol) <= ny <= (hi_y + tol):
                return idx
    return None


def _load_pil_font(size_px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    fpath = _get_cyrillic_font_path()
    if fpath:
        try:
            return ImageFont.truetype(fpath, max(8, size_px))
        except Exception:
            pass
    return ImageFont.load_default()


def _wrap_text_pil(draw: ImageDraw.ImageDraw, text: str, font: Any, max_w: int) -> list[str]:
    lines: list[str] = []
    for raw_line in text.splitlines() or [""]:
        words = raw_line.split(" ")
        cur = ""
        for word in words:
            cand = f"{cur} {word}".strip() if cur else word
            bbox = draw.textbbox((0, 0), cand, font=font)
            if bbox[2] - bbox[0] <= max_w or not cur:
                cur = cand
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
    return lines


def render_annotations_to_pil(img: Image.Image, items: list[AnnotationItem]) -> Image.Image:
    """Render annotation items onto a PIL image using RGBA compositing for translucent highlighters."""
    if not items:
        return img

    base = img.convert("RGBA")
    w, h = base.size
    scale_ref = max(1.0, float(w))

    for it in items:
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)

        if isinstance(it, StrokeItem):
            if not it.points:
                continue
            r, g, b = _hex_to_rgb_tuple(it.color)
            alpha = max(10, min(255, int(round(it.opacity * 255))))
            lw = max(2, int(round(it.width * scale_ref)))
            pts = [(int(round(px * w)), int(round(py * h))) for px, py in it.points]
            if len(pts) == 1:
                cx, cy = pts[0]
                rad = max(1, lw // 2)
                draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(r, g, b, alpha))
            else:
                draw.line(pts, fill=(r, g, b, alpha), width=lw, joint="curve")
                rad = max(1, lw // 2)
                for cx, cy in (pts[0], pts[-1]):
                    draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(r, g, b, alpha))

        elif isinstance(it, ShapeItem):
            x0, y0 = int(round(it.x0 * w)), int(round(it.y0 * h))
            x1, y1 = int(round(it.x1 * w)), int(round(it.y1 * h))
            lw = max(2, int(round(it.width * scale_ref)))

            if it.kind == "whiteout":
                fr, fg, fb = _hex_to_rgb_tuple(it.fill_color or "#FFFFFF")
                lo_x, hi_x = min(x0, x1), max(x0, x1)
                lo_y, hi_y = min(y0, y1), max(y0, y1)
                draw.rectangle([lo_x, lo_y, hi_x, hi_y], fill=(fr, fg, fb, 255))
            else:
                r, g, b = _hex_to_rgb_tuple(it.color)
                fill_rgba = None
                if it.fill_color:
                    fr, fg, fb = _hex_to_rgb_tuple(it.fill_color)
                    fill_rgba = (fr, fg, fb, 110)

                if it.kind == "rect":
                    draw.rectangle([min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)], outline=(r, g, b, 255), fill=fill_rgba, width=lw)
                elif it.kind == "ellipse":
                    draw.ellipse([min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)], outline=(r, g, b, 255), fill=fill_rgba, width=lw)
                elif it.kind in ("line", "arrow"):
                    draw.line([(x0, y0), (x1, y1)], fill=(r, g, b, 255), width=lw)
                    if it.kind == "arrow":
                        ang = math.atan2(y1 - y0, x1 - x0)
                        head_len = max(10.0, lw * 4.0)
                        a1 = ang + math.radians(150)
                        a2 = ang - math.radians(150)
                        p2 = (int(round(x1 + head_len * math.cos(a1))), int(round(y1 + head_len * math.sin(a1))))
                        p3 = (int(round(x1 + head_len * math.cos(a2))), int(round(y1 + head_len * math.sin(a2))))
                        draw.polygon([(x1, y1), p2, p3], fill=(r, g, b, 255))

        elif isinstance(it, TextBoxItem):
            bx = int(round(it.x * w))
            by = int(round(it.y * h))
            bw = max(24, int(round(it.w * w)))
            bh = max(16, int(round(it.h * h)))
            if it.bg_color:
                fr, fg, fb = _hex_to_rgb_tuple(it.bg_color)
                draw.rectangle([bx, by, bx + bw, by + bh], fill=(fr, fg, fb, 235))
            r, g, b = _hex_to_rgb_tuple(it.color)
            font_px = max(10, int(round(it.font_size * (w / 600.0))))
            font = _load_pil_font(font_px)
            ty = by + 4
            for line in _wrap_text_pil(draw, it.text, font, max(20, bw - 8)):
                draw.text((bx + 4, ty), line, fill=(r, g, b, 255), font=font)
                ty += int(font_px * 1.25)

        elif isinstance(it, TextReplaceItem):
            lo_x, hi_x = min(int(round(it.x0 * w)), int(round(it.x1 * w))), max(int(round(it.x0 * w)), int(round(it.x1 * w)))
            lo_y, hi_y = min(int(round(it.y0 * h)), int(round(it.y1 * h))), max(int(round(it.y0 * h)), int(round(it.y1 * h)))
            fr, fg, fb = _hex_to_rgb_tuple(it.bg_color)
            draw.rectangle([lo_x, lo_y, hi_x, hi_y], fill=(fr, fg, fb, 255))
            r, g, b = _hex_to_rgb_tuple(it.color)
            font_px = max(10, int(round(it.font_size * (w / 600.0))))
            font = _load_pil_font(font_px)
            ty = lo_y + 2
            for line in _wrap_text_pil(draw, it.new_text, font, max(20, (hi_x - lo_x) - 4)):
                draw.text((lo_x + 2, ty), line, fill=(r, g, b, 255), font=font)
                ty += int(font_px * 1.22)

        base = Image.alpha_composite(base, overlay)

    return base.convert("RGB")


def bake_annotations_to_pdf_page(page: pymupdf.Page, items: list[AnnotationItem]) -> None:
    """Permanently bake visual annotations and text replacements into a PyMuPDF PDF page."""
    if not items:
        return

    rect = page.rect
    pw = max(1.0, rect.width)
    ph = max(1.0, rect.height)
    font_path = _get_cyrillic_font_path()

    # 1. Process true PDF text replacements first via redaction annotations
    replacements = [it for it in items if isinstance(it, TextReplaceItem)]
    if replacements:
        for rep in replacements:
            r = pymupdf.Rect(
                rect.x0 + min(rep.x0, rep.x1) * pw,
                rect.y0 + min(rep.y0, rep.y1) * ph,
                rect.x0 + max(rep.x0, rep.x1) * pw,
                rect.y0 + max(rep.y0, rep.y1) * ph,
            )
            page.add_redact_annot(r, fill=_hex_to_mupdf_rgb(rep.bg_color))
        page.apply_redactions()

        for rep in replacements:
            r = pymupdf.Rect(
                rect.x0 + min(rep.x0, rep.x1) * pw,
                rect.y0 + min(rep.y0, rep.y1) * ph,
                rect.x0 + max(rep.x0, rep.x1) * pw,
                rect.y0 + max(rep.y0, rep.y1) * ph,
            )
            if rep.new_text:
                kwargs: dict[str, Any] = {
                    "fontsize": max(6.0, float(rep.font_size)),
                    "color": _hex_to_mupdf_rgb(rep.color),
                }
                if font_path:
                    kwargs["fontname"] = "f_ru"
                    kwargs["fontfile"] = font_path
                page.insert_textbox(r, rep.new_text, **kwargs)

    # 2. Bake strokes, shapes, whiteouts, and text boxes
    for it in items:
        if isinstance(it, StrokeItem):
            if not it.points:
                continue
            shape = page.new_shape()
            pts = [pymupdf.Point(rect.x0 + px * pw, rect.y0 + py * ph) for px, py in it.points]
            lw = max(0.8, it.width * pw)
            if len(pts) == 1:
                shape.draw_circle(pts[0], lw * 0.5)
                shape.finish(
                    color=_hex_to_mupdf_rgb(it.color),
                    fill=_hex_to_mupdf_rgb(it.color),
                    stroke_opacity=it.opacity,
                    fill_opacity=it.opacity,
                )
            else:
                shape.draw_polyline(pts)
                shape.finish(
                    color=_hex_to_mupdf_rgb(it.color),
                    width=lw,
                    stroke_opacity=it.opacity,
                    lineCap=1,
                    lineJoin=1,
                )
            shape.commit()

        elif isinstance(it, ShapeItem):
            shape = page.new_shape()
            p0 = pymupdf.Point(rect.x0 + it.x0 * pw, rect.y0 + it.y0 * ph)
            p1 = pymupdf.Point(rect.x0 + it.x1 * pw, rect.y0 + it.y1 * ph)
            r = pymupdf.Rect(min(p0.x, p1.x), min(p0.y, p1.y), max(p0.x, p1.x), max(p0.y, p1.y))
            lw = max(0.8, it.width * pw)

            if it.kind == "whiteout":
                fc = _hex_to_mupdf_rgb(it.fill_color or "#FFFFFF")
                shape.draw_rect(r)
                shape.finish(color=fc, fill=fc)
            elif it.kind == "rect":
                shape.draw_rect(r)
                shape.finish(
                    color=_hex_to_mupdf_rgb(it.color),
                    fill=_hex_to_mupdf_rgb(it.fill_color) if it.fill_color else None,
                    fill_opacity=0.35 if it.fill_color else 1.0,
                    width=lw,
                )
            elif it.kind == "ellipse":
                shape.draw_oval(r)
                shape.finish(
                    color=_hex_to_mupdf_rgb(it.color),
                    fill=_hex_to_mupdf_rgb(it.fill_color) if it.fill_color else None,
                    fill_opacity=0.35 if it.fill_color else 1.0,
                    width=lw,
                )
            elif it.kind in ("line", "arrow"):
                c = _hex_to_mupdf_rgb(it.color)
                shape.draw_line(p0, p1)
                shape.finish(color=c, width=lw, lineCap=1)
                if it.kind == "arrow":
                    ang = math.atan2(p1.y - p0.y, p1.x - p0.x)
                    head_len = max(8.0, lw * 4.0)
                    a1 = ang + math.radians(150)
                    a2 = ang - math.radians(150)
                    hp2 = pymupdf.Point(p1.x + head_len * math.cos(a1), p1.y + head_len * math.sin(a1))
                    hp3 = pymupdf.Point(p1.x + head_len * math.cos(a2), p1.y + head_len * math.sin(a2))
                    shape.draw_polyline([p1, hp2, hp3, p1])
                    shape.finish(color=c, fill=c, width=0.5)
            shape.commit()

        elif isinstance(it, TextBoxItem):
            r = pymupdf.Rect(
                rect.x0 + it.x * pw,
                rect.y0 + it.y * ph,
                rect.x0 + (it.x + it.w) * pw,
                rect.y0 + (it.y + it.h) * ph,
            )
            if it.bg_color:
                shape = page.new_shape()
                bg = _hex_to_mupdf_rgb(it.bg_color)
                shape.draw_rect(r)
                shape.finish(color=bg, fill=bg, fill_opacity=0.92)
                shape.commit()
            if it.text:
                kwargs = {
                    "fontsize": max(6.0, float(it.font_size) * (pw / 600.0)),
                    "color": _hex_to_mupdf_rgb(it.color),
                }
                if font_path:
                    kwargs["fontname"] = "f_ru"
                    kwargs["fontfile"] = font_path
                page.insert_textbox(r, it.text, **kwargs)


def make_note_sheet_pil(style: str = "lined", width: int = 1240, height: int = 1754) -> Image.Image:
    """Create a crisp student notebook sheet ('blank', 'lined', or 'grid')."""
    img = Image.new("RGB", (width, height), (255, 255, 255))
    if style == "blank":
        return img

    draw = ImageDraw.Draw(img)
    step = max(24, int(round(width / 25)))
    line_color = (212, 224, 240)
    margin_color = (240, 175, 175)

    if style == "lined":
        y = step * 2
        while y < height - step:
            draw.line([(0, y), (width, y)], fill=line_color, width=2)
            y += step
        # Classic left student notebook margin line
        mx = int(width * 0.12)
        draw.line([(mx, 0), (mx, height)], fill=margin_color, width=2)
    elif style == "grid":
        x = step
        while x < width:
            draw.line([(x, 0), (x, height)], fill=line_color, width=1)
            x += step
        y = step
        while y < height:
            draw.line([(0, y), (width, y)], fill=line_color, width=1)
            y += step

    return img
