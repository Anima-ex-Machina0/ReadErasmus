"""Visual Page Manager for PDF, DJVU, and CBZ with instant lazy background thumbnail loading."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import numpy as np
import pymupdf
from app.qt_compat.QtCore import QPoint, QSize, Qt, QThread, QTimer, Signal
from app.qt_compat.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap, QTransform
from app.qt_compat.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.editor.annotations import make_note_sheet_pil
from app.engine.djvu_engine import DjVuDocument
from app.engine.document_engine import BookDocument
from app.i18n import tr
from app.models import ReaderSettings
from app.ui.flow_layout import FlowLayout

THUMB_W = 136
THUMB_H = 188


def _pil_to_pixmap(pil_img, w: int, h: int) -> QPixmap:
    rgb = pil_img.convert("RGB")
    qimg = QImage(rgb.tobytes("raw", "RGB"), rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(qimg).scaled(
        w, h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
    )


def _make_placeholder_icon() -> QIcon:
    pm = QPixmap(THUMB_W, THUMB_H)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(QColor(128, 134, 148, 34))
    p.setPen(QPen(QColor(128, 134, 148, 85), 1))
    p.drawRoundedRect(6, 2, THUMB_W - 12, THUMB_H - 4, 6, 6)
    p.end()
    return QIcon(pm)


class _ThumbnailWorker(QThread):
    """Renders visible & lookahead page thumbnails on a background thread with an independent handle."""

    page_rendered = Signal(int, QImage)  # src_idx, thumbnail QImage

    def __init__(self, file_path: Path, fmt: str, parent=None) -> None:
        super().__init__(parent)
        self.file_path = Path(file_path)
        self.fmt = fmt.upper()
        self._cond = threading.Condition()
        self._stop = False
        self._pending: list[int] = []

    def set_priority_pages(self, page_indices: list[int]) -> None:
        seen: set[int] = set()
        deduped: list[int] = []
        for idx in page_indices:
            if idx not in seen:
                seen.add(idx)
                deduped.append(idx)
        with self._cond:
            self._pending = deduped
            self._cond.notify()

    def stop(self) -> None:
        with self._cond:
            self._stop = True
            self._pending.clear()
            self._cond.notify_all()
        if self.isRunning():
            self.wait(3000)

    def _render_one(self, handle: Any, idx: int) -> QImage | None:
        if self.fmt == "PDF":
            if idx < 0 or idx >= len(handle):
                return None
            page = handle[idx]
            rect = page.rect
            scale = min(THUMB_W / max(1.0, rect.width), THUMB_H / max(1.0, rect.height))
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            qimg = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888)
            return qimg.copy()

        if self.fmt == "DJVU":
            if idx < 0 or idx >= handle.page_count:
                return None
            pw, ph = handle.get_page_size_pt(idx, crop_margins=False)
            scale = min(THUMB_W / max(1.0, pw), THUMB_H / max(1.0, ph))
            tw = max(32, int(round(pw * scale)))
            th = max(32, int(round(ph * scale)))
            arr = np.ascontiguousarray(handle.render_page_rgb(idx, tw, th, crop_margins=False), dtype=np.uint8)
            qimg = QImage(arr.tobytes(), tw, th, tw * 3, QImage.Format.Format_RGB888)
            return qimg.copy()

        # CBZ / fallback via BookDocument
        if idx < 0 or idx >= handle.page_count:
            return None
        pw, ph = handle.get_page_size(idx)
        scale = min(THUMB_W / max(1.0, pw), THUMB_H / max(1.0, ph))
        tw = max(32, int(round(pw * scale)))
        th = max(32, int(round(ph * scale)))
        return handle.render_page(idx, tw, th).copy()

    def run(self) -> None:
        handle: Any = None
        try:
            if self.fmt == "PDF":
                handle = pymupdf.open(str(self.file_path))
            elif self.fmt == "DJVU":
                handle = DjVuDocument(self.file_path)
            else:
                handle = BookDocument(self.file_path, ReaderSettings(theme="day", tint_pdf_with_theme=False))

            while True:
                with self._cond:
                    while not self._stop and not self._pending:
                        self._cond.wait(timeout=0.5)
                    if self._stop:
                        break
                    idx = self._pending.pop(0)

                try:
                    qimg = self._render_one(handle, idx)
                    if qimg is not None and not self._stop:
                        self.page_rendered.emit(idx, qimg)
                except Exception:
                    continue
        except Exception:
            pass
        finally:
            if handle is not None:
                try:
                    handle.close()
                except Exception:
                    pass


class PageManagerWidget(QWidget):
    """Thumbnail-grid Page Organizer for PDF, DJVU, and CBZ documents."""

    save_plan_requested = Signal(list, object)          # page_ops: list[dict], dst_path: str | None
    extract_pages_requested = Signal(list)              # list[int] 0-based source indices
    export_images_requested = Signal(list)              # list[int] 0-based indices
    jump_to_page_requested = Signal(int)                # 0-based page_idx on double-click

    def __init__(self, doc: BookDocument, parent=None) -> None:
        super().__init__(parent)
        self.doc = doc
        self._ops: list[dict] = []
        self._base_thumbs: dict[tuple, QPixmap] = {}
        self._rotated_thumbs: dict[tuple[int, int], QPixmap] = {}
        self._src_to_rows: dict[int, list[int]] = {}
        self._worker: _ThumbnailWorker | None = None
        self._dirty: bool = False

        self._placeholder_icon = _make_placeholder_icon()
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setSingleShot(True)
        self._scroll_timer.setInterval(25)
        self._scroll_timer.timeout.connect(self._schedule_visible_thumbnails)

        self._build_ui()
        self.reload_from_doc(doc)

    def _build_ui(self) -> None:
        self.setMinimumWidth(0)
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        # Toolbar (FlowLayout wraps smoothly on narrow split-screen windows)
        tb = QFrame()
        tb.setObjectName("ReaderTopBar")
        tb.setMinimumWidth(0)
        hl = FlowLayout(tb, margin=6, h_spacing=6, v_spacing=4)

        btn_rot_l = QPushButton(tr("Повернуть -90°"))
        btn_rot_l.clicked.connect(lambda: self._rotate_selected(-90))
        btn_rot_r = QPushButton(tr("Повернуть +90°"))
        btn_rot_r.clicked.connect(lambda: self._rotate_selected(90))
        btn_left = QPushButton(tr("← Влево"))
        btn_left.clicked.connect(lambda: self._move_selected(-1))
        btn_right = QPushButton(tr("→ Вправо"))
        btn_right.clicked.connect(lambda: self._move_selected(1))

        btn_insert = QToolButton()
        btn_insert.setText(tr("+ Добавить лист"))
        btn_insert.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        ins_menu = QMenu(btn_insert)
        ins_menu.addAction(tr("Лист в клетку (конспект)"), lambda: self._insert_note_sheet("grid"))
        ins_menu.addAction(tr("Лист в линейку"), lambda: self._insert_note_sheet("lined"))
        ins_menu.addAction(tr("Чистый белый лист"), lambda: self._insert_note_sheet("blank"))
        ins_menu.addSeparator()
        ins_menu.addAction(tr("Вставить фото / скан..."), self._insert_images)
        if self.doc.format in ("PDF", "DJVU"):
            ins_menu.addAction(tr("Добавить страницы из {fmt}...", fmt=self.doc.format), self._insert_from_external_file)
        btn_insert.setMenu(ins_menu)

        btn_extract = QPushButton(tr("Извлечь..."))
        btn_extract.setToolTip(tr("Сохранить выбранные страницы в отдельный файл"))
        btn_extract.clicked.connect(self._extract_selected)

        btn_png = QPushButton(tr("В PNG..."))
        btn_png.clicked.connect(self._export_selected_png)

        btn_del = QPushButton(tr("Удалить"))
        btn_del.clicked.connect(self._delete_selected)

        self.lbl_info = QLabel("")
        self.lbl_info.setStyleSheet("font-size: 12px; opacity: 0.78; padding: 4px 6px;")

        self.btn_save = QPushButton(tr("Применить и сохранить"))
        self.btn_save.setObjectName("PrimaryBtn")
        self.btn_save.clicked.connect(lambda: self._emit_save(save_as=False))

        btn_save_as = QPushButton(tr("Сохранить как..."))
        btn_save_as.clicked.connect(lambda: self._emit_save(save_as=True))

        for w in (btn_rot_l, btn_rot_r, btn_left, btn_right, btn_insert, btn_extract, btn_png, btn_del, self.lbl_info, self.btn_save, btn_save_as):
            hl.addWidget(w)
        root.addWidget(tb)

        # Uniform-sized Thumbnail Grid with instant placeholder icons & lazy background rendering
        self.grid_list = QListWidget()
        self.grid_list.setViewMode(QListView.ViewMode.IconMode)
        self.grid_list.setResizeMode(QListView.ResizeMode.Adjust)
        self.grid_list.setMovement(QListView.Movement.Static)
        self.grid_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.grid_list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.grid_list.setUniformItemSizes(True)
        self.grid_list.setIconSize(QSize(THUMB_W, THUMB_H))
        self.grid_list.setGridSize(QSize(164, 230))
        self.grid_list.setSpacing(10)
        self.grid_list.verticalScrollBar().valueChanged.connect(lambda _v: self._scroll_timer.start())
        self.grid_list.itemDoubleClicked.connect(self._on_item_double_clicked)
        root.addWidget(self.grid_list, 1)

    @property
    def is_dirty(self) -> bool:
        return self._dirty

    def stop_worker(self) -> None:
        if self._worker is not None:
            self._worker.stop()
            self._worker.deleteLater()
            self._worker = None

    def _ensure_worker(self) -> None:
        if self._worker is None or not self._worker.isRunning():
            self._worker = _ThumbnailWorker(self.doc.file_path, self.doc.format, self)
            self._worker.page_rendered.connect(self._on_thumbnail_rendered)
            self._worker.start()

    def reload_from_doc(self, doc: BookDocument) -> None:
        self.stop_worker()
        self.doc = doc
        self._base_thumbs.clear()
        self._rotated_thumbs.clear()
        self._ops = [{"kind": "source", "src_idx": i, "rotation": 0} for i in range(doc.page_count)]
        self._dirty = False
        self._refresh_grid()

    def scroll_to_page(self, page_idx: int) -> None:
        if 0 <= page_idx < self.grid_list.count():
            item = self.grid_list.item(page_idx)
            if item is not None:
                self.grid_list.scrollToItem(item, QListWidget.ScrollHint.PositionAtCenter)
        self._schedule_visible_thumbnails(hint_row=page_idx)
        self._scroll_timer.start()

    def _get_cached_icon(self, op: dict) -> QIcon:
        kind = op["kind"]
        if kind == "source":
            idx = int(op["src_idx"])
            rot = int(op.get("rotation", 0)) % 360
            base_pm = self._base_thumbs.get(("src", idx))
            if base_pm is None:
                return self._placeholder_icon
            if rot == 0:
                return QIcon(base_pm)
            rkey = (idx, rot)
            rpm = self._rotated_thumbs.get(rkey)
            if rpm is None:
                rpm = base_pm.transformed(QTransform().rotate(rot), Qt.TransformationMode.SmoothTransformation)
                rpm = rpm.scaled(THUMB_W, THUMB_H, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                self._rotated_thumbs[rkey] = rpm
            return QIcon(rpm)

        if kind == "note":
            style = str(op.get("style", "lined"))
            key = ("note", style)
            if key not in self._base_thumbs:
                sheet = make_note_sheet_pil(style, width=320, height=452)
                self._base_thumbs[key] = _pil_to_pixmap(sheet, THUMB_W, THUMB_H)
            return QIcon(self._base_thumbs[key])

        if kind == "image":
            p = str(op["image_path"])
            key = ("img", p)
            if key not in self._base_thumbs:
                pm = QPixmap(p).scaled(THUMB_W, THUMB_H, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                self._base_thumbs[key] = pm
            return QIcon(self._base_thumbs[key])

        key = ("ext", str(op.get("file_path", "")))
        if key not in self._base_thumbs:
            sheet = make_note_sheet_pil("blank", width=320, height=452)
            self._base_thumbs[key] = _pil_to_pixmap(sheet, THUMB_W, THUMB_H)
        return QIcon(self._base_thumbs[key])

    def _refresh_grid(self, select_rows: list[int] | None = None) -> None:
        scroll_val = self.grid_list.verticalScrollBar().value()
        self.grid_list.setUpdatesEnabled(False)
        try:
            self.grid_list.clear()
            self._src_to_rows.clear()
            for idx, op in enumerate(self._ops):
                kind = op["kind"]
                if kind == "source":
                    s_idx = int(op["src_idx"])
                    self._src_to_rows.setdefault(s_idx, []).append(idx)
                    rot = int(op.get("rotation", 0)) % 360
                    lbl = tr("Стр. {page}", page=idx + 1) + (f" ({rot}°)" if rot else "")
                elif kind == "note":
                    lbl = tr("Стр. {page} (Лист)", page=idx + 1)
                elif kind == "image":
                    lbl = tr("Стр. {page} (Фото)", page=idx + 1)
                else:
                    lbl = tr("Стр. {page} (+Файл)", page=idx + 1)

                it = QListWidgetItem(self._get_cached_icon(op), lbl)
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.grid_list.addItem(it)

            if select_rows:
                for r in select_rows:
                    if 0 <= r < self.grid_list.count():
                        self.grid_list.item(r).setSelected(True)
        finally:
            self.grid_list.setUpdatesEnabled(True)

        self.grid_list.verticalScrollBar().setValue(scroll_val)
        dirty_mark = f" · {tr('не сохранено*')}" if self._dirty else ""
        self.lbl_info.setText(f"{tr('Страниц: {count}', count=len(self._ops))}{dirty_mark}")
        self._scroll_timer.start()

    def _schedule_visible_thumbnails(self, hint_row: int = -1) -> None:
        if not self.isVisible() or not self._ops:
            return
        vp = self.grid_list.viewport()
        vw = max(60, vp.width())
        vh = max(60, vp.height())
        total = len(self._ops)

        # Probe multiple points near top-left & bottom-right to avoid missing due to item spacing
        first_idx = -1
        for py in (28, 64, 108):
            for px in (28, 96, 180):
                if px < vw and py < vh:
                    r = self.grid_list.indexAt(QPoint(px, py)).row()
                    if r >= 0:
                        first_idx = r
                        break
            if first_idx >= 0:
                break

        last_idx = -1
        for py in (vh - 28, vh - 64, vh - 110):
            for px in (vw - 28, vw - 110, vw // 2, 96):
                if 0 <= px < vw and 0 <= py < vh:
                    r = self.grid_list.indexAt(QPoint(px, py)).row()
                    if r >= 0:
                        last_idx = max(last_idx, r)
            if last_idx >= 0:
                break

        if first_idx < 0:
            if hint_row >= 0:
                first_idx = max(0, hint_row - 12)
            else:
                sb = self.grid_list.verticalScrollBar()
                frac = (sb.value() / float(sb.maximum())) if sb.maximum() > 0 else 0.0
                first_idx = max(0, min(total - 1, int(round(frac * max(0, total - 24)))))

        if last_idx < first_idx:
            cols = max(1, vw // 164)
            vis_rows = max(2, vh // 230 + 1)
            last_idx = min(total - 1, first_idx + cols * vis_rows)

        start = max(0, first_idx - 16)
        end = min(total - 1, last_idx + 24)

        needed: list[int] = []
        order = list(range(first_idx, min(total, last_idx + 1)))
        order.extend(range(min(total, last_idx + 1), end + 1))
        order.extend(range(first_idx - 1, start - 1, -1))

        for row in order:
            op = self._ops[row]
            if op["kind"] == "source":
                s_idx = int(op["src_idx"])
                if ("src", s_idx) not in self._base_thumbs:
                    needed.append(s_idx)

        if needed:
            self._ensure_worker()
            self._worker.set_priority_pages(needed)

    def _on_thumbnail_rendered(self, src_idx: int, qimg: QImage) -> None:
        pm = QPixmap.fromImage(qimg).scaled(
            THUMB_W, THUMB_H, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        self._base_thumbs[("src", src_idx)] = pm
        for row in self._src_to_rows.get(src_idx, []):
            if 0 <= row < self.grid_list.count():
                op = self._ops[row]
                if op["kind"] == "source" and int(op["src_idx"]) == src_idx:
                    self.grid_list.item(row).setIcon(self._get_cached_icon(op))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._scroll_timer.start()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._scroll_timer.start()

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        row = self.grid_list.row(item)
        if 0 <= row < len(self._ops) and self._ops[row]["kind"] == "source":
            self.jump_to_page_requested.emit(int(self._ops[row]["src_idx"]))

    def _selected_rows(self) -> list[int]:
        return sorted({self.grid_list.row(it) for it in self.grid_list.selectedItems()})

    def _rotate_selected(self, delta_deg: int) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        for r in rows:
            if self._ops[r]["kind"] == "source":
                self._ops[r]["rotation"] = (int(self._ops[r].get("rotation", 0)) + delta_deg) % 360
                self._dirty = True
                it = self.grid_list.item(r)
                if it is not None:
                    rot = int(self._ops[r]["rotation"]) % 360
                    it.setText(tr("Стр. {page}", page=r + 1) + (f" ({rot}°)" if rot else ""))
                    it.setIcon(self._get_cached_icon(self._ops[r]))
        self.lbl_info.setText(f"{tr('Страниц: {count}', count=len(self._ops))} · {tr('не сохранено*')}")

    def _move_selected(self, direction: int) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        new_rows: list[int] = []
        if direction < 0:
            for r in rows:
                if r > 0 and (r - 1) not in new_rows:
                    self._ops[r - 1], self._ops[r] = self._ops[r], self._ops[r - 1]
                    new_rows.append(r - 1)
                    self._dirty = True
                else:
                    new_rows.append(r)
        else:
            for r in reversed(rows):
                if r < len(self._ops) - 1 and (r + 1) not in new_rows:
                    self._ops[r + 1], self._ops[r] = self._ops[r], self._ops[r + 1]
                    new_rows.append(r + 1)
                    self._dirty = True
                else:
                    new_rows.append(r)
        self._refresh_grid(sorted(new_rows))

    def _delete_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        if len(rows) >= len(self._ops):
            QMessageBox.warning(self, tr("Нельзя удалить все"), tr("В документе должна остаться хотя бы одна страница."))
            return
        for r in reversed(rows):
            self._ops.pop(r)
        self._dirty = True
        self._refresh_grid()

    def _insert_pos(self) -> int:
        rows = self._selected_rows()
        return (rows[-1] + 1) if rows else len(self._ops)

    def _insert_note_sheet(self, style: str) -> None:
        pos = self._insert_pos()
        w, h = self.doc.get_page_size(0) if self.doc.page_count > 0 else (595.0, 842.0)
        self._ops.insert(pos, {"kind": "note", "style": style, "w": w, "h": h})
        self._dirty = True
        self._refresh_grid([pos])

    def _insert_images(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, tr("Выберите изображения / сканы"), "", tr("Изображения (*.png *.jpg *.jpeg *.webp *.bmp)")
        )
        if not files:
            return
        pos = self._insert_pos()
        inserted = []
        for idx, f in enumerate(files):
            self._ops.insert(pos + idx, {"kind": "image", "image_path": f})
            inserted.append(pos + idx)
        self._dirty = True
        self._refresh_grid(inserted)

    def _insert_from_external_file(self) -> None:
        fmt = self.doc.format
        flt = tr("PDF файлы (*.pdf)") if fmt == "PDF" else tr("DJVU файлы (*.djvu *.djv)")
        path, _ = QFileDialog.getOpenFileName(self, tr("Добавить страницы из {fmt}", fmt=fmt), "", flt)
        if not path:
            return
        ext_doc = BookDocument(path, ReaderSettings())
        count = ext_doc.page_count
        ext_doc.close()
        if count <= 0:
            return
        pos = self._insert_pos()
        kind = "external_pdf" if fmt == "PDF" else "external_djvu"
        inserted = []
        for i in range(count):
            self._ops.insert(pos + i, {"kind": kind, "file_path": path, "src_idx": i})
            inserted.append(pos + i)
        self._dirty = True
        self._refresh_grid(inserted)

    def _extract_selected(self) -> None:
        rows = self._selected_rows()
        src_indices = [int(self._ops[r]["src_idx"]) for r in rows if self._ops[r]["kind"] == "source"]
        if not src_indices:
            QMessageBox.information(self, tr("Выберите страницы"), tr("Выделите одну или несколько исходных страниц для извлечения."))
            return
        self.extract_pages_requested.emit(src_indices)

    def _export_selected_png(self) -> None:
        rows = self._selected_rows()
        src_indices = [int(self._ops[r]["src_idx"]) for r in rows if self._ops[r]["kind"] == "source"]
        if not src_indices:
            src_indices = list(range(self.doc.page_count))
        self.export_images_requested.emit(src_indices)

    def _emit_save(self, save_as: bool) -> None:
        dst: str | None = None
        if save_as:
            ext = self.doc.file_path.suffix
            dst, _ = QFileDialog.getSaveFileName(
                self, tr("Сохранить документ как"), str(self.doc.file_path.with_stem(self.doc.file_path.stem + "_edited")), f"*{ext}"
            )
            if not dst:
                return
        self.save_plan_requested.emit(list(self._ops), dst)
