"""Interactive HiDPI Book Canvas: Single/Spread view, word selection, quote & search highlights."""

from __future__ import annotations

import bisect
import json
import math
import time
from collections import OrderedDict
from dataclasses import dataclass

from app.qt_compat import event_pos
from app.qt_compat.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from app.qt_compat.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QWheelEvent,
)
from app.qt_compat.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QMenu,
    QPushButton,
    QScrollBar,
    QWidget,
)

from app.editor.annotations import (
    AnnotationItem,
    PageAnnotationStore,
    ShapeItem,
    StrokeItem,
    TextBoxItem,
    TextReplaceItem,
    hit_test_annotation,
)
from app.engine.document_engine import BookDocument
from app.i18n import tr
from app.models import HIGHLIGHT_COLORS, Quote, ReaderSettings, get_highlight_color_name
from app.themes import get_theme


@dataclass
class PageSlot:
    page_idx: int
    rect: QRect  # Logical widget coordinates where this page is drawn


class SelectionActionPopup(QFrame):
    """Floating selection toolbar for ReadErasmus: 5 highlight colors, Remove, Note, Copy."""

    highlight_chosen = Signal(str)  # color_id
    remove_requested = Signal()
    note_requested = Signal()
    copy_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("SettingsPopover")
        self.setStyleSheet(
            """
            QFrame#SettingsPopover {
                background-color: #1F242D;
                border: 1px solid #3B4252;
                border-radius: 10px;
            }
            QPushButton {
                background: transparent;
                color: #F3F4F6;
                border: none;
                border-radius: 6px;
                padding: 5px 9px;
                font-size: 12px;
                font-weight: 500;
            }
            QPushButton:hover {
                background: rgba(255,255,255,0.12);
            }
            """
        )
        hl = QHBoxLayout(self)
        hl.setContentsMargins(8, 6, 8, 6)
        hl.setSpacing(6)

        self._color_dots: dict[str, QPushButton] = {}
        for cid, info in HIGHLIGHT_COLORS.items():
            dot = QPushButton("")
            dot.setFixedSize(22, 22)
            dot.setCursor(Qt.CursorShape.PointingHandCursor)
            dot.clicked.connect(lambda checked=False, c=cid: self.highlight_chosen.emit(c))
            self._color_dots[cid] = dot
            hl.addWidget(dot)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setStyleSheet("background: #3B4252; max-width: 1px;")
        hl.addWidget(sep)

        self.btn_remove = QPushButton(tr("Снять"))
        self.btn_remove.setToolTip(tr("Убрать цветное выделение"))
        self.btn_remove.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_remove.setStyleSheet(
            "QPushButton { color: #FCA5A5; } QPushButton:hover { background: rgba(239,68,68,0.18); }"
        )
        self.btn_remove.clicked.connect(self.remove_requested.emit)
        self.btn_remove.hide()
        hl.addWidget(self.btn_remove)

        btn_note = QPushButton(tr("Заметка"))
        btn_note.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_note.clicked.connect(self.note_requested.emit)
        hl.addWidget(btn_note)

        btn_copy = QPushButton(tr("Копировать"))
        btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_copy.clicked.connect(self.copy_requested.emit)
        hl.addWidget(btn_copy)

        self.set_active_color(None)
        self.adjustSize()
        self.hide()

    def set_active_color(self, active_color: str | None) -> None:
        for cid, dot in self._color_dots.items():
            info = HIGHLIGHT_COLORS[cid]
            cname = get_highlight_color_name(cid)
            if cid == active_color:
                dot.setText("✓")
                dot.setToolTip(tr("Нажмите снова, чтобы снять выделение ({color})", color=cname))
                dot.setStyleSheet(
                    f"QPushButton {{ background: {info['hex']}; color: #111317; font-weight: 700; "
                    f"font-size: 12px; border-radius: 11px; border: 2px solid #FFFFFF; padding: 0; }}"
                    f"QPushButton:hover {{ border: 2px solid #FCA5A5; }}"
                )
            else:
                dot.setText("")
                dot.setToolTip(tr("Выделить ({color})", color=cname))
                dot.setStyleSheet(
                    f"QPushButton {{ background: {info['hex']}; border-radius: 11px; "
                    f"border: 1px solid rgba(0,0,0,0.25); padding: 0; }}"
                    f"QPushButton:hover {{ border: 2px solid #FFFFFF; }}"
                )
        self.btn_remove.setVisible(active_color is not None)
        self.adjustSize()


class ReaderCanvas(QWidget):
    """
    Renders 1 or 2 pages of BookDocument with:
    - HiDPI crisp rendering
    - Word-level drag selection -> Quote / Highlight / Toggle / Copy
    - Persistent quote highlights & search highlights
    - Mouse wheel page turning / panning & Ctrl+Wheel zoom/font scaling
    """

    page_changed = Signal(int, int)            # current_page, total_pages
    quote_create_requested = Signal(int, str, list, str, bool)  # page, text, norm_rects, color, ask_note
    quote_update_requested = Signal(int, str, bool)             # quote_id, new_color, ask_note
    quote_delete_requested = Signal(list)                       # list[int] quote_ids
    zoom_delta_requested = Signal(int)         # +1 or -1 (font size or PDF zoom)
    toggle_chrome_requested = Signal()
    canvas_clicked = Signal()
    annotations_changed = Signal()
    text_replace_requested = Signal(int, tuple, str)  # page_idx, norm_rect, existing_text
    ocr_requested = Signal()

    _SCROLL_PAD_TOP = 18
    _SCROLL_GAP = 16
    _SCROLL_COL_GAP = 14
    _SCROLL_PAD_BOT = 36
    _VSCROLL_W = 14

    def __init__(self, doc: BookDocument, settings: ReaderSettings, parent=None) -> None:
        super().__init__(parent)
        self.doc = doc
        self.settings = settings
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)

        self.current_page: int = 0
        self._page_slots: list[PageSlot] = []

        # Pan offset when fixed-layout PDF is zoomed larger than viewport
        self._pan_x: float = 0.0
        self._pan_y: float = 0.0
        self._wheel_accum: int = 0

        # Virtual continuous scroll state (multi-page view_mode == "scroll")
        self._scroll_y: float = 0.0
        self._scroll_cols: int = 1
        self._scroll_layout_key: tuple | None = None
        self._scroll_measured: dict[int, tuple[float, float]] = {}
        self._scroll_widths: list[float] = []
        self._scroll_heights: list[float] = []
        self._scroll_row_heights: list[float] = []
        self._scroll_row_tops: list[float] = []
        self._scroll_total_h: float = 0.0
        self._last_vscroll_state: tuple | None = None
        self._vscroll = QScrollBar(Qt.Orientation.Vertical, self)
        self._vscroll.hide()
        self._vscroll.valueChanged.connect(self._on_vscroll_changed)

        # Render caches & progressive paint / smooth resize timers
        self._qpixmap_cache: OrderedDict[tuple, QPixmap] = OrderedDict()
        self._latest_qpixmap_by_page: dict[int, QPixmap] = {}
        self._resizing_live: bool = False
        self._resize_sharp_timer = QTimer(self)
        self._resize_sharp_timer.setSingleShot(True)
        self._resize_sharp_timer.setInterval(140)
        self._resize_sharp_timer.timeout.connect(self._on_resize_settled)

        self._progressive_paint_timer = QTimer(self)
        self._progressive_paint_timer.setSingleShot(True)
        self._progressive_paint_timer.setInterval(1)
        self._progressive_paint_timer.timeout.connect(self.update)

        self._scroll_active_timer = QTimer(self)
        self._scroll_active_timer.setSingleShot(True)
        self._scroll_active_timer.setInterval(180)

        # Persistent overlays
        self._quotes_by_page: dict[int, list[Quote]] = {}
        self._search_rects_by_page: dict[int, list[tuple[float, float, float, float]]] = {}
        self._active_search_page: int = -1

        # Interactive cross-page text selection state
        self._selecting: bool = False
        self._sel_anchor: tuple[int, int] | None = None
        self._sel_end: tuple[int, int] | None = None
        self._sel_text: str = ""
        self._sel_text_by_page: dict[int, str] = {}
        self._sel_rects_by_page: dict[int, list[list[float]]] = {}
        self._active_quote: Quote | None = None
        self._overlapping_quotes: list[Quote] = []
        self._popup_was_open_on_press: bool = False
        self._press_pos: QPoint | None = None
        self._dragged: bool = False
        self._last_drag_pos: QPoint | None = None

        self._drag_scroll_timer = QTimer(self)
        self._drag_scroll_timer.setInterval(30)
        self._drag_scroll_timer.timeout.connect(self._on_drag_scroll_tick)

        self._toast_text: str = ""
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)

        # Visual Markup / Editor mode state
        self.edit_mode: bool = False
        self.active_tool: str = "select"
        self.draw_color: str = "#EF4444"
        self.draw_width: float = 0.0035
        self.draw_font_size: float = 14.0
        self.annotation_store: PageAnnotationStore = PageAnnotationStore()
        self._drawing_page: int = -1
        self._draft_points: list[tuple[float, float]] = []
        self._draft_rect: tuple[float, float, float, float] | None = None

        # Debounced relayout timer for reflowable books on window resize
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(120)
        self._resize_timer.timeout.connect(self._relayout_reflowable)

        # Floating selection popup
        self._popup = SelectionActionPopup(self)
        self._popup.highlight_chosen.connect(self._on_popup_highlight)
        self._popup.remove_requested.connect(self._on_popup_remove)
        self._popup.note_requested.connect(self._on_popup_note)
        self._popup.copy_requested.connect(self._on_popup_copy)

    # ── External State Setters ────────────────────────────────────────────────

    def set_quotes(self, quotes: list[Quote]) -> None:
        self._quotes_by_page.clear()
        for q in quotes:
            self._quotes_by_page.setdefault(q.page, []).append(q)
        self.update()

    def set_search_highlights(
        self,
        rects_by_page: dict[int, list[tuple[float, float, float, float]]],
        active_page: int = -1,
    ) -> None:
        self._search_rects_by_page = rects_by_page
        self._active_search_page = active_page
        self.update()

    def clear_selection(self) -> None:
        self._selecting = False
        self._drag_scroll_timer.stop()
        self._sel_anchor = None
        self._sel_end = None
        self._sel_text = ""
        self._sel_text_by_page = {}
        self._sel_rects_by_page = {}
        self._active_quote = None
        self._overlapping_quotes = []
        self._popup.hide()
        self.update()

    def _clear_toast(self) -> None:
        self._toast_text = ""
        self.update()

    def _show_toast(self, text: str, duration_ms: int = 1800) -> None:
        self._toast_text = text
        self._toast_timer.start(max(400, duration_ms))
        self.update()

    def _clear_pixmap_caches(self) -> None:
        self._qpixmap_cache.clear()
        self._latest_qpixmap_by_page.clear()

    def reset_document(self, doc: BookDocument) -> None:
        self.doc = doc
        self._clear_pixmap_caches()
        self._invalidate_scroll_layout(clear_measured=True)
        self.apply_settings(self.settings, preserve_progress=False)

    def apply_settings(self, settings: ReaderSettings, preserve_progress: bool = True) -> None:
        old_total = max(1, self.doc.page_count)
        frac = self.current_page / float(max(1, old_total - 1)) if old_total > 1 else 0.0
        prev_mode = self.settings.view_mode
        prev_crop = self.settings.crop_margins
        prev_theme = self.settings.theme
        prev_tint = self.settings.tint_pdf_with_theme

        self.settings = settings
        self._pan_x = 0.0
        self._pan_y = 0.0
        self.clear_selection()

        if prev_theme != settings.theme or prev_tint != settings.tint_pdf_with_theme or prev_crop != settings.crop_margins:
            self._clear_pixmap_caches()

        if not self.doc.is_fixed_layout:
            pw, ph = self._compute_reflow_page_pt()
            changed = self.doc.update_layout(settings, pw, ph)
            if changed:
                self._clear_pixmap_caches()
                self._invalidate_scroll_layout(clear_measured=True)
            if changed and preserve_progress and self.doc.page_count > 1:
                self.current_page = max(0, min(self.doc.page_count - 1, int(round(frac * (self.doc.page_count - 1)))))
        else:
            self.doc.update_layout(settings, 600, 800)
            if prev_crop != settings.crop_margins:
                self._invalidate_scroll_layout(clear_measured=True)
            else:
                self._invalidate_scroll_layout(clear_measured=False)

        self._clamp_page()
        if self.is_scroll_mode:
            if prev_mode != "scroll":
                self._ensure_scroll_layout(preserve_anchor=False)
                cols = max(1, self._scroll_cols)
                row = self.current_page // cols
                if 0 <= row < len(self._scroll_row_tops):
                    self._scroll_y = max(0.0, self._scroll_row_tops[row] - self._SCROLL_PAD_TOP)
                self._sync_vscroll()
            else:
                self._ensure_scroll_layout(preserve_anchor=True)
                self._sync_vscroll()
        elif self._vscroll.isVisible():
            self._vscroll.hide()
            self._last_vscroll_state = None

        self.page_changed.emit(self.current_page, self.doc.page_count)
        self.update()

    def _compute_reflow_page_pt(self) -> tuple[float, float]:
        """Compute ideal ergonomic page dimensions in pt for single, spread, or scroll view."""
        vw = max(420, self.width())
        vh = max(460, self.height())
        footer_h = 26 if self.settings.show_footer else 0
        avail_h = max(380, vh - 36 - footer_h)

        if self.settings.view_mode == "spread" and vw >= 820:
            avail_w = min(640, (vw - 64) // 2)
        elif self.settings.view_mode == "scroll" and int(getattr(self.settings, "scroll_columns", 1)) != 1 and vw >= 600:
            cfg = int(getattr(self.settings, "scroll_columns", 1))
            cols = min(cfg, max(1, (vw - 40) // 280)) if cfg in (2, 3) else max(2, min(4, (vw - 40) // 300))
            if cols > 1:
                col_w = max(280, (vw - 64 - self._SCROLL_COL_GAP * (cols - 1)) // cols)
                avail_w = min(640, col_w)
            else:
                avail_w = min(780, vw - 56)
        else:
            # Cap single-column reading measure for comfortable PC reading on wide monitors
            avail_w = min(780, vw - 56)

        # Convert logical pixels to MuPDF pt (72 dpi vs 96 dpi -> 0.75)
        return (max(300.0, avail_w * 0.75), max(380.0, avail_h * 0.75))

    def _relayout_reflowable(self) -> None:
        if not self.doc.is_fixed_layout and self.width() > 200 and self.height() > 200:
            self.apply_settings(self.settings, preserve_progress=True)

    # ── Navigation & Virtual Scroll Layout ────────────────────────────────────

    @property
    def is_scroll_mode(self) -> bool:
        return self.settings.view_mode == "scroll" and self.doc.page_count > 0

    @property
    def is_spread(self) -> bool:
        return self.settings.view_mode == "spread" and self.width() >= 760 and self.doc.page_count > 1

    def _step(self) -> int:
        if self.is_scroll_mode:
            return max(1, self._scroll_cols)
        return 2 if self.is_spread else 1

    def _clamp_page(self) -> None:
        total = self.doc.page_count
        if total <= 0:
            self.current_page = 0
            return
        self.current_page = max(0, min(total - 1, self.current_page))
        if self.is_spread and self.current_page % 2 == 1 and self.current_page > 0:
            self.current_page -= 1

    def go_to_page(self, page_idx: int) -> None:
        self.clear_selection()
        self._pan_x = 0.0
        self._pan_y = 0.0
        self.current_page = max(0, min(max(0, self.doc.page_count - 1), page_idx))
        self._clamp_page()
        if self.is_scroll_mode:
            self._ensure_scroll_layout(preserve_anchor=False)
            cols = max(1, self._scroll_cols)
            row = self.current_page // cols
            if 0 <= row < len(self._scroll_row_tops):
                footer_h = 26 if self.settings.show_footer else 0
                view_h = max(120, self.height() - footer_h)
                max_scroll = max(0.0, self._scroll_total_h - view_h)
                target_y = max(0.0, self._scroll_row_tops[row] - self._SCROLL_PAD_TOP)
                self._scroll_y = min(max_scroll, target_y)
            self._sync_vscroll()
        self.page_changed.emit(self.current_page, self.doc.page_count)
        self.update()

    def scrub_to_page(self, page_idx: int) -> None:
        """Preview/scroll to a target page during live slider scrubbing without emitting page_changed."""
        self.clear_selection()
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._scroll_active_timer.start()
        raw_pg = max(0, min(max(0, self.doc.page_count - 1), page_idx))
        self.current_page = raw_pg
        self._clamp_page()
        if self.is_scroll_mode:
            self._ensure_scroll_layout(preserve_anchor=False)
            cols = max(1, self._scroll_cols)
            row = raw_pg // cols
            if 0 <= row < len(self._scroll_row_tops):
                footer_h = 26 if self.settings.show_footer else 0
                view_h = max(120, self.height() - footer_h)
                max_scroll = max(0.0, self._scroll_total_h - view_h)
                row_top = self._scroll_row_tops[row]
                row_h = self._scroll_row_heights[row] if row < len(self._scroll_row_heights) else 0.0
                frac_in_row = (raw_pg % cols) / cols
                target_y = max(0.0, row_top - self._SCROLL_PAD_TOP + frac_in_row * (row_h + self._SCROLL_GAP))
                self._scroll_y = min(max_scroll, target_y)
            self._sync_vscroll()
        self.update()

    def next_page(self) -> None:
        if self.current_page + self._step() < self.doc.page_count:
            self.go_to_page(self.current_page + self._step())
        elif self.current_page < self.doc.page_count - 1:
            self.go_to_page(self.doc.page_count - 1)

    def prev_page(self) -> None:
        if self.current_page > 0:
            self.go_to_page(max(0, self.current_page - self._step()))

    def _invalidate_scroll_layout(self, clear_measured: bool = False) -> None:
        self._scroll_layout_key = None
        if clear_measured:
            self._scroll_measured.clear()
            self._scroll_widths = []
            self._scroll_heights = []
            self._scroll_row_heights = []
            self._scroll_row_tops = []
            self._scroll_total_h = 0.0

    def _scroll_viewport_dims(self) -> tuple[float, float, float, bool]:
        footer_h = 26 if self.settings.show_footer else 0
        avail_w = float(max(120, self.width() - 44 - self._VSCROLL_W))
        avail_page_h = float(max(120, self.height() - 36 - footer_h))
        view_h = float(max(120, self.height() - footer_h))
        crop = bool(self.settings.crop_margins and self.doc.is_fixed_layout)
        return avail_w, avail_page_h, view_h, crop

    def _effective_scroll_columns(self, avail_w: float) -> int:
        if self.doc.page_count <= 1:
            return 1
        cfg = int(getattr(self.settings, "scroll_columns", 1))
        if cfg == 1:
            return 1
        if cfg in (2, 3):
            return max(1, min(cfg, int((avail_w + self._SCROLL_COL_GAP) // 180)))
        target_col = max(210.0, 320.0 * self.settings.pdf_zoom)
        return max(2, min(4, int((avail_w + self._SCROLL_COL_GAP) // target_col))) if avail_w >= 480 else 1

    def _scroll_page_size(self, pw: float, ph: float, avail_w: float, avail_page_h: float, cols: int) -> tuple[float, float]:
        if cols <= 1:
            return self._scaled_size(pw, ph, avail_w, avail_page_h)
        cell_w = max(120.0, (avail_w - self._SCROLL_COL_GAP * (cols - 1)) / cols)
        if not self.doc.is_fixed_layout:
            scale = min(cell_w / pw, avail_page_h / ph)
            return max(80.0, pw * scale), max(80.0, ph * scale)
        mode = self.settings.pdf_fit_mode
        if mode == "fit_width":
            scale = (cell_w / pw) * self.settings.pdf_zoom
        elif mode == "custom":
            scale = (96.0 / 72.0) * self.settings.pdf_zoom
        else:  # fit_page
            scale = min(cell_w / pw, (avail_page_h * 0.92) / ph) * self.settings.pdf_zoom
        return max(80.0, pw * scale), max(80.0, ph * scale)

    def _ensure_scroll_layout(self, preserve_anchor: bool = True) -> None:
        total = self.doc.page_count
        if total <= 0:
            self._scroll_widths = []
            self._scroll_heights = []
            self._scroll_row_heights = []
            self._scroll_row_tops = []
            self._scroll_total_h = 0.0
            self._scroll_layout_key = None
            return

        avail_w, avail_page_h, view_h, crop = self._scroll_viewport_dims()
        cols = self._effective_scroll_columns(avail_w)
        key = (
            total,
            cols,
            self.width(),
            self.height(),
            self.settings.pdf_fit_mode,
            round(self.settings.pdf_zoom, 3),
            crop,
            self.settings.font_size if not self.doc.is_fixed_layout else 0,
            self.settings.show_footer,
        )
        if self._scroll_layout_key == key and len(self._scroll_heights) == total:
            return

        anchor_page = max(0, min(total - 1, self.current_page))
        local_frac = 0.0
        old_cols = max(1, self._scroll_cols)
        prev_row = anchor_page // old_cols
        had_prev = (
            preserve_anchor
            and self._scroll_layout_key is not None
            and len(self._scroll_heights) == total
            and 0 <= prev_row < len(self._scroll_row_tops)
        )
        if had_prev:
            old_h = max(1.0, self._scroll_row_heights[prev_row])
            local_frac = max(0.0, min(1.0, (self._scroll_y - self._scroll_row_tops[prev_row]) / old_h))

        # Measure only anchor_page lazily as default size estimate for unvisited pages (O(1) on 1000+ pages)
        if anchor_page not in self._scroll_measured:
            self._scroll_measured[anchor_page] = self.doc.get_page_size(anchor_page, crop_margins=crop)
        def_pw, def_ph = self._scroll_measured[anchor_page]
        def_dw, def_dh = self._scroll_page_size(def_pw, def_ph, avail_w, avail_page_h, cols)

        widths: list[float] = []
        heights: list[float] = []
        for i in range(total):
            m = self._scroll_measured.get(i)
            if m is not None:
                dw, dh = self._scroll_page_size(m[0], m[1], avail_w, avail_page_h, cols)
            else:
                dw, dh = def_dw, def_dh
            widths.append(dw)
            heights.append(dh)

        row_heights: list[float] = []
        row_tops: list[float] = []
        cur_y = float(self._SCROLL_PAD_TOP)
        for start in range(0, total, cols):
            end = min(total, start + cols)
            rh = max(heights[start:end])
            row_tops.append(cur_y)
            row_heights.append(rh)
            cur_y += rh + self._SCROLL_GAP

        self._scroll_cols = cols
        self._scroll_widths = widths
        self._scroll_heights = heights
        self._scroll_row_heights = row_heights
        self._scroll_row_tops = row_tops
        self._scroll_total_h = max(view_h, cur_y - self._SCROLL_GAP + self._SCROLL_PAD_BOT)
        self._scroll_layout_key = key

        anchor_row = anchor_page // cols
        max_scroll = max(0.0, self._scroll_total_h - view_h)
        if had_prev and 0 <= anchor_row < len(row_tops):
            target = max(0.0, row_tops[anchor_row] - self._SCROLL_PAD_TOP + local_frac * row_heights[anchor_row])
            self._scroll_y = min(max_scroll, target)
        else:
            self._scroll_y = max(0.0, min(max_scroll, self._scroll_y))

    def _measure_scroll_page_if_needed(self, page_idx: int, avail_w: float, avail_page_h: float, crop: bool) -> None:
        if page_idx in self._scroll_measured or page_idx < 0 or page_idx >= len(self._scroll_heights):
            return
        cols = max(1, self._scroll_cols)
        pw, ph = self.doc.get_page_size(page_idx, crop_margins=crop)
        self._scroll_measured[page_idx] = (pw, ph)
        dw, dh = self._scroll_page_size(pw, ph, avail_w, avail_page_h, cols)
        self._scroll_widths[page_idx] = dw
        self._scroll_heights[page_idx] = dh

        row = page_idx // cols
        if row >= len(self._scroll_row_heights):
            return
        r_start = row * cols
        r_end = min(len(self._scroll_heights), r_start + cols)
        old_rh = self._scroll_row_heights[row]
        new_rh = max(self._scroll_heights[r_start:r_end])
        delta = new_rh - old_rh
        if abs(delta) > 1.0:
            self._scroll_row_heights[row] = new_rh
            for k in range(row + 1, len(self._scroll_row_tops)):
                self._scroll_row_tops[k] += delta
            self._scroll_total_h = max(avail_page_h, self._scroll_total_h + delta)
            if self._scroll_row_tops[row] < self._scroll_y:
                self._scroll_y = max(0.0, self._scroll_y + delta)

    def _sync_vscroll(self) -> None:
        if not self.is_scroll_mode:
            if self._vscroll.isVisible():
                self._vscroll.hide()
            self._last_vscroll_state = None
            return
        footer_h = 26 if self.settings.show_footer else 0
        view_h = max(120, self.height() - footer_h)
        max_scroll = max(0, int(round(self._scroll_total_h - view_h)))
        geom = (max(0, self.width() - self._VSCROLL_W), 0, self._VSCROLL_W, view_h)
        should_show = max_scroll > 0
        state_key = (*geom, max_scroll, view_h, should_show)
        if self._last_vscroll_state != state_key:
            self._vscroll.setGeometry(*geom)
            self._vscroll.blockSignals(True)
            self._vscroll.setRange(0, max_scroll)
            self._vscroll.setPageStep(view_h)
            self._vscroll.setSingleStep(60)
            self._vscroll.blockSignals(False)
            if self._vscroll.isVisible() != should_show:
                self._vscroll.setVisible(should_show)
            if should_show:
                self._vscroll.raise_()
            self._last_vscroll_state = state_key

        target_val = max(0, min(max_scroll, int(round(self._scroll_y))))
        if self._vscroll.value() != target_val:
            self._vscroll.blockSignals(True)
            self._vscroll.setValue(target_val)
            self._vscroll.blockSignals(False)

    def _on_vscroll_changed(self, value: int) -> None:
        if not self.is_scroll_mode:
            return
        self._scroll_active_timer.start()
        self._popup.hide()
        self._scroll_y = float(max(0, value))
        self._update_current_page_from_scroll()
        self.update()

    def _update_current_page_from_scroll(self) -> None:
        if not self._scroll_row_tops:
            return
        footer_h = 26 if self.settings.show_footer else 0
        view_h = max(120, self.height() - footer_h)
        probe_y = self._scroll_y + view_h * 0.35
        row = bisect.bisect_right(self._scroll_row_tops, probe_y) - 1
        row = max(0, min(len(self._scroll_row_tops) - 1, row))
        idx = min(self.doc.page_count - 1, max(0, row * max(1, self._scroll_cols)))
        if idx != self.current_page:
            self.current_page = idx
            self.page_changed.emit(self.current_page, self.doc.page_count)

    def scroll_by(self, delta_px: float) -> None:
        if not self.is_scroll_mode:
            return
        self._scroll_active_timer.start()
        self._ensure_scroll_layout(preserve_anchor=True)
        footer_h = 26 if self.settings.show_footer else 0
        view_h = max(120, self.height() - footer_h)
        max_scroll = max(0.0, self._scroll_total_h - view_h)
        self._scroll_y = max(0.0, min(max_scroll, self._scroll_y + delta_px))
        self._popup.hide()
        self._update_current_page_from_scroll()
        self._sync_vscroll()
        self.update()

    def _compute_scroll_slots(self) -> list[PageSlot]:
        self._ensure_scroll_layout(preserve_anchor=True)
        if not self._scroll_row_tops:
            self._sync_vscroll()
            return []

        avail_w, avail_page_h, view_h, crop = self._scroll_viewport_dims()
        vw = float(max(120, self.width() - (self._VSCROLL_W if self._scroll_total_h > view_h else 0)))
        cols = max(1, self._scroll_cols)
        total = len(self._scroll_heights)
        num_rows = len(self._scroll_row_tops)

        top_vis = self._scroll_y - 40.0
        bot_vis = self._scroll_y + view_h + 40.0
        start_row = max(0, bisect.bisect_right(self._scroll_row_tops, top_vis) - 1)

        # Measure pages in visible rows lazily
        r = start_row
        while r < num_rows and self._scroll_row_tops[r] <= bot_vis:
            r_start = r * cols
            r_end = min(total, r_start + cols)
            for pg_i in range(r_start, r_end):
                self._measure_scroll_page_if_needed(pg_i, avail_w, avail_page_h, crop)
            r += 1

        max_scroll = max(0.0, self._scroll_total_h - view_h)
        self._scroll_y = max(0.0, min(max_scroll, self._scroll_y))
        self._sync_vscroll()

        top_vis = self._scroll_y - 40.0
        bot_vis = self._scroll_y + view_h + 40.0
        start_row = max(0, bisect.bisect_right(self._scroll_row_tops, top_vis) - 1)

        slots: list[PageSlot] = []
        r = start_row
        while r < num_rows and self._scroll_row_tops[r] <= bot_vis:
            row_top = self._scroll_row_tops[r]
            row_h = self._scroll_row_heights[r]
            if row_top + row_h >= top_vis:
                r_start = r * cols
                r_end = min(total, r_start + cols)
                cnt = r_end - r_start
                row_w = sum(self._scroll_widths[r_start:r_end]) + self._SCROLL_COL_GAP * max(0, cnt - 1)
                cur_x = (vw - row_w) / 2.0 + self._pan_x
                for pg_i in range(r_start, r_end):
                    dw = self._scroll_widths[pg_i]
                    dh = self._scroll_heights[pg_i]
                    y_off = max(0.0, (row_h - dh) / 2.0)
                    y = int(round(row_top + y_off - self._scroll_y))
                    slots.append(PageSlot(pg_i, QRect(int(round(cur_x)), y, int(round(dw)), int(round(dh)))))
                    cur_x += dw + self._SCROLL_COL_GAP
            r += 1
        return slots

    # ── Page Slot Geometry ────────────────────────────────────────────────────

    def _compute_page_slots(self) -> list[PageSlot]:
        if self.doc.page_count <= 0:
            if self._vscroll.isVisible():
                self._vscroll.hide()
            self._last_vscroll_state = None
            return []

        if self.is_scroll_mode:
            return self._compute_scroll_slots()

        if self._vscroll.isVisible():
            self._vscroll.hide()
        self._last_vscroll_state = None

        vw = self.width()
        vh = self.height()
        footer_h = 26 if self.settings.show_footer else 0
        pad_y = 18
        avail_w = max(120, vw - 44)
        avail_h = max(120, vh - pad_y * 2 - footer_h)

        pages = [self.current_page]
        if self.is_spread and self.current_page + 1 < self.doc.page_count:
            pages.append(self.current_page + 1)

        crop = self.settings.crop_margins and self.doc.is_fixed_layout

        if len(pages) == 1:
            p_idx = pages[0]
            pw, ph = self.doc.get_page_size(p_idx, crop_margins=crop)
            dw, dh = self._scaled_size(pw, ph, avail_w, avail_h)
            x = int((vw - dw) / 2 + self._pan_x)
            y = int(pad_y + max(0, (avail_h - dh) / 2) + self._pan_y)
            return [PageSlot(p_idx, QRect(x, y, int(dw), int(dh)))]

        # Two-page spread
        gap = 6
        half_w = (avail_w - gap) / 2.0
        pw1, ph1 = self.doc.get_page_size(pages[0], crop_margins=crop)
        pw2, ph2 = self.doc.get_page_size(pages[1], crop_margins=crop)

        dw1, dh1 = self._scaled_size(pw1, ph1, half_w, avail_h)
        dw2, dh2 = self._scaled_size(pw2, ph2, half_w, avail_h)

        total_w = dw1 + gap + dw2
        max_h = max(dh1, dh2)
        start_x = int((vw - total_w) / 2 + self._pan_x)
        top_y = int(pad_y + max(0, (avail_h - max_h) / 2) + self._pan_y)

        r1 = QRect(start_x, int(top_y + (max_h - dh1) / 2), int(dw1), int(dh1))
        r2 = QRect(int(start_x + dw1 + gap), int(top_y + (max_h - dh2) / 2), int(dw2), int(dh2))
        return [PageSlot(pages[0], r1), PageSlot(pages[1], r2)]

    def _scaled_size(self, pw: float, ph: float, avail_w: float, avail_h: float) -> tuple[float, float]:
        if not self.doc.is_fixed_layout:
            # Fit cleanly within available viewport preserving exact aspect ratio
            scale = min(avail_w / pw, avail_h / ph)
            return pw * scale, ph * scale

        mode = self.settings.pdf_fit_mode
        if mode == "fit_width":
            scale = (avail_w / pw) * self.settings.pdf_zoom
        elif mode == "custom":
            scale = (96.0 / 72.0) * self.settings.pdf_zoom
        else:  # fit_page
            scale = min(avail_w / pw, avail_h / ph) * self.settings.pdf_zoom

        return max(80.0, pw * scale), max(80.0, ph * scale)

    # ── Painting ──────────────────────────────────────────────────────────────

    def _paint_page_placeholder(self, painter: QPainter, r: QRect, page_idx: int, theme) -> None:
        painter.fillRect(r, QColor(theme.page_bg))
        painter.setPen(QColor(theme.muted_text))
        font = QFont("Segoe UI", 10)
        painter.setFont(font)
        painter.drawText(r, Qt.AlignmentFlag.AlignCenter, tr("Стр. {page}", page=page_idx + 1))

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        theme = get_theme(self.settings.theme)
        painter.fillRect(self.rect(), QColor(theme.canvas_bg))

        self._page_slots = self._compute_page_slots()
        dpr = max(1.0, self.devicePixelRatioF())
        crop = self.settings.crop_margins and self.doc.is_fixed_layout
        tint_fixed = bool(
            self.doc.is_fixed_layout and self.settings.tint_pdf_with_theme and self.doc.format not in ("CBZ", "CBR")
        )

        frame_start = time.monotonic()
        rendered_new = 0
        needs_more = False

        for slot in self._page_slots:
            r = slot.rect

            # Subtle page elevation shadow
            shadow_color = QColor(0, 0, 0, 70 if theme.is_dark else 36)
            painter.fillRect(r.adjusted(3, 4, 5, 6), shadow_color)

            # Fast QPixmap lookup -> scaled fallback during live resize / progressive frame budget -> HiDPI render
            w_px = max(32, int(round(r.width() * dpr)))
            h_px = max(32, int(round(r.height() * dpr)))
            cache_key = (slot.page_idx, w_px, h_px, theme.id, crop, tint_fixed)

            cached_pm = self._qpixmap_cache.get(cache_key)
            if cached_pm is not None:
                self._qpixmap_cache.move_to_end(cache_key)
                painter.drawPixmap(r, cached_pm)
            elif self._resizing_live:
                fallback = self._latest_qpixmap_by_page.get(slot.page_idx)
                if fallback is not None and not fallback.isNull():
                    painter.drawPixmap(r, fallback)
                else:
                    self._paint_page_placeholder(painter, r, slot.page_idx, theme)
            elif rendered_new == 0 or (time.monotonic() - frame_start) < 0.022:
                qimg = self.doc.render_page(slot.page_idx, w_px, h_px, crop_margins=crop)
                pm = QPixmap.fromImage(qimg)
                pm.setDevicePixelRatio(dpr)
                self._qpixmap_cache[cache_key] = pm
                while len(self._qpixmap_cache) > 64:
                    self._qpixmap_cache.popitem(last=False)
                self._latest_qpixmap_by_page[slot.page_idx] = pm
                if len(self._latest_qpixmap_by_page) > 160:
                    oldest_key = next(iter(self._latest_qpixmap_by_page))
                    if oldest_key != slot.page_idx:
                        self._latest_qpixmap_by_page.pop(oldest_key, None)
                painter.drawPixmap(r, pm)
                rendered_new += 1
            else:
                fallback = self._latest_qpixmap_by_page.get(slot.page_idx)
                if fallback is not None and not fallback.isNull():
                    painter.drawPixmap(r, fallback)
                else:
                    self._paint_page_placeholder(painter, r, slot.page_idx, theme)
                needs_more = True

            # Crisp border / spine divider
            painter.setPen(QPen(QColor(theme.divider), 1))
            painter.drawRect(r)

            # Draw saved Quote highlights
            for q in self._quotes_by_page.get(slot.page_idx, []):
                self._paint_quote_highlights(painter, r, q)

            # Draw Search Match highlights
            if slot.page_idx in self._search_rects_by_page:
                is_active = slot.page_idx == self._active_search_page
                fill = QColor(245, 158, 11, 130 if is_active else 75)
                border = QColor(245, 158, 11, 220)
                for nx0, ny0, nx1, ny1 in self._search_rects_by_page[slot.page_idx]:
                    hr = self._norm_to_widget_rect(r, nx0, ny0, nx1, ny1)
                    painter.fillRect(hr, fill)
                    if is_active:
                        painter.setPen(QPen(border, 1.2))
                        painter.drawRect(hr)

            # Draw live cross-page text selection highlight
            sel_rects = self._sel_rects_by_page.get(slot.page_idx)
            if sel_rects:
                sel_fill = QColor(59, 130, 246, 95)
                for nx0, ny0, nx1, ny1 in sel_rects:
                    hr = self._norm_to_widget_rect(r, nx0, ny0, nx1, ny1)
                    painter.fillRect(hr, sel_fill)

            # Draw committed visual markup annotations
            for ann in self.annotation_store.get_page(slot.page_idx):
                self._paint_annotation_item(painter, r, ann)

            # Draw live in-progress drawing preview
            if self._drawing_page == slot.page_idx:
                if self._draft_points:
                    is_hl = self.active_tool == "highlighter"
                    draft_stroke = StrokeItem(
                        kind="highlighter" if is_hl else "pen",
                        points=self._draft_points,
                        color=self.draw_color,
                        width=self.draw_width * (4.0 if is_hl else 1.0),
                        opacity=0.38 if is_hl else 1.0,
                    )
                    self._paint_annotation_item(painter, r, draft_stroke)
                elif self._draft_rect is not None:
                    dx0, dy0, dx1, dy1 = self._draft_rect
                    if self.active_tool == "replace_text":
                        hr = self._norm_to_widget_rect(r, min(dx0, dx1), min(dy0, dy1), max(dx0, dx1), max(dy0, dy1))
                        painter.setPen(QPen(QColor("#3B82F6"), 1.5, Qt.PenStyle.DashLine))
                        painter.fillRect(hr, QColor(59, 130, 246, 45))
                        painter.drawRect(hr)
                    else:
                        draft_shape = ShapeItem(
                            kind=self.active_tool,
                            x0=dx0, y0=dy0, x1=dx1, y1=dy1,
                            color=self.draw_color,
                            fill_color="#FFFFFF" if self.active_tool == "whiteout" else None,
                            width=self.draw_width,
                        )
                        self._paint_annotation_item(painter, r, draft_shape)

        # Subtle center book spine shadow in two-page spread mode
        if self.is_spread and len(self._page_slots) == 2:
            mid_x = (self._page_slots[0].rect.right() + self._page_slots[1].rect.left()) // 2
            top_y = min(self._page_slots[0].rect.top(), self._page_slots[1].rect.top())
            bot_y = max(self._page_slots[0].rect.bottom(), self._page_slots[1].rect.bottom())
            painter.setPen(QPen(QColor(0, 0, 0, 55), 2))
            painter.drawLine(mid_x, top_y, mid_x, bot_y)

        # Minimal footer bar inside canvas
        if self.settings.show_footer and self.doc.page_count > 0:
            self._paint_footer(painter, theme)

        # Subtle floating feedback toast (e.g. "Скопировано (124 симв.)")
        if self._toast_text:
            painter.save()
            font = QFont("Segoe UI", 9)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            fm = painter.fontMetrics()
            tw = fm.horizontalAdvance(self._toast_text) + 26
            th = 28
            tx = max(12, (self.width() - tw) // 2)
            ty = max(12, self.height() - (58 if self.settings.show_footer else 36))
            rect = QRectF(tx, ty, tw, th)
            painter.setPen(QPen(QColor("#E59A2B"), 1))
            painter.setBrush(QColor(22, 25, 31, 232))
            painter.drawRoundedRect(rect, 8, 8)
            painter.setPen(QColor("#F3F4F6"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._toast_text)
            painter.restore()

        painter.end()
        if needs_more and not self._progressive_paint_timer.isActive():
            self._progressive_paint_timer.start()

    def _norm_to_widget_rect(self, page_rect: QRect, nx0: float, ny0: float, nx1: float, ny1: float) -> QRectF:
        return QRectF(
            page_rect.left() + nx0 * page_rect.width(),
            page_rect.top() + ny0 * page_rect.height(),
            max(2.0, (nx1 - nx0) * page_rect.width()),
            max(2.0, (ny1 - ny0) * page_rect.height()),
        )

    def _paint_quote_highlights(self, painter: QPainter, page_rect: QRect, quote: Quote) -> None:
        try:
            rects = json.loads(quote.rects_json or "[]")
        except Exception:
            return
        hex_c = HIGHLIGHT_COLORS.get(quote.color, HIGHLIGHT_COLORS["yellow"])["hex"]
        c = QColor(hex_c)
        c.setAlpha(98)
        for item in rects:
            if len(item) == 4:
                hr = self._norm_to_widget_rect(page_rect, item[0], item[1], item[2], item[3])
                painter.fillRect(hr, c)

    def _paint_annotation_item(self, painter: QPainter, page_rect: QRect, item: AnnotationItem) -> None:
        pw = max(1.0, float(page_rect.width()))
        ph = max(1.0, float(page_rect.height()))
        painter.save()

        if isinstance(item, StrokeItem):
            if not item.points:
                painter.restore()
                return
            c = QColor(item.color)
            c.setAlphaF(max(0.05, min(1.0, item.opacity)))
            lw = max(1.5, item.width * pw)
            pen = QPen(c, lw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if len(item.points) == 1:
                pt = QPointF(page_rect.left() + item.points[0][0] * pw, page_rect.top() + item.points[0][1] * ph)
                painter.drawPoint(pt)
            else:
                path = QPainterPath()
                p0 = item.points[0]
                path.moveTo(page_rect.left() + p0[0] * pw, page_rect.top() + p0[1] * ph)
                for px, py in item.points[1:]:
                    path.lineTo(page_rect.left() + px * pw, page_rect.top() + py * ph)
                painter.drawPath(path)

        elif isinstance(item, ShapeItem):
            x0 = page_rect.left() + item.x0 * pw
            y0 = page_rect.top() + item.y0 * ph
            x1 = page_rect.left() + item.x1 * pw
            y1 = page_rect.top() + item.y1 * ph
            rect = QRectF(min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0))
            lw = max(1.5, item.width * pw)

            if item.kind == "whiteout":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(QColor(item.fill_color or "#FFFFFF")))
                painter.drawRect(rect)
            elif item.kind in ("rect", "ellipse"):
                painter.setPen(QPen(QColor(item.color), lw))
                if item.fill_color:
                    fc = QColor(item.fill_color)
                    fc.setAlpha(90)
                    painter.setBrush(QBrush(fc))
                else:
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                if item.kind == "rect":
                    painter.drawRect(rect)
                else:
                    painter.drawEllipse(rect)
            elif item.kind in ("line", "arrow"):
                c = QColor(item.color)
                painter.setPen(QPen(c, lw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                painter.drawLine(QPointF(x0, y0), QPointF(x1, y1))
                if item.kind == "arrow":
                    ang = math.atan2(y1 - y0, x1 - x0)
                    head_len = max(10.0, lw * 4.0)
                    p2 = QPointF(x1 + head_len * math.cos(ang + math.radians(150)), y1 + head_len * math.sin(ang + math.radians(150)))
                    p3 = QPointF(x1 + head_len * math.cos(ang - math.radians(150)), y1 + head_len * math.sin(ang - math.radians(150)))
                    painter.setBrush(QBrush(c))
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawPolygon(QPolygonF([QPointF(x1, y1), p2, p3]))

        elif isinstance(item, TextBoxItem):
            rect = QRectF(
                page_rect.left() + item.x * pw,
                page_rect.top() + item.y * ph,
                max(24.0, item.w * pw),
                max(18.0, item.h * ph),
            )
            if item.bg_color:
                bg = QColor(item.bg_color)
                bg.setAlpha(235)
                painter.fillRect(rect, bg)
            painter.setPen(QPen(QColor(item.color), 1, Qt.PenStyle.DashLine))
            painter.drawRect(rect)
            px_size = max(8, int(round(item.font_size * (pw / 600.0))))
            font = QFont("Segoe UI")
            font.setPixelSize(px_size)
            painter.setFont(font)
            painter.setPen(QColor(item.color))
            painter.drawText(rect.adjusted(4, 3, -4, -3), Qt.TextFlag.TextWordWrap, item.text)

        elif isinstance(item, TextReplaceItem):
            rect = self._norm_to_widget_rect(
                page_rect,
                min(item.x0, item.x1),
                min(item.y0, item.y1),
                max(item.x0, item.x1),
                max(item.y0, item.y1),
            )
            painter.fillRect(rect, QColor(item.bg_color))
            painter.setPen(QPen(QColor("#3B82F6"), 1, Qt.PenStyle.DotLine))
            painter.drawRect(rect)
            px_size = max(8, int(round(item.font_size * (pw / 600.0))))
            font = QFont("Segoe UI")
            font.setPixelSize(px_size)
            painter.setFont(font)
            painter.setPen(QColor(item.color))
            painter.drawText(rect.adjusted(2, 1, -2, -1), Qt.TextFlag.TextWordWrap, item.new_text)

        painter.restore()

    def _paint_footer(self, painter: QPainter, theme) -> None:
        total = self.doc.page_count
        pct = int(round((self.current_page / float(max(1, total - 1))) * 100)) if total > 1 else 100
        chapter = self.doc.get_chapter_for_page(self.current_page)
        if self.is_scroll_mode:
            painter.fillRect(QRect(0, self.height() - 26, self.width(), 26), QColor(theme.canvas_bg))
            if self._page_slots:
                lo_p = self._page_slots[0].page_idx + 1
                hi_p = self._page_slots[-1].page_idx + 1
                pg_text = (
                    tr("Стр. {start}–{end} из {total}  ·  {pct}%", start=lo_p, end=hi_p, total=total, pct=pct)
                    if hi_p > lo_p
                    else tr("Стр. {page} из {total}  ·  {pct}%", page=lo_p, total=total, pct=pct)
                )
            else:
                pg_text = tr("Стр. {page} из {total}  ·  {pct}%", page=self.current_page + 1, total=total, pct=pct)
        elif len(self._page_slots) == 2:
            pg_text = tr(
                "Стр. {start}–{end} из {total}  ·  {pct}%",
                start=self.current_page + 1,
                end=self.current_page + 2,
                total=total,
                pct=pct,
            )
        else:
            pg_text = tr("Стр. {page} из {total}  ·  {pct}%", page=self.current_page + 1, total=total, pct=pct)

        font = QFont("Segoe UI", 9)
        painter.setFont(font)
        painter.setPen(QColor(theme.muted_text))

        y = self.height() - 8
        right_margin = 24 + (self._VSCROLL_W if self.is_scroll_mode and self._vscroll.isVisible() else 0)
        if chapter:
            fm = painter.fontMetrics()
            elided = fm.elidedText(chapter, Qt.TextElideMode.ElideRight, max(120, self.width() // 2))
            painter.drawText(24, y, elided)

        painter.drawText(
            QRect(0, self.height() - 24, self.width() - right_margin, 20),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            pg_text,
        )

    # ── Mouse Interaction & Word Selection ────────────────────────────────────

    def _hit_test_word(self, pos: QPoint) -> tuple[int, int] | None:
        """Return (page_idx, word_index) closest to widget point if inside a page slot."""
        crop = self.settings.crop_margins and self.doc.is_fixed_layout
        for slot in self._page_slots:
            if not slot.rect.contains(pos):
                continue
            words = self.doc.get_page_words(slot.page_idx, crop_margins=crop)
            if not words:
                return None
            nx = (pos.x() - slot.rect.left()) / max(1.0, slot.rect.width())
            ny = (pos.y() - slot.rect.top()) / max(1.0, slot.rect.height())

            # First check exact hit inside a word box
            for idx, (x0, y0, x1, y1, _) in enumerate(words):
                if (x0 - 0.01) <= nx <= (x1 + 0.01) and (y0 - 0.008) <= ny <= (y1 + 0.008):
                    return slot.page_idx, idx

            # Otherwise find nearest word on same line or nearest overall
            best_idx = -1
            best_dist = 1e9
            for idx, (x0, y0, x1, y1, _) in enumerate(words):
                cx = (x0 + x1) * 0.5
                cy = (y0 + y1) * 0.5
                # Weight vertical distance strongly so line selection feels natural
                d = abs(cx - nx) + abs(cy - ny) * 4.0
                if d < best_dist:
                    best_dist = d
                    best_idx = idx
            if best_idx >= 0 and best_dist < 0.25:
                return slot.page_idx, best_idx
        return None

    def _hit_test_word_for_drag(self, pos: QPoint) -> tuple[int, int] | None:
        """Hit-test word at pos; if cursor is between pages or near edge during drag, snap to nearest edge word."""
        direct = self._hit_test_word(pos)
        if direct is not None:
            return direct
        if not self._page_slots:
            return None

        crop = self.settings.crop_margins and self.doc.is_fixed_layout
        # Prefer visible slot closest vertically (or horizontal neighbor in spread) to cursor
        def slot_dist(s: PageSlot) -> float:
            dy = 0.0
            if pos.y() < s.rect.top():
                dy = float(s.rect.top() - pos.y())
            elif pos.y() > s.rect.bottom():
                dy = float(pos.y() - s.rect.bottom())
            dx = 0.0
            if pos.x() < s.rect.left():
                dx = float(s.rect.left() - pos.x())
            elif pos.x() > s.rect.right():
                dx = float(pos.x() - s.rect.right())
            return dy * 2.0 + dx

        for slot in sorted(self._page_slots, key=slot_dist):
            words = self.doc.get_page_words(slot.page_idx, crop_margins=crop)
            if not words:
                continue
            if pos.y() <= slot.rect.top():
                return slot.page_idx, 0
            if pos.y() >= slot.rect.bottom():
                return slot.page_idx, len(words) - 1
            # Same vertical band horizontally outside slot: match nearest line
            ny = max(0.0, min(1.0, (pos.y() - slot.rect.top()) / max(1.0, float(slot.rect.height()))))
            nx = max(0.0, min(1.0, (pos.x() - slot.rect.left()) / max(1.0, float(slot.rect.width()))))
            best_idx = 0
            best_d = 1e9
            for idx, (x0, y0, x1, y1, _) in enumerate(words):
                d = abs((y0 + y1) * 0.5 - ny) * 4.0 + abs((x0 + x1) * 0.5 - nx)
                if d < best_d:
                    best_d = d
                    best_idx = idx
            return slot.page_idx, best_idx
        return None

    @staticmethod
    def _words_to_clean_text(words: list[tuple[float, float, float, float, str]]) -> str:
        """Assemble selected words preserving natural line breaks and paragraph gaps."""
        if not words:
            return ""
        heights = [max(0.008, w[3] - w[1]) for w in words]
        avg_h = sum(heights) / max(1, len(heights))

        lines: list[tuple[float, float, list[str]]] = []
        for x0, y0, x1, y1, txt in words:
            t = txt.strip()
            if not t:
                continue
            if not lines or abs(y0 - lines[-1][0]) > max(0.012, avg_h * 0.65):
                lines.append((y0, y1, [t]))
            else:
                lines[-1][2].append(t)

        if not lines:
            return ""
        out_parts: list[str] = [" ".join(lines[0][2])]
        for idx in range(1, len(lines)):
            gap = lines[idx][0] - lines[idx - 1][1]
            sep = "\n\n" if gap > avg_h * 1.4 else "\n"
            out_parts.append(sep + " ".join(lines[idx][2]))
        return "".join(out_parts).strip()

    @staticmethod
    def _merge_word_rects(words: list[tuple[float, float, float, float, str]]) -> list[list[float]]:
        """Merge adjacent words on the same horizontal line into clean continuous highlight rects."""
        merged: list[list[float]] = []
        for x0, y0, x1, y1, _ in words:
            if merged and abs(merged[-1][1] - y0) < 0.012 and x0 >= merged[-1][0] - 0.01:
                merged[-1][0] = min(merged[-1][0], x0)
                merged[-1][1] = min(merged[-1][1], y0)
                merged[-1][2] = max(merged[-1][2], x1)
                merged[-1][3] = max(merged[-1][3], y1)
            else:
                merged.append([round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)])
        return merged

    def _update_selection_from_anchors(self) -> None:
        if self._sel_anchor is None or self._sel_end is None:
            self._sel_text = ""
            self._sel_text_by_page = {}
            self._sel_rects_by_page = {}
            return

        (p_lo, w_lo), (p_hi, w_hi) = sorted((self._sel_anchor, self._sel_end))
        if p_hi - p_lo > 60:
            p_hi = p_lo + 60

        crop = self.settings.crop_margins and self.doc.is_fixed_layout
        rects_map: dict[int, list[list[float]]] = {}
        text_map: dict[int, str] = {}
        ordered_texts: list[str] = []

        for pg in range(p_lo, p_hi + 1):
            words = self.doc.get_page_words(pg, crop_margins=crop)
            if not words:
                continue
            start_i = max(0, min(len(words) - 1, w_lo)) if pg == p_lo else 0
            end_i = max(0, min(len(words) - 1, w_hi)) if pg == p_hi else (len(words) - 1)
            if p_lo == p_hi and start_i > end_i:
                start_i, end_i = end_i, start_i
            selected = words[start_i : end_i + 1]
            if not selected:
                continue
            pg_text = self._words_to_clean_text(selected)
            if pg_text:
                text_map[pg] = pg_text
                ordered_texts.append(pg_text)
            rects_map[pg] = self._merge_word_rects(selected)

        self._sel_rects_by_page = rects_map
        self._sel_text_by_page = text_map
        self._sel_text = "\n\n".join(ordered_texts).strip()

    def _click_turn_direction(self, pos: QPoint) -> int:
        """
        Return -1 for previous-page edge zone, +1 for next-page edge zone, or 0 for center.
        Uses both the actual rendered page edges (25% / >=72px) and outer canvas margins
        so clicking the left/right edge of a centered page works reliably on wide monitors.
        """
        vw = max(1.0, float(self.width()))
        if self._page_slots:
            book_left = float(self._page_slots[0].rect.left())
            book_right = float(self._page_slots[-1].rect.right())
            book_w = max(1.0, book_right - book_left)
            edge_w = min(book_w * 0.32, max(72.0, book_w * 0.25))
            if pos.x() <= book_left + edge_w or pos.x() <= vw * 0.22:
                return -1
            if pos.x() >= book_right - edge_w or pos.x() >= vw * 0.78:
                return 1
            return 0

        rel_x = pos.x() / vw
        if rel_x < 0.22:
            return -1
        if rel_x > 0.78:
            return 1
        return 0

    def set_edit_tool(self, edit_mode: bool, tool: str = "select") -> None:
        self.edit_mode = edit_mode
        self.active_tool = tool if edit_mode else "select"
        self._drawing_page = -1
        self._draft_points = []
        self._draft_rect = None
        if edit_mode and tool != "select":
            self.clear_selection()
        else:
            self.update()

    def _pos_to_page_norm(self, pos: QPoint) -> tuple[int, float, float] | None:
        for slot in self._page_slots:
            if slot.rect.contains(pos):
                nx = max(0.0, min(1.0, (pos.x() - slot.rect.left()) / max(1.0, float(slot.rect.width()))))
                ny = max(0.0, min(1.0, (pos.y() - slot.rect.top()) / max(1.0, float(slot.rect.height()))))
                return slot.page_idx, nx, ny
        return None

    def _gather_words_in_rect(self, page_idx: int, nx0: float, ny0: float, nx1: float, ny1: float) -> str:
        lo_x, hi_x = min(nx0, nx1), max(nx0, nx1)
        lo_y, hi_y = min(ny0, ny1), max(ny0, ny1)
        crop = self.settings.crop_margins and self.doc.is_fixed_layout
        words = self.doc.get_page_words(page_idx, crop_margins=crop)
        picked = []
        for wx0, wy0, wx1, wy1, wtxt in words:
            cx = (wx0 + wx1) * 0.5
            cy = (wy0 + wy1) * 0.5
            if lo_x <= cx <= hi_x and lo_y <= cy <= hi_y:
                picked.append(wtxt)
        return " ".join(picked).strip()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.setFocus()
        self.canvas_clicked.emit()
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event_pos(event)
            self._press_pos = pos
            self._dragged = False
            self._popup_was_open_on_press = self._popup.isVisible()
            self._popup.hide()

            # Visual Markup / Editing tools branch
            if self.edit_mode and self.active_tool != "select":
                norm_hit = self._pos_to_page_norm(pos)
                if norm_hit is None:
                    return
                pg, nx, ny = norm_hit
                if self.active_tool == "eraser":
                    idx = hit_test_annotation(self.annotation_store.get_page(pg), nx, ny)
                    if idx is not None:
                        self.annotation_store.remove_item(pg, idx)
                        self.annotations_changed.emit()
                        self.update()
                    return
                if self.active_tool == "textbox":
                    text, ok = QInputDialog.getMultiLineText(self, tr("Добавить текст"), tr("Введите текст на страницу:"))
                    if ok and text.strip():
                        item = TextBoxItem(
                            x=min(0.85, nx),
                            y=min(0.90, ny),
                            w=min(0.45, max(0.18, 0.96 - nx)),
                            h=0.14,
                            text=text.strip(),
                            color=self.draw_color,
                            bg_color="#FFFFFF" if self.draw_color != "#FFFFFF" else "#111317",
                            font_size=self.draw_font_size,
                        )
                        self.annotation_store.add_item(pg, item)
                        self.annotations_changed.emit()
                        self.update()
                    return
                if self.active_tool in ("pen", "highlighter"):
                    self._drawing_page = pg
                    self._draft_points = [(nx, ny)]
                    self._draft_rect = None
                    self.update()
                    return
                if self.active_tool in ("rect", "ellipse", "line", "arrow", "whiteout", "replace_text"):
                    self._drawing_page = pg
                    self._draft_points = []
                    self._draft_rect = (nx, ny, nx, ny)
                    self.update()
                    return

            hit = self._hit_test_word(self._press_pos)
            if hit:
                self._selecting = True
                self._sel_anchor = hit
                self._sel_end = hit
                self._sel_text = ""
                self._sel_text_by_page = {}
                self._sel_rects_by_page = {}
                self._last_drag_pos = pos
            else:
                self.clear_selection()
        super().mousePressEvent(event)

    def _on_drag_scroll_tick(self) -> None:
        if not self._selecting or not self._dragged or not self.is_scroll_mode or self._last_drag_pos is None:
            self._drag_scroll_timer.stop()
            return
        pos = self._last_drag_pos
        top_zone = 36
        bot_zone = self.height() - 42
        step = 0.0
        if pos.y() < top_zone:
            step = -max(8.0, min(28.0, (top_zone - pos.y()) * 0.6))
        elif pos.y() > bot_zone:
            step = max(8.0, min(28.0, (pos.y() - bot_zone) * 0.6))
        else:
            self._drag_scroll_timer.stop()
            return

        self.scroll_by(step)
        self._page_slots = self._compute_page_slots()
        hit = self._hit_test_word_for_drag(pos)
        if hit is not None:
            self._sel_end = hit
            self._update_selection_from_anchors()
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event_pos(event)
        if self.edit_mode and self.active_tool != "select" and self._drawing_page >= 0:
            slot = next((s for s in self._page_slots if s.page_idx == self._drawing_page), None)
            if slot is not None:
                nx = max(0.0, min(1.0, (pos.x() - slot.rect.left()) / max(1.0, float(slot.rect.width()))))
                ny = max(0.0, min(1.0, (pos.y() - slot.rect.top()) / max(1.0, float(slot.rect.height()))))
                if self.active_tool in ("pen", "highlighter"):
                    if not self._draft_points or math.hypot(nx - self._draft_points[-1][0], ny - self._draft_points[-1][1]) >= 0.003:
                        self._draft_points.append((nx, ny))
                elif self._draft_rect is not None:
                    self._draft_rect = (self._draft_rect[0], self._draft_rect[1], nx, ny)
                self.update()
            return

        if self._selecting and self._press_pos is not None:
            self._last_drag_pos = pos
            if (pos - self._press_pos).manhattanLength() > 8:
                self._dragged = True
            if self._dragged:
                if self.is_scroll_mode and (pos.y() < 36 or pos.y() > self.height() - 42):
                    if not self._drag_scroll_timer.isActive():
                        self._drag_scroll_timer.start()
                else:
                    self._drag_scroll_timer.stop()

                hit = self._hit_test_word_for_drag(pos)
                if hit is not None:
                    self._sel_end = hit
                    self._update_selection_from_anchors()
                    self.update()
        else:
            if self.edit_mode and self.active_tool != "select":
                self.setCursor(QCursor(Qt.CursorShape.CrossCursor))
            elif self._scroll_active_timer.isActive():
                self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
            else:
                hit = self._hit_test_word(pos)
                if hit:
                    self.setCursor(QCursor(Qt.CursorShape.IBeamCursor))
                elif self.settings.click_turn_pages and not self.is_scroll_mode and self._click_turn_direction(pos) != 0:
                    self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
                else:
                    self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
        super().mouseMoveEvent(event)

    def _parse_quote_rects(self, quote: Quote) -> list[list[float]]:
        try:
            raw = json.loads(quote.rects_json or "[]")
            return [r for r in raw if isinstance(r, list) and len(r) == 4]
        except Exception:
            return []

    def _hit_test_quote(self, pos: QPoint) -> Quote | None:
        """Return an existing Quote if the user clicked directly on its colored highlight."""
        for slot in self._page_slots:
            if not slot.rect.contains(pos):
                continue
            quotes = self._quotes_by_page.get(slot.page_idx, [])
            if not quotes:
                continue
            nx = (pos.x() - slot.rect.left()) / max(1.0, slot.rect.width())
            ny = (pos.y() - slot.rect.top()) / max(1.0, slot.rect.height())
            for q in reversed(quotes):
                for x0, y0, x1, y1 in self._parse_quote_rects(q):
                    if (x0 - 0.004) <= nx <= (x1 + 0.004) and (y0 - 0.004) <= ny <= (y1 + 0.004):
                        return q
        return None

    def _find_overlapping_quotes(
        self,
        page_idx: int,
        norm_rects: list[list[float]],
        sel_text: str,
    ) -> list[Quote]:
        """Find existing quotes on page_idx that overlap the given selection rects or text."""
        candidates = self._quotes_by_page.get(page_idx, [])
        if not candidates:
            return []

        def area(rects: list[list[float]]) -> float:
            return sum(max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1]) for r in rects)

        s_area = area(norm_rects)
        sel_norm = sel_text.strip().lower()
        overlaps: list[Quote] = []

        for q in candidates:
            q_rects = self._parse_quote_rects(q)
            matched = False
            if s_area > 0 and q_rects:
                q_area = area(q_rects)
                inter = 0.0
                for a in norm_rects:
                    for b in q_rects:
                        ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
                        iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
                        inter += ix * iy
                denom = max(1e-6, min(s_area, q_area))
                if (inter / denom) >= 0.25:
                    matched = True
            if not matched and sel_norm and q.text.strip().lower() == sel_norm:
                matched = True
            if matched:
                overlaps.append(q)
        return overlaps

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self.edit_mode and self.active_tool != "select" and self._drawing_page >= 0:
                pg = self._drawing_page
                if self.active_tool in ("pen", "highlighter") and self._draft_points:
                    is_hl = self.active_tool == "highlighter"
                    self.annotation_store.add_item(
                        pg,
                        StrokeItem(
                            kind="highlighter" if is_hl else "pen",
                            points=list(self._draft_points),
                            color=self.draw_color,
                            width=self.draw_width * (4.0 if is_hl else 1.0),
                            opacity=0.38 if is_hl else 1.0,
                        ),
                    )
                    self.annotations_changed.emit()
                elif self._draft_rect is not None:
                    x0, y0, x1, y1 = self._draft_rect
                    if math.hypot(x1 - x0, y1 - y0) > 0.008:
                        if self.active_tool == "replace_text":
                            existing = self._gather_words_in_rect(pg, x0, y0, x1, y1)
                            self._drawing_page = -1
                            self._draft_points = []
                            self._draft_rect = None
                            self.update()
                            self.text_replace_requested.emit(
                                pg, (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)), existing
                            )
                            return
                        self.annotation_store.add_item(
                            pg,
                            ShapeItem(
                                kind=self.active_tool,
                                x0=x0, y0=y0, x1=x1, y1=y1,
                                color=self.draw_color,
                                fill_color="#FFFFFF" if self.active_tool == "whiteout" else None,
                                width=self.draw_width,
                            ),
                        )
                        self.annotations_changed.emit()
                self._drawing_page = -1
                self._draft_points = []
                self._draft_rect = None
                self.update()
                return

            pos = event_pos(event)
            was_drag = self._dragged
            self._selecting = False
            self._drag_scroll_timer.stop()

            if was_drag and self._sel_text:
                self._active_quote = None
                if len(self._sel_rects_by_page) == 1:
                    pg = next(iter(self._sel_rects_by_page))
                    self._overlapping_quotes = self._find_overlapping_quotes(
                        pg, self._sel_rects_by_page[pg], self._sel_text_by_page.get(pg, "")
                    )
                    active_color = self._overlapping_quotes[0].color if self._overlapping_quotes else None
                else:
                    self._overlapping_quotes = []
                    active_color = None
                self._popup.set_active_color(active_color)
                self._position_selection_popup(pos)
            else:
                # Check if user clicked directly on an existing colored highlight
                hit_q = self._hit_test_quote(pos)
                if hit_q is not None:
                    self.clear_selection()
                    self._active_quote = hit_q
                    self._overlapping_quotes = [hit_q]
                    self._popup.set_active_color(hit_q.color)
                    self._position_selection_popup(pos)
                else:
                    self.clear_selection()
                    # Click zones for effortless page turning on PC (disabled in scroll mode)
                    if self.settings.click_turn_pages and not self.is_scroll_mode and not self._popup_was_open_on_press:
                        direction = self._click_turn_direction(pos)
                        if direction < 0:
                            self.prev_page()
                        elif direction > 0:
                            self.next_page()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        """Double-clicking a word selects it; rapid clicks on empty page edges keep turning pages."""
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event_pos(event)
            hit = self._hit_test_word(pos)
            if hit:
                self._sel_anchor = hit
                self._sel_end = hit
                self._update_selection_from_anchors()
                self.update()
                if self._sel_text:
                    self._active_quote = None
                    pg = hit[0]
                    self._overlapping_quotes = self._find_overlapping_quotes(
                        pg, self._sel_rects_by_page.get(pg, []), self._sel_text_by_page.get(pg, "")
                    )
                    active_color = self._overlapping_quotes[0].color if self._overlapping_quotes else None
                    self._popup.set_active_color(active_color)
                    self._position_selection_popup(pos)
            elif self.settings.click_turn_pages and not self.is_scroll_mode and self._click_turn_direction(pos) != 0:
                direction = self._click_turn_direction(pos)
                if direction < 0:
                    self.prev_page()
                elif direction > 0:
                    self.next_page()
            else:
                norm_hit = self._pos_to_page_norm(pos)
                if norm_hit is not None and self.doc.format in ("PDF", "DJVU"):
                    crop = self.settings.crop_margins and self.doc.is_fixed_layout
                    if not self.doc.get_page_words(norm_hit[0], crop_margins=crop):
                        self._show_toast(tr("На странице нет текстового слоя — нажмите «Оцифровать (OCR)»"), 2500)
        super().mouseDoubleClickEvent(event)

    def copy_selection(self) -> bool:
        """Copy currently selected text (or clicked quote) to clipboard with toast feedback."""
        text = self._active_quote.text if self._active_quote is not None else self._sel_text
        if not text:
            return False
        QGuiApplication.clipboard().setText(text)
        self._show_toast(tr("Скопировано ({count} симв.)", count=len(text)))
        return True

    def select_current_page_text(self, page_idx: int | None = None) -> bool:
        """Select all recognized/embedded words on page_idx (or current_page)."""
        pg = self.current_page if page_idx is None else page_idx
        if pg < 0 or pg >= self.doc.page_count:
            return False
        crop = self.settings.crop_margins and self.doc.is_fixed_layout
        words = self.doc.get_page_words(pg, crop_margins=crop)
        if not words:
            if self.doc.format in ("PDF", "DJVU"):
                self._show_toast(tr("На странице нет текстового слоя — запустите Оцифровку (OCR)"), 2500)
            return False

        self.clear_selection()
        self._sel_anchor = (pg, 0)
        self._sel_end = (pg, len(words) - 1)
        self._update_selection_from_anchors()
        self.update()

        slot = next((s for s in self._page_slots if s.page_idx == pg), None)
        if slot is not None:
            anchor = QPoint(slot.rect.center().x(), max(60, min(self.height() - 80, slot.rect.top() + 80)))
            self._popup.set_active_color(None)
            self._position_selection_popup(anchor)
        return True

    def copy_page_text(self, page_idx: int) -> bool:
        """Copy full text of page_idx cleanly to clipboard."""
        if page_idx < 0 or page_idx >= self.doc.page_count:
            return False
        crop = self.settings.crop_margins and self.doc.is_fixed_layout
        words = self.doc.get_page_words(page_idx, crop_margins=crop)
        text = self._words_to_clean_text(words)
        if not text:
            if self.doc.format in ("PDF", "DJVU"):
                self._show_toast(tr("На странице нет текстового слоя — запустите Оцифровку (OCR)"), 2500)
            return False
        QGuiApplication.clipboard().setText(text)
        self._show_toast(tr("Текст стр. {page} скопирован ({count} симв.)", page=page_idx + 1, count=len(text)))
        return True

    def keyPressEvent(self, event) -> None:
        if event.matches(QKeySequence.StandardKey.Copy):
            if self.copy_selection():
                event.accept()
                return
        elif event.matches(QKeySequence.StandardKey.SelectAll) and not (self.edit_mode and self.active_tool != "select"):
            if self.select_current_page_text():
                event.accept()
                return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event) -> None:
        if self.edit_mode and self.active_tool != "select":
            return
        pos = event.pos()
        norm_hit = self._pos_to_page_norm(pos)
        pg = norm_hit[0] if norm_hit is not None else self.current_page
        if pg < 0 or pg >= self.doc.page_count:
            return

        # If user right-clicked directly on a quote without active selection, target that quote
        if not self._sel_text and self._active_quote is None:
            hit_q = self._hit_test_quote(pos)
            if hit_q is not None:
                self._active_quote = hit_q
                self._overlapping_quotes = [hit_q]

        has_sel = bool(self._sel_text or self._active_quote is not None)
        crop = self.settings.crop_margins and self.doc.is_fixed_layout
        has_page_words = bool(self.doc.get_page_words(pg, crop_margins=crop))

        menu = QMenu(self)
        act_copy = None
        color_actions: dict = {}
        act_remove = None
        act_note = None

        if has_sel:
            act_copy = menu.addAction(tr("Копировать (Ctrl+C)"))
            hl_menu = menu.addMenu(tr("Выделить цветом"))
            for cid, cinfo in HIGHLIGHT_COLORS.items():
                color_actions[hl_menu.addAction(get_highlight_color_name(cid))] = cid
            if self._active_quote is not None or self._overlapping_quotes:
                act_remove = menu.addAction(tr("Снять цветное выделение"))
            act_note = menu.addAction(tr("Добавить заметку..."))
            menu.addSeparator()

        act_sel_all = None
        act_copy_page = None
        act_ocr = None
        if has_page_words:
            act_sel_all = menu.addAction(tr("Выделить весь текст стр. {page} (Ctrl+A)", page=pg + 1))
            act_copy_page = menu.addAction(tr("Копировать текст стр. {page}", page=pg + 1))
        elif self.doc.format in ("PDF", "DJVU"):
            act_info = menu.addAction(tr("На этой странице нет текстового слоя"))
            act_info.setEnabled(False)
            act_ocr = menu.addAction(tr("Оцифровать текст (OCR)..."))

        if not menu.actions():
            return

        chosen = menu.exec(event.globalPos())
        if chosen is None:
            return
        if chosen == act_copy:
            self.copy_selection()
        elif chosen in color_actions:
            self._on_popup_highlight(color_actions[chosen])
        elif chosen == act_remove:
            self._on_popup_remove()
        elif chosen == act_note:
            self._on_popup_note()
        elif chosen == act_sel_all:
            self.select_current_page_text(pg)
        elif chosen == act_copy_page:
            self.copy_page_text(pg)
        elif chosen == act_ocr:
            self.ocr_requested.emit()

    def _position_selection_popup(self, anchor_pos: QPoint) -> None:
        self._popup.adjustSize()
        pw = self._popup.width()
        ph = self._popup.height()
        x = max(12, min(self.width() - pw - 12, anchor_pos.x() - pw // 2))
        y = anchor_pos.y() - ph - 14
        if y < 12:
            y = min(self.height() - ph - 12, anchor_pos.y() + 18)
        self._popup.move(x, y)
        self._popup.show()
        self._popup.raise_()

    def _on_popup_highlight(self, color: str) -> None:
        # Case 1: Clicked directly on an existing highlight
        if self._active_quote is not None:
            q = self._active_quote
            if q.color == color:
                self.quote_delete_requested.emit([q.id])
            else:
                self.quote_update_requested.emit(q.id, color, False)
            self.clear_selection()
            return

        # Case 2: Drag-selected text (single page toggle/recolor or cross-page quote creation)
        if self._sel_text and self._sel_rects_by_page:
            pages = sorted(self._sel_rects_by_page)
            if len(pages) == 1:
                pg = pages[0]
                rects = self._sel_rects_by_page[pg]
                pg_txt = self._sel_text_by_page.get(pg, self._sel_text)
                overlaps = self._overlapping_quotes or self._find_overlapping_quotes(pg, rects, pg_txt)
                if overlaps:
                    same_color_ids = [q.id for q in overlaps if q.color == color]
                    if same_color_ids:
                        self.quote_delete_requested.emit(same_color_ids)
                    else:
                        primary = overlaps[0]
                        extra_ids = [q.id for q in overlaps[1:]]
                        if extra_ids:
                            self.quote_delete_requested.emit(extra_ids)
                        self.quote_update_requested.emit(primary.id, color, False)
                else:
                    self.quote_create_requested.emit(pg, pg_txt, list(rects), color, False)
            else:
                for pg in pages:
                    pg_txt = self._sel_text_by_page.get(pg, "")
                    rects = self._sel_rects_by_page.get(pg, [])
                    if pg_txt and rects:
                        self.quote_create_requested.emit(pg, pg_txt, list(rects), color, False)
            self.clear_selection()

    def _on_popup_remove(self) -> None:
        if self._active_quote is not None:
            self.quote_delete_requested.emit([self._active_quote.id])
        elif self._overlapping_quotes:
            self.quote_delete_requested.emit([q.id for q in self._overlapping_quotes])
        self.clear_selection()

    def _on_popup_note(self) -> None:
        if self._active_quote is not None:
            self.quote_update_requested.emit(self._active_quote.id, self._active_quote.color, True)
            self.clear_selection()
            return
        if self._sel_text and self._sel_rects_by_page:
            pages = sorted(self._sel_rects_by_page)
            if len(pages) == 1 and self._overlapping_quotes:
                q = self._overlapping_quotes[0]
                self.quote_update_requested.emit(q.id, q.color, True)
            else:
                for idx, pg in enumerate(pages):
                    pg_txt = self._sel_text_by_page.get(pg, "")
                    rects = self._sel_rects_by_page.get(pg, [])
                    if pg_txt and rects:
                        self.quote_create_requested.emit(pg, pg_txt, list(rects), "yellow", idx == 0)
            self.clear_selection()

    def _on_popup_copy(self) -> None:
        self.copy_selection()
        self.clear_selection()

    # ── Wheel & Resize ────────────────────────────────────────────────────────

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            delta = event.angleDelta().x()
        if delta == 0:
            return

        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom_delta_requested.emit(1 if delta > 0 else -1)
            event.accept()
            return

        if self.is_scroll_mode:
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self._pan_x += delta * 0.55
                self.update()
            else:
                self.scroll_by(-delta * 0.85)
            event.accept()
            return

        # If zoomed PDF overflows viewport vertically, scroll vertically first before turning page
        if self.doc.is_fixed_layout and self._page_slots:
            slot = self._page_slots[0].rect
            avail_h = self.height() - 56
            if slot.height() > avail_h + 10:
                max_pan = 0.0
                min_pan = avail_h - slot.height()
                new_pan = self._pan_y + (delta * 0.55)
                if new_pan > max_pan + 40:
                    self.prev_page()
                    event.accept()
                    return
                if new_pan < min_pan - 40:
                    self.next_page()
                    event.accept()
                    return
                self._pan_y = max(min_pan, min(max_pan, new_pan))
                self.update()
                event.accept()
                return

        # Standard smooth wheel page turn
        self._wheel_accum += delta
        if self._wheel_accum <= -100:
            self._wheel_accum = 0
            self.next_page()
        elif self._wheel_accum >= 100:
            self._wheel_accum = 0
            self.prev_page()
        event.accept()

    def _on_resize_settled(self) -> None:
        self._resizing_live = False
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._popup.hide()
        self._resizing_live = True
        self._resize_sharp_timer.start()
        if self.is_scroll_mode:
            self._invalidate_scroll_layout(clear_measured=False)
            self._sync_vscroll()
        if not self.doc.is_fixed_layout:
            self._resize_timer.start()
        self.update()
