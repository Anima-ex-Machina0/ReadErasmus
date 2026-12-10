"""Built-in Rich/Plain Text Editor for DOCX, TXT, RTF, FB2/FB2.ZIP, and EPUB."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.qt_compat.QtCore import Qt, Signal
from app.qt_compat.QtGui import QFont, QTextCharFormat, QTextCursor, QTextDocument
from app.qt_compat.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.editor.format_editors import load_editable_content, save_editable_content
from app.i18n import tr
from app.ui.flow_layout import FlowLayout


class DocumentTextEditorWidget(QWidget):
    """Unified editor for DOCX, TXT, RTF, FB2, and EPUB chapters."""

    saved_to_disk = Signal(str)       # target_path
    export_pdf_requested = Signal()

    def __init__(self, file_path: Path, fmt: str, parent=None) -> None:
        super().__init__(parent)
        self.file_path = Path(file_path)
        self.fmt = fmt.upper()
        self._payload: dict[str, Any] = {}
        self._current_chapter_idx: int = 0
        self._dirty: bool = False
        self._loading: bool = False

        self._build_ui()
        self.load_file()

    def _build_ui(self) -> None:
        self.setMinimumWidth(0)
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 10)
        root.setSpacing(8)

        # Formatting Toolbar (FlowLayout wraps smoothly on narrow windows)
        tb = QFrame()
        tb.setObjectName("ReaderTopBar")
        tb.setMinimumWidth(0)
        hl = FlowLayout(tb, margin=6, h_spacing=6, v_spacing=4)

        self.chapter_combo = QComboBox()
        self.chapter_combo.setMinimumWidth(140)
        self.chapter_combo.currentIndexChanged.connect(self._on_chapter_switched)
        self.chapter_combo.hide()
        hl.addWidget(self.chapter_combo)

        self.heading_combo = QComboBox()
        self.heading_combo.addItem(tr("Обычный текст"), 0)
        self.heading_combo.addItem(tr("Заголовок 1"), 1)
        self.heading_combo.addItem(tr("Заголовок 2"), 2)
        self.heading_combo.addItem(tr("Заголовок 3"), 3)
        self.heading_combo.currentIndexChanged.connect(self._apply_heading)
        hl.addWidget(self.heading_combo)

        self.btn_bold = QToolButton()
        self.btn_bold.setText(tr("Ж"))
        self.btn_bold.setCheckable(True)
        self.btn_bold.setToolTip(tr("Жирный (Ctrl+B)"))
        self.btn_bold.setStyleSheet("font-weight: 700; min-width: 26px;")
        self.btn_bold.clicked.connect(self._toggle_bold)

        self.btn_italic = QToolButton()
        self.btn_italic.setText(tr("К"))
        self.btn_italic.setCheckable(True)
        self.btn_italic.setToolTip(tr("Курсив (Ctrl+I)"))
        self.btn_italic.setStyleSheet("font-style: italic; min-width: 26px;")
        self.btn_italic.clicked.connect(self._toggle_italic)

        self.btn_underline = QToolButton()
        self.btn_underline.setText(tr("Ч"))
        self.btn_underline.setCheckable(True)
        self.btn_underline.setToolTip(tr("Подчёркнутый (Ctrl+U)"))
        self.btn_underline.setStyleSheet("text-decoration: underline; min-width: 26px;")
        self.btn_underline.clicked.connect(self._toggle_underline)

        hl.addWidget(self.btn_bold)
        hl.addWidget(self.btn_italic)
        hl.addWidget(self.btn_underline)

        if self.fmt == "TXT":
            for w in (self.heading_combo, self.btn_bold, self.btn_italic, self.btn_underline):
                w.hide()

        self.find_input = QLineEdit()
        self.find_input.setPlaceholderText(tr("Найти..."))
        self.find_input.setFixedWidth(120)
        self.find_input.returnPressed.connect(self._find_next)
        self.replace_input = QLineEdit()
        self.replace_input.setPlaceholderText(tr("Заменить на..."))
        self.replace_input.setFixedWidth(120)

        btn_find = QPushButton(tr("Найти"))
        btn_find.clicked.connect(self._find_next)
        btn_rep = QPushButton(tr("Заменить"))
        btn_rep.clicked.connect(self._replace_one)
        btn_rep_all = QPushButton(tr("Все"))
        btn_rep_all.clicked.connect(self._replace_all)

        for w in (self.find_input, self.replace_input, btn_find, btn_rep, btn_rep_all):
            hl.addWidget(w)

        self.lbl_status = QLabel(tr("Сохранено"))
        self.lbl_status.setStyleSheet("font-size: 11.5px; opacity: 0.75; padding: 4px 6px;")
        hl.addWidget(self.lbl_status)

        btn_pdf = QPushButton(tr("В PDF..."))
        btn_pdf.clicked.connect(self.export_pdf_requested.emit)
        hl.addWidget(btn_pdf)

        self.btn_save = QPushButton(tr("Сохранить"))
        self.btn_save.setObjectName("PrimaryBtn")
        self.btn_save.clicked.connect(self.save)
        hl.addWidget(self.btn_save)

        btn_save_as = QPushButton(tr("Сохранить как..."))
        btn_save_as.clicked.connect(self.save_as)
        hl.addWidget(btn_save_as)

        root.addWidget(tb)

        # Document Text Area
        self.editor = QTextEdit()
        self.editor.setAcceptRichText(self.fmt != "TXT")
        self.editor.setFont(QFont("Georgia", 12))
        self.editor.setStyleSheet(
            "QTextEdit { padding: 24px 48px; border-radius: 10px; line-height: 1.5; }"
        )
        self.editor.textChanged.connect(self._on_text_changed)
        self.editor.cursorPositionChanged.connect(self._sync_toolbar_to_cursor)
        root.addWidget(self.editor, 1)

    @property
    def is_dirty(self) -> bool:
        return self._dirty

    def load_file(self) -> None:
        self._loading = True
        try:
            self._payload = load_editable_content(self.file_path, self.fmt)
            mode = self._payload["mode"]
            if mode == "plain":
                self.chapter_combo.hide()
                self.editor.setPlainText(self._payload["text"])
            elif mode == "rich":
                self.chapter_combo.hide()
                self.editor.setHtml(self._payload["html"])
            elif mode == "epub_chapters":
                chapters = self._payload.get("chapters", [])
                self.chapter_combo.blockSignals(True)
                self.chapter_combo.clear()
                for ch in chapters:
                    self.chapter_combo.addItem(ch["title"])
                self.chapter_combo.blockSignals(False)
                self.chapter_combo.setVisible(bool(chapters))
                self._current_chapter_idx = 0
                if chapters:
                    self.editor.setHtml(chapters[0]["html"])
                else:
                    self.editor.setPlainText("")
            self._dirty = False
            self.lbl_status.setText(tr("Сохранено"))
        finally:
            self._loading = False

    def _on_text_changed(self) -> None:
        if self._loading:
            return
        self._dirty = True
        self.lbl_status.setText(tr("Изменено*"))

    def _on_chapter_switched(self, new_idx: int) -> None:
        chapters = self._payload.get("chapters", [])
        if not chapters or new_idx < 0 or new_idx >= len(chapters):
            return
        if 0 <= self._current_chapter_idx < len(chapters):
            chapters[self._current_chapter_idx]["html"] = self.editor.toHtml()
        self._loading = True
        self._current_chapter_idx = new_idx
        self.editor.setHtml(chapters[new_idx]["html"])
        self._loading = False

    def _sync_toolbar_to_cursor(self) -> None:
        if self.fmt == "TXT":
            return
        cf = self.editor.currentCharFormat()
        self.btn_bold.setChecked(cf.fontWeight() >= QFont.Weight.Bold)
        self.btn_italic.setChecked(cf.fontItalic())
        self.btn_underline.setChecked(cf.fontUnderline())
        lvl = self.editor.textCursor().blockFormat().headingLevel()
        idx = self.heading_combo.findData(lvl if lvl in (1, 2, 3) else 0)
        if idx >= 0:
            self.heading_combo.blockSignals(True)
            self.heading_combo.setCurrentIndex(idx)
            self.heading_combo.blockSignals(False)

    def _toggle_bold(self) -> None:
        fmt = QTextCharFormat()
        fmt.setFontWeight(QFont.Weight.Bold if self.btn_bold.isChecked() else QFont.Weight.Normal)
        self.editor.mergeCurrentCharFormat(fmt)
        self.editor.setFocus()

    def _toggle_italic(self) -> None:
        fmt = QTextCharFormat()
        fmt.setFontItalic(self.btn_italic.isChecked())
        self.editor.mergeCurrentCharFormat(fmt)
        self.editor.setFocus()

    def _toggle_underline(self) -> None:
        fmt = QTextCharFormat()
        fmt.setFontUnderline(self.btn_underline.isChecked())
        self.editor.mergeCurrentCharFormat(fmt)
        self.editor.setFocus()

    def _apply_heading(self) -> None:
        lvl = int(self.heading_combo.currentData() or 0)
        cur = self.editor.textCursor()
        bf = cur.blockFormat()
        bf.setHeadingLevel(lvl)
        cur.setBlockFormat(bf)

        cf = QTextCharFormat()
        sizes = {0: 12.0, 1: 22.0, 2: 17.0, 3: 14.0}
        cf.setFontPointSize(sizes.get(lvl, 12.0))
        cf.setFontWeight(QFont.Weight.Bold if lvl > 0 else QFont.Weight.Normal)
        cur.select(QTextCursor.SelectionType.BlockUnderCursor)
        cur.mergeCharFormat(cf)
        self.editor.setFocus()

    def _find_next(self) -> None:
        needle = self.find_input.text()
        if not needle:
            return
        if not self.editor.find(needle):
            # Wrap from start
            cur = self.editor.textCursor()
            cur.movePosition(QTextCursor.MoveOperation.Start)
            self.editor.setTextCursor(cur)
            self.editor.find(needle)

    def _replace_one(self) -> None:
        needle = self.find_input.text()
        rep = self.replace_input.text()
        if not needle:
            return
        cur = self.editor.textCursor()
        if cur.hasSelection() and cur.selectedText() == needle:
            cur.insertText(rep)
        self._find_next()

    def _replace_all(self) -> None:
        needle = self.find_input.text()
        rep = self.replace_input.text()
        if not needle:
            return
        cur = self.editor.textCursor()
        cur.beginEditBlock()
        cur.movePosition(QTextCursor.MoveOperation.Start)
        self.editor.setTextCursor(cur)
        count = 0
        while self.editor.find(needle):
            self.editor.textCursor().insertText(rep)
            count += 1
        cur.endEditBlock()
        self.lbl_status.setText(tr("Заменено: {count}", count=count))

    def _collect_payload(self) -> dict[str, Any]:
        mode = self._payload.get("mode", "plain")
        if mode == "plain":
            return {"mode": "plain", "text": self.editor.toPlainText()}
        if mode == "rich":
            return {"mode": "rich", "html": self.editor.toHtml()}
        chapters = self._payload.get("chapters", [])
        if 0 <= self._current_chapter_idx < len(chapters):
            chapters[self._current_chapter_idx]["html"] = self.editor.toHtml()
        return {"mode": "epub_chapters", "chapters": chapters}

    def save(self) -> None:
        self._save_to(self.file_path)

    def save_as(self) -> None:
        ext = ".fb2.zip" if self.file_path.name.lower().endswith(".fb2.zip") else self.file_path.suffix
        target, _ = QFileDialog.getSaveFileName(
            self, tr("Сохранить документ как"), str(self.file_path.with_stem(self.file_path.stem + "_edited")), f"*{ext}"
        )
        if target:
            self._save_to(Path(target))

    def _save_to(self, target: Path) -> None:
        try:
            save_editable_content(self.file_path, target, self.fmt, self._collect_payload())
            self._dirty = False
            self.lbl_status.setText(tr("Сохранено"))
            self.saved_to_disk.emit(str(target))
        except Exception as exc:
            QMessageBox.critical(self, tr("Ошибка сохранения"), tr("Не удалось сохранить документ:\n{err}", err=exc))
