"""Complete Book Reader Tab: toolbar, TOC/Quotes/Search drawer, typography popover & scrubber."""

from __future__ import annotations

import os
from pathlib import Path

from app.qt_compat.QtCore import Qt, QTimer, Signal
from app.qt_compat.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config import get_available_fonts
from app.database import LibraryDB
from app.i18n import tr
from app.editor.annotations import TextReplaceItem
from app.editor.converter import convert_document_to_pdf, export_pages_to_images
from app.editor.djvu_editor import (
    apply_djvu_page_plan,
    extract_djvu_pages,
    get_djvu_page_plain_text,
    save_djvu_page_ocr_text,
    save_djvu_toc,
    save_djvu_with_annotations,
)
from app.editor.format_editors import apply_cbz_page_plan
from app.editor.pdf_editor import (
    apply_pdf_page_plan,
    extract_pdf_pages,
    save_pdf_toc,
    save_pdf_with_annotations,
)
from app.engine.document_engine import BookDocument
from app.metadata_extractor import extract_book_metadata
from app.models import Book, HIGHLIGHT_COLORS, Quote, ReaderSettings, SearchMatch, get_highlight_color_name
from app.themes import READING_THEMES, get_theme_name
from app.ui.dialogs import QuoteEditDialog
from app.ui.editor_dialogs import ConvertDocumentDialog, DjvuOcrEditorDialog, OcrDigitizeDialog, TocEditorDialog
from app.ui.flow_layout import FlowLayout
from app.ui.icons import make_icon
from app.ui.page_manager import PageManagerWidget
from app.ui.reader_canvas import ReaderCanvas
from app.ui.text_editor import DocumentTextEditorWidget


class ReaderSettingsPopover(QFrame):
    """Floating typography, theme, and PDF display settings panel for ReadErasmus."""

    settings_changed = Signal()

    def __init__(self, settings: ReaderSettings, is_fixed_layout: bool, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.is_fixed_layout = is_fixed_layout
        self.setObjectName("SettingsPopover")
        self.setFixedWidth(376)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # 1. Color Theme Swatches (Day, Sepia, Twilight, Night, Console)
        root.addWidget(QLabel(f"<b>{tr('Цветовая тема')}</b>"))
        swatch_row = QHBoxLayout()
        swatch_row.setSpacing(6)
        self._theme_btns: dict[str, QPushButton] = {}
        for tid in ("day", "sepia", "twilight", "night", "console"):
            btn = QPushButton(get_theme_name(tid))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setMinimumHeight(34)
            btn.clicked.connect(lambda checked=False, k=tid: self._set_theme(k))
            self._theme_btns[tid] = btn
            swatch_row.addWidget(btn)
        root.addLayout(swatch_row)

        # 2. View Mode (Single vs Spread vs Scroll)
        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel(tr("Режим страниц:")))
        self.btn_single = QPushButton(tr("1 стр."))
        self.btn_single.setToolTip(tr("Одна страница"))
        self.btn_spread = QPushButton(tr("Разворот"))
        self.btn_spread.setToolTip(tr("Двухстраничный разворот"))
        self.btn_scroll = QPushButton(tr("Лента"))
        self.btn_scroll.setToolTip(tr("Многостраничный режим (непрерывная прокрутка)"))
        self.btn_single.setCheckable(True)
        self.btn_spread.setCheckable(True)
        self.btn_scroll.setCheckable(True)
        self.btn_single.clicked.connect(lambda: self._set_view_mode("single"))
        self.btn_spread.clicked.connect(lambda: self._set_view_mode("spread"))
        self.btn_scroll.clicked.connect(lambda: self._set_view_mode("scroll"))
        mode_row.addWidget(self.btn_single)
        mode_row.addWidget(self.btn_spread)
        mode_row.addWidget(self.btn_scroll)
        root.addLayout(mode_row)

        # 2b. Multi-column scroll layout options (shown when view_mode == "scroll")
        self.scroll_cols_row_widget = QWidget()
        sc_row = QHBoxLayout(self.scroll_cols_row_widget)
        sc_row.setContentsMargins(0, 0, 0, 0)
        sc_row.setSpacing(6)
        sc_row.addWidget(QLabel(tr("Вид ленты:")))
        self._scroll_col_btns: dict[int, QPushButton] = {}
        for cols_val, label, tip in (
            (1, tr("1 стр."), tr("По одной странице вниз")),
            (2, tr("2 в ряд"), tr("Многостраничная лента: 2 страницы в ряд")),
            (3, tr("3 в ряд"), tr("Многостраничная лента: 3 страницы в ряд")),
            (0, tr("Авто"), tr("Автоматическое число колонок по ширине окна")),
        ):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.setCheckable(True)
            b.clicked.connect(lambda checked=False, c=cols_val: self._set_scroll_columns(c))
            self._scroll_col_btns[cols_val] = b
            sc_row.addWidget(b)
        root.addWidget(self.scroll_cols_row_widget)

        if not is_fixed_layout:
            # 3. Reflowable Typography Controls
            font_row = QHBoxLayout()
            font_row.addWidget(QLabel(tr("Шрифт:")))
            self.font_combo = QComboBox()
            for f in get_available_fonts():
                self.font_combo.addItem(f["label"], f["name"])
            f_idx = self.font_combo.findData(settings.font_family)
            if f_idx >= 0:
                self.font_combo.setCurrentIndex(f_idx)
            self.font_combo.currentIndexChanged.connect(self._on_font_changed)
            font_row.addWidget(self.font_combo, 1)
            root.addLayout(font_row)

            # Font Size slider
            fs_row = QHBoxLayout()
            self.lbl_font_size = QLabel(tr("Размер: {val} pt", val=settings.font_size))
            self.sl_font_size = QSlider(Qt.Orientation.Horizontal)
            self.sl_font_size.setRange(10, 34)
            self.sl_font_size.setValue(settings.font_size)
            self.sl_font_size.valueChanged.connect(self._on_font_size_changed)
            fs_row.addWidget(self.lbl_font_size)
            fs_row.addWidget(self.sl_font_size, 1)
            root.addLayout(fs_row)

            # Line Height slider
            lh_row = QHBoxLayout()
            self.lbl_line_height = QLabel(tr("Интервал: {val:.2f}", val=settings.line_height))
            self.sl_line_height = QSlider(Qt.Orientation.Horizontal)
            self.sl_line_height.setRange(115, 220)
            self.sl_line_height.setValue(int(round(settings.line_height * 100)))
            self.sl_line_height.valueChanged.connect(self._on_line_height_changed)
            lh_row.addWidget(self.lbl_line_height)
            lh_row.addWidget(self.sl_line_height, 1)
            root.addLayout(lh_row)

            # Horizontal Margins slider
            mg_row = QHBoxLayout()
            self.lbl_margins = QLabel(tr("Поля: {val} px", val=settings.margin_horizontal))
            self.sl_margins = QSlider(Qt.Orientation.Horizontal)
            self.sl_margins.setRange(16, 130)
            self.sl_margins.setValue(settings.margin_horizontal)
            self.sl_margins.valueChanged.connect(self._on_margins_changed)
            mg_row.addWidget(self.lbl_margins)
            mg_row.addWidget(self.sl_margins, 1)
            root.addLayout(mg_row)

            # Alignment toggle
            align_row = QHBoxLayout()
            align_row.addWidget(QLabel(tr("Выравнивание:")))
            self.btn_justify = QPushButton(tr("По ширине"))
            self.btn_left = QPushButton(tr("По левому краю"))
            self.btn_justify.setCheckable(True)
            self.btn_left.setCheckable(True)
            self.btn_justify.clicked.connect(lambda: self._set_align("justify"))
            self.btn_left.clicked.connect(lambda: self._set_align("left"))
            align_row.addWidget(self.btn_justify)
            align_row.addWidget(self.btn_left)
            root.addLayout(align_row)
        else:
            # Fixed-layout PDF/Comic Controls
            fit_row = QHBoxLayout()
            fit_row.addWidget(QLabel(tr("Масштаб:")))
            self.fit_combo = QComboBox()
            self.fit_combo.addItem(tr("По странице целиком"), "fit_page")
            self.fit_combo.addItem(tr("По ширине окна"), "fit_width")
            self.fit_combo.addItem(tr("Свой масштаб (100%)"), "custom")
            fi = self.fit_combo.findData(settings.pdf_fit_mode)
            if fi >= 0:
                self.fit_combo.setCurrentIndex(fi)
            self.fit_combo.currentIndexChanged.connect(self._on_fit_changed)
            fit_row.addWidget(self.fit_combo, 1)
            root.addLayout(fit_row)

            self.chk_crop = QCheckBox(tr("Обрезать белые поля страниц"))
            self.chk_crop.setChecked(settings.crop_margins)
            self.chk_crop.toggled.connect(self._on_crop_toggled)
            root.addWidget(self.chk_crop)

            self.chk_tint = QCheckBox(tr("Тонировать страницы под цветовую тему"))
            self.chk_tint.setChecked(settings.tint_pdf_with_theme)
            self.chk_tint.toggled.connect(self._on_tint_toggled)
            root.addWidget(self.chk_tint)

        self.chk_click_turn = QCheckBox(tr("Листать кликом по краям страницы"))
        self.chk_click_turn.setChecked(settings.click_turn_pages)
        self.chk_click_turn.toggled.connect(self._on_click_turn_toggled)
        root.addWidget(self.chk_click_turn)

        self.sync_from_settings()
        self.hide()

    def sync_from_settings(self) -> None:
        for tid, btn in self._theme_btns.items():
            t = READING_THEMES[tid]
            active = self.settings.theme == tid
            border = f"2px solid {t.accent}" if active else f"1px solid {t.divider}"
            btn.setStyleSheet(
                f"background: {t.page_bg}; color: {t.text_color}; border: {border}; "
                f"border-radius: 7px; font-size: 11px; font-weight: {'700' if active else '500'}; padding: 4px;"
            )
        self.btn_single.setChecked(self.settings.view_mode not in ("spread", "scroll"))
        self.btn_spread.setChecked(self.settings.view_mode == "spread")
        self.btn_scroll.setChecked(self.settings.view_mode == "scroll")

        cur_cols = int(getattr(self.settings, "scroll_columns", 1))
        for cols_val, b in self._scroll_col_btns.items():
            b.setChecked(cols_val == cur_cols)
        self.scroll_cols_row_widget.setVisible(self.settings.view_mode == "scroll")
        if self.isVisible():
            self.adjustSize()

        if not self.is_fixed_layout:
            self.lbl_font_size.setText(tr("Размер: {val} pt", val=self.settings.font_size))
            self.sl_font_size.blockSignals(True)
            self.sl_font_size.setValue(self.settings.font_size)
            self.sl_font_size.blockSignals(False)
            self.btn_justify.setChecked(self.settings.text_align == "justify")
            self.btn_left.setChecked(self.settings.text_align != "justify")
        else:
            self.chk_crop.blockSignals(True)
            self.chk_crop.setChecked(self.settings.crop_margins)
            self.chk_crop.blockSignals(False)

    def _set_theme(self, tid: str) -> None:
        self.settings.theme = tid
        self.sync_from_settings()
        self.settings_changed.emit()

    def _set_view_mode(self, mode: str) -> None:
        self.settings.view_mode = mode
        self.sync_from_settings()
        self.settings_changed.emit()

    def _set_scroll_columns(self, cols: int) -> None:
        self.settings.scroll_columns = cols
        self.settings.view_mode = "scroll"
        self.sync_from_settings()
        self.settings_changed.emit()

    def _on_font_changed(self) -> None:
        self.settings.font_family = str(self.font_combo.currentData())
        self.settings_changed.emit()

    def _on_font_size_changed(self, val: int) -> None:
        self.settings.font_size = val
        self.lbl_font_size.setText(tr("Размер: {val} pt", val=val))
        self.settings_changed.emit()

    def _on_line_height_changed(self, val: int) -> None:
        self.settings.line_height = val / 100.0
        self.lbl_line_height.setText(tr("Интервал: {val:.2f}", val=self.settings.line_height))
        self.settings_changed.emit()

    def _on_margins_changed(self, val: int) -> None:
        self.settings.margin_horizontal = val
        self.lbl_margins.setText(tr("Поля: {val} px", val=val))
        self.settings_changed.emit()

    def _set_align(self, align: str) -> None:
        self.settings.text_align = align
        self.sync_from_settings()
        self.settings_changed.emit()

    def _on_fit_changed(self) -> None:
        self.settings.pdf_fit_mode = str(self.fit_combo.currentData())
        self.settings.pdf_zoom = 1.0
        self.settings_changed.emit()

    def _on_crop_toggled(self, checked: bool) -> None:
        self.settings.crop_margins = checked
        self.settings_changed.emit()

    def _on_tint_toggled(self, checked: bool) -> None:
        self.settings.tint_pdf_with_theme = checked
        self.settings_changed.emit()

    def _on_click_turn_toggled(self, checked: bool) -> None:
        self.settings.click_turn_pages = checked
        self.settings_changed.emit()


class ReaderTab(QWidget):
    """Self-contained Document Workbench tab: Viewer, Visual Markup / Text Editor, Page Manager."""

    progress_updated = Signal(int)         # book_id
    settings_updated = Signal()
    fullscreen_requested = Signal()
    open_new_file_requested = Signal(str)  # path (e.g. converted/saved-as file)

    def __init__(
        self,
        db: LibraryDB,
        book: Book,
        settings: ReaderSettings,
        initial_page: int = -1,
        initial_mode: str = "view",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.book = book
        self.settings = settings
        self._search_matches: list[SearchMatch] = []
        self._search_index: int = -1
        self._bookmark_pages: set[int] = set()
        self._mode: str = "view"
        self._markup_tool_btns: dict[str, QToolButton] = {}
        self._markup_color_btns: dict[str, QPushButton] = {}
        self.page_manager: PageManagerWidget | None = None
        self.text_editor: DocumentTextEditorWidget | None = None
        self._pending_progress: tuple[int, int] | None = None
        self._progress_save_timer = QTimer(self)
        self._progress_save_timer.setSingleShot(True)
        self._progress_save_timer.setInterval(450)
        self._progress_save_timer.timeout.connect(self._flush_reading_progress)
        self._pending_slider_page: int = -1
        self._slider_scrub_timer = QTimer(self)
        self._slider_scrub_timer.setSingleShot(True)
        self._slider_scrub_timer.setInterval(25)
        self._slider_scrub_timer.timeout.connect(self._on_slider_scrub_tick)

        self.doc = BookDocument(book.file_path, settings)
        self._build_ui()

        # Load bookmarks, quotes, and TOC
        self._reload_annotations()
        self._populate_toc()

        # Jump to requested page or resume saved page/progress
        target_page = initial_page
        if target_page < 0:
            if book.total_pages > 0 and book.total_pages == self.doc.page_count:
                target_page = book.current_page
            elif book.progress > 0 and self.doc.page_count > 1:
                target_page = int(round(book.progress * (self.doc.page_count - 1)))
            else:
                target_page = 0

        self.canvas.go_to_page(target_page)
        if initial_mode in ("edit", "pages"):
            self.set_mode(initial_mode)

    def _build_ui(self) -> None:
        self.setMinimumWidth(0)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ── Top Reader Toolbar ────────────────────────────────────────────────
        self.top_bar = QFrame()
        self.top_bar.setObjectName("ReaderTopBar")
        self.top_bar.setFixedHeight(46)
        self.top_bar.setMinimumWidth(0)
        self.top_bar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        tb = QHBoxLayout(self.top_bar)
        tb.setContentsMargins(8, 4, 8, 4)
        tb.setSpacing(4)

        self.btn_panel = QToolButton()
        self.btn_panel.setCheckable(True)
        self.btn_panel.setIcon(make_icon("toc", "#D1D5DB", 17))
        self.btn_panel.setToolTip(tr("Оглавление, Цитаты и Поиск (Ctrl+T)"))
        self.btn_panel.clicked.connect(self.toggle_side_panel)
        tb.addWidget(self.btn_panel)

        self.btn_search_open = QToolButton()
        self.btn_search_open.setIcon(make_icon("search", "#D1D5DB", 16))
        self.btn_search_open.setToolTip(tr("Поиск по тексту (Ctrl+F)"))
        self.btn_search_open.clicked.connect(self.open_search_panel)
        tb.addWidget(self.btn_search_open)

        self.title_lbl = QLabel(
            f"<b>{self.book.title}</b>" + (f"  <span style='opacity:0.65;'>— {self.book.author}</span>" if self.book.author else "")
        )
        self.title_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.title_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.title_lbl.setMinimumWidth(0)
        tb.addWidget(self.title_lbl, 1)

        # Mode Switcher: Просмотр / Редактор / Страницы
        self.btn_mode_view = QToolButton()
        self.btn_mode_view.setText(tr("Просмотр"))
        self.btn_mode_view.setCheckable(True)
        self.btn_mode_view.setChecked(True)
        self.btn_mode_view.clicked.connect(lambda: self.set_mode("view"))
        tb.addWidget(self.btn_mode_view)

        can_edit_doc = self.doc.format in ("PDF", "DJVU", "CBZ", "DOCX", "TXT", "RTF", "FB2", "EPUB")
        self.btn_mode_edit = QToolButton()
        self.btn_mode_edit.setText(tr("Редактор"))
        self.btn_mode_edit.setCheckable(True)
        self.btn_mode_edit.setVisible(can_edit_doc)
        self.btn_mode_edit.clicked.connect(lambda: self.set_mode("edit"))
        tb.addWidget(self.btn_mode_edit)

        can_pages = self.doc.format in ("PDF", "DJVU", "CBZ")
        self.btn_mode_pages = QToolButton()
        self.btn_mode_pages.setText(tr("Страницы"))
        self.btn_mode_pages.setCheckable(True)
        self.btn_mode_pages.setVisible(can_pages)
        self.btn_mode_pages.clicked.connect(lambda: self.set_mode("pages"))
        tb.addWidget(self.btn_mode_pages)

        # Quick Zoom / Font size buttons
        self.btn_dec = QToolButton()
        self.btn_dec.setText("A−" if not self.doc.is_fixed_layout else "−")
        self.btn_dec.setToolTip(tr("Уменьшить шрифт / масштаб (Ctrl+-)"))
        self.btn_dec.clicked.connect(lambda: self.adjust_scale(-1))
        tb.addWidget(self.btn_dec)

        self.btn_inc = QToolButton()
        self.btn_inc.setText("A+" if not self.doc.is_fixed_layout else "+")
        self.btn_inc.setToolTip(tr("Увеличить шрифт / масштаб (Ctrl++)"))
        self.btn_inc.clicked.connect(lambda: self.adjust_scale(1))
        tb.addWidget(self.btn_inc)

        if self.doc.is_fixed_layout:
            self.btn_crop = QToolButton()
            self.btn_crop.setCheckable(True)
            self.btn_crop.setChecked(self.settings.crop_margins)
            self.btn_crop.setIcon(make_icon("crop", "#D1D5DB", 16))
            self.btn_crop.setToolTip(tr("Обрезать белые поля страниц (PDF / DJVU)"))
            self.btn_crop.clicked.connect(self._toggle_crop_margins)
            tb.addWidget(self.btn_crop)

        self.btn_spread = QToolButton()
        self.btn_spread.setCheckable(True)
        self.btn_spread.setChecked(self.settings.view_mode == "spread")
        self.btn_spread.setIcon(make_icon("spread", "#D1D5DB", 16))
        self.btn_spread.setToolTip(tr("Двухстраничный разворот (Ctrl+D)"))
        self.btn_spread.clicked.connect(self.toggle_spread)
        tb.addWidget(self.btn_spread)

        self.btn_scroll_mode = QToolButton()
        self.btn_scroll_mode.setCheckable(True)
        self.btn_scroll_mode.setChecked(self.settings.view_mode == "scroll")
        self.btn_scroll_mode.setIcon(make_icon("scroll_pages", "#D1D5DB", 16))
        self.btn_scroll_mode.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.btn_scroll_mode.customContextMenuRequested.connect(self._show_scroll_mode_menu)
        self.btn_scroll_mode.clicked.connect(self.toggle_scroll_mode)
        self._update_scroll_button_tooltip()
        tb.addWidget(self.btn_scroll_mode)

        self.btn_bookmark = QToolButton()
        self.btn_bookmark.setIcon(make_icon("bookmark", "#D1D5DB", 16))
        self.btn_bookmark.setToolTip(tr("Закладка на текущей странице (Ctrl+B)"))
        self.btn_bookmark.clicked.connect(self.toggle_bookmark)
        tb.addWidget(self.btn_bookmark)

        if self.doc.format in ("PDF", "DJVU"):
            self.btn_ocr_quick = QToolButton()
            self.btn_ocr_quick.setIcon(make_icon("ocr", "#E59A2B", 16))
            self.btn_ocr_quick.setToolTip(tr("Оцифровать текст с изображения (OCR)"))
            self.btn_ocr_quick.clicked.connect(self._open_ocr_dialog)
            tb.addWidget(self.btn_ocr_quick)

        self.btn_settings = QToolButton()
        self.btn_settings.setCheckable(True)
        self.btn_settings.setIcon(make_icon("font", "#E59A2B", 16))
        self.btn_settings.setText(f" {tr('Тема и шрифт')}")
        self.btn_settings.setToolTip(tr("Тема и шрифт"))
        self.btn_settings.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_settings.clicked.connect(self._toggle_settings_popover)
        tb.addWidget(self.btn_settings)

        self.btn_fullscreen = QToolButton()
        self.btn_fullscreen.setIcon(make_icon("fullscreen", "#D1D5DB", 16))
        self.btn_fullscreen.setToolTip(tr("Полноэкранный режим (F11)"))
        self.btn_fullscreen.clicked.connect(self.fullscreen_requested.emit)
        tb.addWidget(self.btn_fullscreen)

        # Overflow menu button ("...") shown on narrow split-screen windows
        self.btn_more = QToolButton()
        self.btn_more.setText("...")
        self.btn_more.setToolTip(tr("Дополнительные действия"))
        self.btn_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more_menu = QMenu(self.btn_more)
        more_menu.addAction(tr("Увеличить (Ctrl++)"), lambda: self.adjust_scale(1))
        more_menu.addAction(tr("Уменьшить (Ctrl+-)"), lambda: self.adjust_scale(-1))
        more_menu.addSeparator()
        act_spread = more_menu.addAction(tr("Двухстраничный разворот (Ctrl+D)"), self.toggle_spread)
        act_spread.setCheckable(True)
        self._more_act_spread = act_spread

        scroll_menu = more_menu.addMenu(tr("Прокрутка (лента)"))
        self._more_scroll_col_actions: dict[int, object] = {}
        for cols_val, label in (
            (1, tr("По одной странице вниз (1 колонка)")),
            (2, tr("Многостраничная лента — 2 страницы в ряд")),
            (3, tr("Многостраничная лента — 3 страницы в ряд")),
            (0, tr("Многостраничная лента — авто по ширине")),
        ):
            act_sc = scroll_menu.addAction(label, lambda checked=False, c=cols_val: self._set_scroll_columns(c))
            act_sc.setCheckable(True)
            self._more_scroll_col_actions[cols_val] = act_sc
        scroll_menu.addSeparator()
        self._more_act_scroll_off = scroll_menu.addAction(tr("Выключить ленту (1 страница)"), self._disable_scroll_mode)
        if self.doc.is_fixed_layout:
            act_crop = more_menu.addAction(tr("Обрезать белые поля"), self._toggle_crop_margins)
            act_crop.setCheckable(True)
            self._more_act_crop = act_crop
        if self.doc.format in ("PDF", "DJVU"):
            more_menu.addAction(tr("Оцифровать текст (OCR)..."), self._open_ocr_dialog)
            more_menu.addAction(tr("Умное оглавление / Редактор..."), self._open_toc_editor)
        more_menu.addAction(tr("Полноэкранный режим (F11)"), self.fullscreen_requested.emit)
        more_menu.aboutToShow.connect(self._sync_more_menu)
        self.btn_more.setMenu(more_menu)
        self.btn_more.hide()
        tb.addWidget(self.btn_more)

        outer.addWidget(self.top_bar)

        # ── Visual Markup Toolbar (visible in Редактор mode for PDF / DJVU / CBZ) ─
        self.markup_bar = self._build_markup_toolbar()
        self.markup_bar.hide()
        outer.addWidget(self.markup_bar)

        # ── Main Stacked Workspace: Viewer/Markup | PageManager | TextEditor ──
        self.workspace_stack = QStackedWidget()

        viewer_page = QWidget()
        body = QHBoxLayout(viewer_page)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self.side_panel = QFrame()
        self.side_panel.setObjectName("ReaderSidePanel")
        self.side_panel.setFixedWidth(300)
        sp_layout = QVBoxLayout(self.side_panel)
        sp_layout.setContentsMargins(8, 8, 8, 8)
        sp_layout.setSpacing(6)

        self.side_tabs = QTabWidget()
        self.side_tabs.setObjectName("SideTabs")

        # Tab 1: Table of Contents
        toc_widget = QWidget()
        toc_vl = QVBoxLayout(toc_widget)
        toc_vl.setContentsMargins(2, 4, 2, 2)
        toc_vl.setSpacing(6)
        self.toc_tree = QTreeWidget()
        self.toc_tree.setHeaderHidden(True)
        self.toc_tree.itemClicked.connect(self._on_toc_clicked)
        toc_vl.addWidget(self.toc_tree, 1)
        if self.doc.format in ("PDF", "DJVU"):
            self.btn_smart_toc = QPushButton(tr("Умное оглавление / Редактор..."))
            self.btn_smart_toc.clicked.connect(self._open_toc_editor)
            toc_vl.addWidget(self.btn_smart_toc)
        self.side_tabs.addTab(toc_widget, tr("Оглавление"))

        # Tab 2: Quotes & Bookmarks
        ann_widget = QWidget()
        ann_vl = QVBoxLayout(ann_widget)
        ann_vl.setContentsMargins(2, 6, 2, 2)
        ann_vl.setSpacing(6)
        ann_vl.addWidget(QLabel(f"<b>{tr('Закладки')}</b>"))
        self.bookmarks_list = QListWidget()
        self.bookmarks_list.setMaximumHeight(140)
        self.bookmarks_list.itemClicked.connect(self._on_bookmark_clicked)
        ann_vl.addWidget(self.bookmarks_list)

        ann_vl.addWidget(QLabel(f"<b>{tr('Цитаты и заметки')}</b>"))
        self.quotes_list = QListWidget()
        self.quotes_list.itemClicked.connect(self._on_quote_clicked)
        self.quotes_list.itemDoubleClicked.connect(self._on_quote_edit)
        ann_vl.addWidget(self.quotes_list, 1)

        q_btns = QHBoxLayout()
        btn_edit_q = QPushButton(tr("Изменить"))
        btn_edit_q.clicked.connect(self._edit_selected_quote)
        btn_del_q = QPushButton(tr("Удалить"))
        btn_del_q.clicked.connect(self._delete_selected_quote)
        q_btns.addWidget(btn_edit_q)
        q_btns.addWidget(btn_del_q)
        ann_vl.addLayout(q_btns)
        self.side_tabs.addTab(ann_widget, tr("Цитаты"))

        # Tab 3: Full-Text Search
        search_widget = QWidget()
        sv = QVBoxLayout(search_widget)
        sv.setContentsMargins(2, 6, 2, 2)
        sv.setSpacing(6)

        s_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(tr("Найти в книге..."))
        self.search_input.returnPressed.connect(self._run_search)
        btn_go = QPushButton(tr("Найти"))
        btn_go.clicked.connect(self._run_search)
        s_row.addWidget(self.search_input, 1)
        s_row.addWidget(btn_go)
        sv.addLayout(s_row)

        nav_row = QHBoxLayout()
        self.search_status = QLabel(tr("Введите слово или фразу"))
        self.search_status.setStyleSheet("font-size: 11.5px; opacity: 0.78;")
        btn_prev_m = QToolButton()
        btn_prev_m.setIcon(make_icon("chevron_left", "#D1D5DB", 15))
        btn_prev_m.clicked.connect(lambda: self._step_search(-1))
        btn_next_m = QToolButton()
        btn_next_m.setIcon(make_icon("chevron_right", "#D1D5DB", 15))
        btn_next_m.clicked.connect(lambda: self._step_search(1))
        nav_row.addWidget(self.search_status, 1)
        nav_row.addWidget(btn_prev_m)
        nav_row.addWidget(btn_next_m)
        sv.addLayout(nav_row)

        self.search_results_list = QListWidget()
        self.search_results_list.itemClicked.connect(self._on_search_result_clicked)
        sv.addWidget(self.search_results_list, 1)
        self.side_tabs.addTab(search_widget, tr("Поиск"))

        sp_layout.addWidget(self.side_tabs, 1)
        self.side_panel.hide()
        body.addWidget(self.side_panel)

        # Interactive Book Canvas
        self.canvas = ReaderCanvas(self.doc, self.settings)
        self.canvas.page_changed.connect(self._on_page_changed)
        self.canvas.quote_create_requested.connect(self._on_create_quote)
        self.canvas.quote_update_requested.connect(self._on_update_quote)
        self.canvas.quote_delete_requested.connect(self._on_delete_quotes)
        self.canvas.zoom_delta_requested.connect(self.adjust_scale)
        self.canvas.canvas_clicked.connect(self._hide_settings_popover)
        self.canvas.annotations_changed.connect(self._update_markup_undo_state)
        self.canvas.text_replace_requested.connect(self._on_text_replace_requested)
        self.canvas.ocr_requested.connect(self._open_ocr_dialog)
        self._update_markup_undo_state()
        body.addWidget(self.canvas, 1)

        self.workspace_stack.addWidget(viewer_page)
        outer.addWidget(self.workspace_stack, 1)

        # ── Bottom Interactive Page Scrubber ──────────────────────────────────
        self.bottom_bar = QFrame()
        self.bottom_bar.setObjectName("ReaderBottomBar")
        self.bottom_bar.setFixedHeight(42)
        self.bottom_bar.setMinimumWidth(0)
        bb = QHBoxLayout(self.bottom_bar)
        bb.setContentsMargins(10, 4, 10, 4)
        bb.setSpacing(8)

        btn_prev = QToolButton()
        btn_prev.setIcon(make_icon("chevron_left", "#D1D5DB", 17))
        btn_prev.setToolTip(tr("Предыдущая страница (←)"))
        btn_prev.clicked.connect(self.canvas.prev_page)
        bb.addWidget(btn_prev)

        self.page_slider = QSlider(Qt.Orientation.Horizontal)
        self.page_slider.setRange(0, max(0, self.doc.page_count - 1))
        self.page_slider.sliderReleased.connect(self._on_slider_released)
        self.page_slider.valueChanged.connect(self._on_slider_moved)
        bb.addWidget(self.page_slider, 1)

        btn_next = QToolButton()
        btn_next.setIcon(make_icon("chevron_right", "#D1D5DB", 17))
        btn_next.setToolTip(tr("Следующая страница (→ / Пробел)"))
        btn_next.clicked.connect(self.canvas.next_page)
        bb.addWidget(btn_next)

        self.page_spin = QSpinBox()
        self.page_spin.setRange(1, max(1, self.doc.page_count))
        self.page_spin.setFixedWidth(74)
        self.page_spin.editingFinished.connect(self._on_spin_jump)
        bb.addWidget(self.page_spin)

        self.lbl_total_pages = QLabel(f"/ {self.doc.page_count}  (0%)")
        self.lbl_total_pages.setStyleSheet("font-size: 12px; opacity: 0.8;")
        bb.addWidget(self.lbl_total_pages)

        outer.addWidget(self.bottom_bar)

        # Floating Settings Popover (child of ReaderTab)
        self.settings_popover = ReaderSettingsPopover(self.settings, self.doc.is_fixed_layout, self)
        self.settings_popover.settings_changed.connect(self._on_settings_changed)
        self._update_responsive_toolbar()

    # ── Chrome / Panel Toggles ────────────────────────────────────────────────

    def set_fullscreen_chrome(self, is_fullscreen: bool) -> None:
        self.top_bar.setVisible(not is_fullscreen)
        self.bottom_bar.setVisible(not is_fullscreen)
        if is_fullscreen:
            self.settings_popover.hide()

    def toggle_side_panel(self) -> None:
        visible = not self.side_panel.isVisible()
        self.side_panel.setVisible(visible)
        self.btn_panel.setChecked(visible)

    def open_search_panel(self) -> None:
        self.side_panel.show()
        self.btn_panel.setChecked(True)
        self.side_tabs.setCurrentIndex(2)
        self.search_input.setFocus()
        self.search_input.selectAll()

    def _hide_settings_popover(self) -> None:
        if self.settings_popover.isVisible():
            self.settings_popover.hide()
            self.btn_settings.setChecked(False)

    def _toggle_settings_popover(self) -> None:
        if self.settings_popover.isVisible():
            self.settings_popover.hide()
            self.btn_settings.setChecked(False)
        else:
            self.settings_popover.sync_from_settings()
            self.settings_popover.adjustSize()
            x = max(12, self.width() - self.settings_popover.width() - 16)
            self.settings_popover.move(x, self.top_bar.height() + 6)
            self.settings_popover.show()
            self.settings_popover.raise_()
            self.btn_settings.setChecked(True)

    # ── Settings & Scale Controls ─────────────────────────────────────────────

    def apply_external_settings(self, settings: ReaderSettings) -> None:
        self.settings = settings
        self.settings_popover.settings = settings
        self.settings_popover.sync_from_settings()
        self.btn_spread.setChecked(settings.view_mode == "spread")
        self.btn_scroll_mode.setChecked(settings.view_mode == "scroll")
        self._update_scroll_button_tooltip()
        if hasattr(self, "btn_crop"):
            self.btn_crop.setChecked(settings.crop_margins)
        self.canvas.apply_settings(settings, preserve_progress=True)
        self._populate_toc()

    def _on_settings_changed(self) -> None:
        self.db.save_settings(self.settings)
        self.btn_spread.setChecked(self.settings.view_mode == "spread")
        self.btn_scroll_mode.setChecked(self.settings.view_mode == "scroll")
        self._update_scroll_button_tooltip()
        if hasattr(self, "btn_crop"):
            self.btn_crop.setChecked(self.settings.crop_margins)
        self.canvas.apply_settings(self.settings, preserve_progress=True)
        self._populate_toc()
        self.settings_updated.emit()

    def toggle_spread(self) -> None:
        self.settings.view_mode = "single" if self.settings.view_mode == "spread" else "spread"
        self.settings_popover.sync_from_settings()
        self._on_settings_changed()

    def toggle_scroll_mode(self) -> None:
        self.settings.view_mode = "single" if self.settings.view_mode == "scroll" else "scroll"
        self.settings_popover.sync_from_settings()
        self._on_settings_changed()

    def _set_scroll_columns(self, cols: int) -> None:
        self.settings.scroll_columns = cols
        self.settings.view_mode = "scroll"
        self.settings_popover.sync_from_settings()
        self._on_settings_changed()

    def _disable_scroll_mode(self) -> None:
        if self.settings.view_mode == "scroll":
            self.settings.view_mode = "single"
            self.settings_popover.sync_from_settings()
            self._on_settings_changed()

    def _update_scroll_button_tooltip(self) -> None:
        col_names = {
            1: tr("по 1 странице вниз"),
            2: tr("многостраничная лента (2 в ряд)"),
            3: tr("многостраничная лента (3 в ряд)"),
            0: tr("многостраничная лента (авто)"),
        }
        mode_desc = col_names.get(int(getattr(self.settings, "scroll_columns", 1)), tr("лента"))
        self.btn_scroll_mode.setToolTip(
            tr("Режим прокрутки: {mode} (Ctrl+Shift+S)\nПКМ — выбрать тип прокрутки", mode=mode_desc)
        )

    def _show_scroll_mode_menu(self, pos) -> None:
        menu = QMenu(self.btn_scroll_mode)
        cur_cols = int(getattr(self.settings, "scroll_columns", 1))
        for cols_val, label in (
            (1, tr("По одной странице вниз (1 колонка)")),
            (2, tr("Многостраничная лента — 2 страницы в ряд")),
            (3, tr("Многостраничная лента — 3 страницы в ряд")),
            (0, tr("Многостраничная лента — авто по ширине")),
        ):
            act = menu.addAction(label, lambda checked=False, c=cols_val: self._set_scroll_columns(c))
            act.setCheckable(True)
            act.setChecked(cols_val == cur_cols)
        if self.settings.view_mode == "scroll":
            menu.addSeparator()
            menu.addAction(tr("Выключить прокрутку (1 страница)"), self._disable_scroll_mode)
        menu.exec(self.btn_scroll_mode.mapToGlobal(pos))

    def _toggle_crop_margins(self) -> None:
        self.settings.crop_margins = not self.settings.crop_margins
        self.settings_popover.sync_from_settings()
        self._on_settings_changed()

    def adjust_scale(self, delta: int) -> None:
        if not self.doc.is_fixed_layout:
            new_size = max(10, min(34, self.settings.font_size + delta))
            if new_size != self.settings.font_size:
                self.settings.font_size = new_size
                self.settings_popover.sync_from_settings()
                self._on_settings_changed()
        else:
            step = 0.12 if delta > 0 else -0.12
            self.settings.pdf_zoom = round(max(0.45, min(3.5, self.settings.pdf_zoom + step)), 2)
            self._on_settings_changed()

    def reset_scale(self) -> None:
        if not self.doc.is_fixed_layout:
            self.settings.font_size = 18
        else:
            self.settings.pdf_zoom = 1.0
        self.settings_popover.sync_from_settings()
        self._on_settings_changed()

    # ── Page Changes & Persistence ────────────────────────────────────────────

    def _on_page_changed(self, page_idx: int, total: int) -> None:
        self.page_slider.blockSignals(True)
        self.page_slider.setRange(0, max(0, total - 1))
        self.page_slider.setValue(page_idx)
        self.page_slider.blockSignals(False)

        self.page_spin.blockSignals(True)
        self.page_spin.setRange(1, max(1, total))
        self.page_spin.setValue(page_idx + 1)
        self.page_spin.blockSignals(False)

        pct = int(round((page_idx / float(max(1, total - 1))) * 100)) if total > 1 else 100
        self.lbl_total_pages.setText(f"/ {total}  ({pct}%)")

        # Update bookmark button highlight
        is_bm = page_idx in self._bookmark_pages
        self.btn_bookmark.setIcon(
            make_icon("bookmark_filled" if is_bm else "bookmark", "#F59E0B" if is_bm else "#D1D5DB", 16)
        )

        # Debounce SQLite reading progress writes so rapid scrolling stays 60 FPS
        self._pending_progress = (page_idx, total)
        self._progress_save_timer.start()

    def _flush_reading_progress(self) -> None:
        if self._progress_save_timer.isActive():
            self._progress_save_timer.stop()
        if self._pending_progress is None:
            return
        page_idx, total = self._pending_progress
        self._pending_progress = None
        self.db.update_reading_progress(self.book.id, page_idx, total, mark_opened=True)
        self.progress_updated.emit(self.book.id)

    def _on_slider_moved(self, value: int) -> None:
        total = max(1, self.doc.page_count)
        self.page_spin.blockSignals(True)
        self.page_spin.setValue(value + 1)
        self.page_spin.blockSignals(False)
        pct = int(round((value / float(max(1, total - 1))) * 100)) if total > 1 else 100
        self.lbl_total_pages.setText(f"/ {total}  ({pct}%)")
        is_bm = value in self._bookmark_pages
        self.btn_bookmark.setIcon(
            make_icon("bookmark_filled" if is_bm else "bookmark", "#F59E0B" if is_bm else "#D1D5DB", 16)
        )
        self._pending_slider_page = value
        if not self._slider_scrub_timer.isActive():
            self._slider_scrub_timer.start()

    def _on_slider_scrub_tick(self) -> None:
        pg = self._pending_slider_page
        if pg < 0:
            return
        self._pending_slider_page = -1
        self.canvas.scrub_to_page(pg)
        if not self.page_slider.isSliderDown():
            total = max(1, self.doc.page_count)
            self._pending_progress = (self.canvas.current_page, total)
            self._progress_save_timer.start()

    def _on_slider_released(self) -> None:
        if self._slider_scrub_timer.isActive():
            self._slider_scrub_timer.stop()
        self._pending_slider_page = -1
        self.canvas.go_to_page(self.page_slider.value())

    def _on_spin_jump(self) -> None:
        self.canvas.go_to_page(self.page_spin.value() - 1)
        self.canvas.setFocus()

    # ── TOC ───────────────────────────────────────────────────────────────────

    def _populate_toc(self) -> None:
        self.toc_tree.clear()
        toc = self.doc.get_toc()
        if not toc:
            placeholder = QTreeWidgetItem([tr("Оглавление не обнаружено")])
            placeholder.setData(0, Qt.ItemDataRole.UserRole, -1)
            self.toc_tree.addTopLevelItem(placeholder)
            return

        stack: list[tuple[int, QTreeWidgetItem]] = []
        for entry in toc:
            item = QTreeWidgetItem([f"{entry.title}  ({entry.page + 1})"])
            item.setData(0, Qt.ItemDataRole.UserRole, entry.page)
            while stack and stack[-1][0] >= entry.level:
                stack.pop()
            if stack:
                stack[-1][1].addChild(item)
            else:
                self.toc_tree.addTopLevelItem(item)
            stack.append((entry.level, item))
        self.toc_tree.expandToDepth(1)

    def _on_toc_clicked(self, item: QTreeWidgetItem) -> None:
        pg = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(pg, int) and pg >= 0:
            self.canvas.go_to_page(pg)

    # ── Bookmarks & Quotes ────────────────────────────────────────────────────

    def _reload_annotations(self) -> None:
        # Bookmarks
        bms = self.db.get_bookmarks(self.book.id)
        self._bookmark_pages = {bm.page for bm in bms}
        self.bookmarks_list.clear()
        for bm in bms:
            it = QListWidgetItem(f"{tr('Стр. {page}', page=bm.page + 1)} — {bm.title}")
            it.setData(Qt.ItemDataRole.UserRole, bm.page)
            self.bookmarks_list.addItem(it)

        # Quotes
        quotes = self.db.get_quotes(self.book.id)
        self.canvas.set_quotes(quotes)
        self.quotes_list.clear()
        for q in quotes:
            c_name = get_highlight_color_name(q.color)
            preview = q.text[:85] + ("…" if len(q.text) > 85 else "")
            label = f"[{tr('Стр. {page}', page=q.page + 1)} · {c_name}] «{preview}»"
            if q.note:
                label += f"\n  ↳ {q.note[:80]}"
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, q)
            self.quotes_list.addItem(it)

        # Refresh active bookmark icon
        is_bm = self.canvas.current_page in self._bookmark_pages
        self.btn_bookmark.setIcon(
            make_icon("bookmark_filled" if is_bm else "bookmark", "#F59E0B" if is_bm else "#D1D5DB", 16)
        )

    def toggle_bookmark(self) -> None:
        pg = self.canvas.current_page
        total = max(1, self.doc.page_count)
        prog = pg / float(max(1, total - 1)) if total > 1 else 1.0
        chap = self.doc.get_chapter_for_page(pg)
        title = chap if chap else tr("Страница {page}", page=pg + 1)
        self.db.toggle_bookmark(self.book.id, pg, prog, title)
        self._reload_annotations()

    def _on_bookmark_clicked(self, item: QListWidgetItem) -> None:
        pg = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(pg, int):
            self.canvas.go_to_page(pg)

    def _on_create_quote(
        self,
        page_idx: int,
        text: str,
        norm_rects: list,
        color: str,
        ask_note: bool,
    ) -> None:
        note = ""
        if ask_note:
            dlg = QuoteEditDialog(text, note="", color=color, parent=self)
            if not dlg.exec():
                return
            note = dlg.note_text
            color = dlg.selected_color

        total = max(1, self.doc.page_count)
        prog = page_idx / float(max(1, total - 1)) if total > 1 else 1.0
        self.db.add_quote(
            book_id=self.book.id,
            page=page_idx,
            progress=prog,
            text=text,
            note=note,
            color=color,
            rects=norm_rects,
        )
        self._reload_annotations()

    def _on_update_quote(self, quote_id: int, new_color: str, ask_note: bool) -> None:
        quotes = self.db.get_quotes(self.book.id)
        target = next((q for q in quotes if q.id == quote_id), None)
        if not target:
            return
        if ask_note:
            dlg = QuoteEditDialog(target.text, note=target.note, color=new_color, parent=self)
            if not dlg.exec():
                return
            self.db.update_quote(target.id, dlg.note_text, dlg.selected_color)
        else:
            self.db.update_quote(target.id, target.note, new_color)
        self._reload_annotations()

    def _on_delete_quotes(self, quote_ids: list[int]) -> None:
        for qid in quote_ids:
            self.db.delete_quote(int(qid))
        self._reload_annotations()

    def _on_quote_clicked(self, item: QListWidgetItem) -> None:
        q: Quote = item.data(Qt.ItemDataRole.UserRole)
        if q:
            self.canvas.go_to_page(q.page)

    def _on_quote_edit(self, item: QListWidgetItem) -> None:
        q: Quote = item.data(Qt.ItemDataRole.UserRole)
        if not q:
            return
        dlg = QuoteEditDialog(q.text, note=q.note, color=q.color, parent=self)
        if dlg.exec():
            self.db.update_quote(q.id, dlg.note_text, dlg.selected_color)
            self._reload_annotations()

    def _edit_selected_quote(self) -> None:
        it = self.quotes_list.currentItem()
        if it:
            self._on_quote_edit(it)

    def _delete_selected_quote(self) -> None:
        it = self.quotes_list.currentItem()
        if not it:
            return
        q: Quote = it.data(Qt.ItemDataRole.UserRole)
        if q:
            self.db.delete_quote(q.id)
            self._reload_annotations()

    # ── Full-Text Search ──────────────────────────────────────────────────────

    def _run_search(self) -> None:
        query = self.search_input.text().strip()
        self.search_results_list.clear()
        if not query:
            self._search_matches = []
            self._search_index = -1
            self.search_status.setText(tr("Введите слово или фразу"))
            self.canvas.set_search_highlights({})
            return

        matches = self.doc.search(query, crop_margins=self.settings.crop_margins)
        self._search_matches = matches
        if not matches:
            self._search_index = -1
            self.search_status.setText(tr("Ничего не найдено"))
            self.canvas.set_search_highlights({})
            return

        rects_map = {m.page: m.rects for m in matches}
        for idx, m in enumerate(matches):
            it = QListWidgetItem(f"{tr('Стр. {page}', page=m.page + 1)}: {m.snippet}")
            it.setData(Qt.ItemDataRole.UserRole, idx)
            self.search_results_list.addItem(it)

        self._search_index = 0
        self._jump_to_search_index(rects_map)

    def _step_search(self, delta: int) -> None:
        if not self._search_matches:
            return
        self._search_index = (self._search_index + delta) % len(self._search_matches)
        rects_map = {m.page: m.rects for m in self._search_matches}
        self._jump_to_search_index(rects_map)

    def _on_search_result_clicked(self, item: QListWidgetItem) -> None:
        idx = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(idx, int) and 0 <= idx < len(self._search_matches):
            self._search_index = idx
            rects_map = {m.page: m.rects for m in self._search_matches}
            self._jump_to_search_index(rects_map)

    def _jump_to_search_index(self, rects_map: dict) -> None:
        m = self._search_matches[self._search_index]
        self.search_status.setText(
            tr("Совпадение {cur} из {total}", cur=self._search_index + 1, total=len(self._search_matches))
        )
        self.search_results_list.setCurrentRow(self._search_index)
        self.canvas.set_search_highlights(rects_map, active_page=m.page)
        self.canvas.go_to_page(m.page)

    def _sync_more_menu(self) -> None:
        self._more_act_spread.setChecked(self.settings.view_mode == "spread")
        cur_cols = int(getattr(self.settings, "scroll_columns", 1))
        for cols_val, act in self._more_scroll_col_actions.items():
            act.setChecked(self.settings.view_mode == "scroll" and cols_val == cur_cols)
        self._more_act_scroll_off.setEnabled(self.settings.view_mode == "scroll")
        if hasattr(self, "_more_act_crop"):
            self._more_act_crop.setChecked(self.settings.crop_margins)

    def _update_responsive_toolbar(self) -> None:
        w = self.width()
        if w <= 0:
            return
        self.btn_settings.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly if w < 860 else Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        compact = w < 740
        ultra_compact = w < 660

        self.btn_dec.setVisible(not compact)
        self.btn_inc.setVisible(not compact)
        self.btn_spread.setVisible(not compact)
        self.btn_scroll_mode.setVisible(not compact)
        self.btn_more.setVisible(compact)

        self.title_lbl.setVisible(not ultra_compact)
        self.btn_fullscreen.setVisible(not ultra_compact)
        if hasattr(self, "btn_crop"):
            self.btn_crop.setVisible(not ultra_compact)
        if hasattr(self, "btn_ocr_quick"):
            self.btn_ocr_quick.setVisible(w >= 800)

        self.side_panel.setFixedWidth(220 if w < 700 else 300)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_responsive_toolbar()
        if self.settings_popover.isVisible():
            x = max(12, self.width() - self.settings_popover.width() - 16)
            self.settings_popover.move(x, self.top_bar.height() + 6)

    def _release_all_doc_handles(self) -> None:
        if self.page_manager is not None:
            self.page_manager.stop_worker()
        self.doc.close()

    def has_unsaved_changes(self) -> bool:
        if hasattr(self, "canvas") and self.canvas.annotation_store.has_changes:
            return True
        if self.page_manager is not None and self.page_manager.is_dirty:
            return True
        if self.text_editor is not None and self.text_editor.is_dirty:
            return True
        return False

    def cleanup(self) -> None:
        self._flush_reading_progress()
        self._release_all_doc_handles()

    # ── Workbench Modes, Visual Markup, Page Manager, Text Editor ─────────────

    def _build_markup_toolbar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("ReaderTopBar")
        bar.setMinimumWidth(0)
        bar.setStyleSheet(
            "QPushButton { padding: 4px 9px; font-size: 12px; } "
            "QToolButton { padding: 4px 7px; font-size: 12px; }"
        )
        hl = FlowLayout(bar, margin=6, h_spacing=4, v_spacing=4)

        tools = [
            ("select", tr("Курсор"), tr("Обычное выделение текста")),
            ("pen", tr("Перо"), tr("Рисование от руки")),
            ("highlighter", tr("Маркер"), tr("Полупрозрачный маркер")),
            ("textbox", tr("Текст"), tr("Добавить текстовую надпись")),
        ]
        if self.doc.format == "PDF":
            tools.append(("replace_text", tr("Замена"), tr("Заменить существующий текст в PDF")))
        tools.extend([
            ("rect", tr("Рамка"), tr("Прямоугольник")),
            ("arrow", tr("Стрелка"), tr("Стрелка")),
            ("line", tr("Линия"), tr("Прямая линия")),
            ("whiteout", tr("Замазка"), tr("Закрасить белым (whiteout)")),
            ("eraser", tr("Ластик"), tr("Стереть элемент разметки")),
        ])

        for tid, label, tip in tools:
            b = QToolButton()
            b.setText(label)
            b.setToolTip(tip)
            b.setCheckable(True)
            b.setChecked(tid == "select")
            b.clicked.connect(lambda checked=False, k=tid: self._select_markup_tool(k))
            self._markup_tool_btns[tid] = b
            hl.addWidget(b)

        palette = ["#EF4444", "#3B82F6", "#22C55E", "#FACC15", "#111317", "#FFFFFF"]
        for hx in palette:
            cb = QPushButton("")
            cb.setFixedSize(20, 20)
            cb.setCursor(Qt.CursorShape.PointingHandCursor)
            cb.clicked.connect(lambda checked=False, c=hx: self._select_markup_color(c))
            self._markup_color_btns[hx] = cb
            hl.addWidget(cb)
        self._refresh_markup_colors("#EF4444")

        self.width_combo = QComboBox()
        self.width_combo.addItem(tr("Тонк."), 0.0022)
        self.width_combo.addItem(tr("Сред."), 0.0038)
        self.width_combo.addItem(tr("Толст."), 0.0070)
        self.width_combo.setCurrentIndex(1)
        self.width_combo.currentIndexChanged.connect(
            lambda: setattr(self.canvas, "draw_width", float(self.width_combo.currentData()))
        )
        hl.addWidget(self.width_combo)

        self.btn_undo = QToolButton()
        self.btn_undo.setText(tr("Отм."))
        self.btn_undo.setToolTip(tr("Отменить (Ctrl+Z)"))
        self.btn_undo.clicked.connect(self.undo_edit)
        self.btn_redo = QToolButton()
        self.btn_redo.setText(tr("Повт."))
        self.btn_redo.setToolTip(tr("Повторить (Ctrl+Y)"))
        self.btn_redo.clicked.connect(self.redo_edit)
        hl.addWidget(self.btn_undo)
        hl.addWidget(self.btn_redo)

        if self.doc.format in ("PDF", "DJVU"):
            btn_toc_ed = QPushButton(tr("Огл."))
            btn_toc_ed.setToolTip(tr("Редактор оглавления"))
            btn_toc_ed.clicked.connect(self._open_toc_editor)
            hl.addWidget(btn_toc_ed)

            btn_ocr_auto = QPushButton(tr("Оцифровать (OCR)"))
            btn_ocr_auto.setToolTip(tr("Распознать текст с изображения (встроить слой OCR или извлечь текст)"))
            btn_ocr_auto.clicked.connect(self._open_ocr_dialog)
            hl.addWidget(btn_ocr_auto)

        if self.doc.format == "DJVU":
            btn_ocr = QPushButton(tr("Правка OCR"))
            btn_ocr.setToolTip(tr("Вручную отредактировать текстовый слой текущей страницы DJVU"))
            btn_ocr.clicked.connect(self._open_djvu_ocr_editor)
            hl.addWidget(btn_ocr)

        if self.doc.format != "PDF":
            btn_to_pdf = QPushButton(tr("В PDF"))
            btn_to_pdf.setToolTip(tr("Конвертировать в PDF..."))
            btn_to_pdf.clicked.connect(self._convert_current_to_pdf)
            hl.addWidget(btn_to_pdf)

        self.btn_save_markup = QPushButton(tr("Сохранить"))
        self.btn_save_markup.setObjectName("PrimaryBtn")
        self.btn_save_markup.clicked.connect(lambda: self.save_current_mode(save_as=False))
        hl.addWidget(self.btn_save_markup)

        btn_save_markup_as = QPushButton(tr("Сохр. как..."))
        btn_save_markup_as.setToolTip(tr("Сохранить копию как..."))
        btn_save_markup_as.clicked.connect(lambda: self.save_current_mode(save_as=True))
        hl.addWidget(btn_save_markup_as)

        return bar

    def set_mode(self, mode: str) -> None:
        if mode == self._mode:
            return
        self._mode = mode
        self.btn_mode_view.setChecked(mode == "view")
        self.btn_mode_edit.setChecked(mode == "edit")
        self.btn_mode_pages.setChecked(mode == "pages")

        is_fixed = self.doc.format in ("PDF", "DJVU", "CBZ")
        if mode == "view":
            self.markup_bar.hide()
            self.canvas.set_edit_tool(False, "select")
            self.workspace_stack.setCurrentIndex(0)
            self.bottom_bar.show()
        elif mode == "edit":
            if is_fixed:
                self.markup_bar.show()
                tool = next((k for k, b in self._markup_tool_btns.items() if b.isChecked()), "pen")
                if tool == "select":
                    tool = "pen"
                    self._select_markup_tool("pen")
                else:
                    self.canvas.set_edit_tool(True, tool)
                self.workspace_stack.setCurrentIndex(0)
                self.bottom_bar.show()
            else:
                self.markup_bar.hide()
                self.bottom_bar.hide()
                if self.text_editor is None:
                    self.text_editor = DocumentTextEditorWidget(
                        self.book.file_path, self.doc.format, self
                    )
                    self.text_editor.saved_to_disk.connect(self._on_text_editor_saved)
                    self.text_editor.export_pdf_requested.connect(self._convert_current_to_pdf)
                    self.workspace_stack.addWidget(self.text_editor)
                self.workspace_stack.setCurrentWidget(self.text_editor)
        elif mode == "pages" and is_fixed:
            self.markup_bar.hide()
            self.bottom_bar.hide()
            if self.page_manager is None:
                self.page_manager = PageManagerWidget(self.doc, self)
                self.page_manager.save_plan_requested.connect(self._on_save_page_plan)
                self.page_manager.extract_pages_requested.connect(self._on_extract_pages)
                self.page_manager.export_images_requested.connect(self._on_export_images)
                self.page_manager.jump_to_page_requested.connect(self._on_jump_from_page_manager)
                self.workspace_stack.addWidget(self.page_manager)
            self.workspace_stack.setCurrentWidget(self.page_manager)
            if not self.page_manager.is_dirty:
                self.page_manager.scroll_to_page(self.canvas.current_page)
            else:
                self.page_manager._scroll_timer.start()

    def _on_jump_from_page_manager(self, page_idx: int) -> None:
        self.set_mode("view")
        self.canvas.go_to_page(page_idx)
        self.canvas.setFocus()

    def _select_markup_tool(self, tool_id: str) -> None:
        for k, btn in self._markup_tool_btns.items():
            btn.setChecked(k == tool_id)
        if tool_id == "highlighter":
            self._select_markup_color("#FACC15")
        self.canvas.set_edit_tool(True, tool_id)

    def _select_markup_color(self, hex_c: str) -> None:
        self.canvas.draw_color = hex_c
        self._refresh_markup_colors(hex_c)

    def _refresh_markup_colors(self, active_hex: str) -> None:
        for hx, btn in self._markup_color_btns.items():
            border = "2px solid #E59A2B" if hx == active_hex else "1px solid rgba(128,128,128,0.45)"
            btn.setStyleSheet(f"background: {hx}; border: {border}; border-radius: 10px; padding: 0;")

    def _update_markup_undo_state(self) -> None:
        if not hasattr(self, "canvas"):
            return
        st = self.canvas.annotation_store
        self.btn_undo.setEnabled(st.can_undo)
        self.btn_redo.setEnabled(st.can_redo)
        self.btn_save_markup.setText(tr("Сохранить*") if st.has_changes else tr("Сохранить"))

    def undo_edit(self) -> None:
        if self._mode == "edit" and self.doc.format in ("PDF", "DJVU", "CBZ"):
            pg = self.canvas.annotation_store.undo()
            if pg is not None:
                self._update_markup_undo_state()
                self.canvas.update()
        elif self._mode == "edit" and self.text_editor is not None:
            self.text_editor.editor.undo()

    def redo_edit(self) -> None:
        if self._mode == "edit" and self.doc.format in ("PDF", "DJVU", "CBZ"):
            pg = self.canvas.annotation_store.redo()
            if pg is not None:
                self._update_markup_undo_state()
                self.canvas.update()
        elif self._mode == "edit" and self.text_editor is not None:
            self.text_editor.editor.redo()

    def _on_text_replace_requested(self, page_idx: int, norm_rect: tuple, existing: str) -> None:
        new_txt, ok = QInputDialog.getMultiLineText(
            self,
            tr("Замена текста в PDF"),
            tr("Отредактируйте фрагмент текста (пусто — удалить):"),
            text=existing,
        )
        if not ok:
            return
        x0, y0, x1, y1 = norm_rect
        est_pt = max(9.0, min(22.0, (y1 - y0) * 650.0))
        self.canvas.annotation_store.add_item(
            page_idx,
            TextReplaceItem(
                x0=x0, y0=y0, x1=x1, y1=y1,
                new_text=new_txt.strip(),
                font_size=est_pt,
                color="#111317",
                bg_color="#FFFFFF",
            ),
        )
        self._update_markup_undo_state()
        self.canvas.update()

    def save_current_mode(self, save_as: bool = False) -> None:
        if self._mode == "edit" and self.text_editor is not None:
            if save_as:
                self.text_editor.save_as()
            else:
                self.text_editor.save()
            return
        if self._mode == "pages" and self.page_manager is not None:
            self.page_manager._emit_save(save_as=save_as)
            return

        store = self.canvas.annotation_store
        if not store.has_changes:
            QMessageBox.information(self, tr("Нет изменений"), tr("На страницах пока нет новой разметки для сохранения."))
            return

        if self.doc.format not in ("PDF", "DJVU"):
            QMessageBox.information(
                self, tr("Конвертация в PDF"), tr("Для сохранения визуальной разметки этого формата сохраните документ как PDF.")
            )
            return

        src = Path(self.book.file_path).resolve()
        if save_as:
            ext = src.suffix
            dst_str, _ = QFileDialog.getSaveFileName(
                self, tr("Сохранить документ с разметкой"), str(src.with_stem(src.stem + "_annotated")), f"*{ext}"
            )
            if not dst_str:
                return
            dst = Path(dst_str).resolve()
        else:
            dst = src

        cur_pg = self.canvas.current_page
        try:
            # Close all active file handles before overwriting on Windows
            if dst == src:
                self._release_all_doc_handles()
            if self.doc.format == "PDF":
                save_pdf_with_annotations(src, dst, store)
            else:
                save_djvu_with_annotations(src, dst, store)
            if dst == src:
                store.clear_all()
                self._reload_document_after_save(dst, target_page=cur_pg)
            else:
                self._reload_document_after_save(src, target_page=cur_pg)
                self.open_new_file_requested.emit(str(dst))
            QMessageBox.information(self, tr("Сохранено"), tr("Изменения сохранены:\n{path}", path=dst))
        except Exception as exc:
            if dst == src:
                self._reload_document_after_save(src, target_page=cur_pg)
            QMessageBox.critical(self, tr("Ошибка сохранения"), tr("Не удалось сохранить изменения:\n{err}", err=exc))

    def _reload_document_after_save(self, file_path: Path, target_page: int = 0) -> None:
        self._flush_reading_progress()
        self._release_all_doc_handles()
        self.doc = BookDocument(file_path, self.settings)
        self.canvas.reset_document(self.doc)
        self.canvas.go_to_page(max(0, min(target_page, max(0, self.doc.page_count - 1))))
        if self.page_manager is not None:
            self.page_manager.reload_from_doc(self.doc)
        self._populate_toc()
        self._update_markup_undo_state()
        # Update DB stats & cover thumbnail
        meta = extract_book_metadata(file_path)
        if meta and file_path.resolve() == Path(self.book.file_path).resolve():
            self.db.refresh_book_file_stats(self.book.id, meta.file_size, self.doc.page_count, meta.cover_path)
            self.db.update_reading_progress(self.book.id, self.canvas.current_page, self.doc.page_count, mark_opened=False)
            self.progress_updated.emit(self.book.id)

    def _on_text_editor_saved(self, target_str: str) -> None:
        target = Path(target_str).resolve()
        src = Path(self.book.file_path).resolve()
        if target == src:
            self._reload_document_after_save(src, target_page=self.canvas.current_page)
        else:
            self.open_new_file_requested.emit(str(target))

    def _on_save_page_plan(self, page_ops: list, dst_str: str | None) -> None:
        src = Path(self.book.file_path).resolve()
        dst = Path(dst_str).resolve() if dst_str else src
        fmt = self.doc.format
        cur_pg = self.canvas.current_page
        try:
            if dst == src:
                self._release_all_doc_handles()
            if fmt == "PDF":
                apply_pdf_page_plan(src, dst, page_ops)
            elif fmt == "DJVU":
                apply_djvu_page_plan(src, dst, page_ops)
            elif fmt == "CBZ":
                apply_cbz_page_plan(src, dst, page_ops)
            if dst == src:
                self._reload_document_after_save(dst, target_page=min(cur_pg, max(0, len(page_ops) - 1)))
            else:
                self._reload_document_after_save(src, target_page=cur_pg)
                self.open_new_file_requested.emit(str(dst))
            QMessageBox.information(self, tr("Готово"), tr("Структура страниц сохранена:\n{path}", path=dst))
        except Exception as exc:
            if dst == src:
                self._reload_document_after_save(src, target_page=cur_pg)
            QMessageBox.critical(self, tr("Ошибка страниц"), tr("Не удалось применить изменения:\n{err}", err=exc))

    def _on_extract_pages(self, src_indices: list[int]) -> None:
        src = Path(self.book.file_path).resolve()
        ext = src.suffix
        dst_str, _ = QFileDialog.getSaveFileName(
            self, tr("Извлечь страницы в новый файл"), str(src.with_stem(src.stem + "_extract")), f"*{ext}"
        )
        if not dst_str:
            return
        try:
            if self.doc.format == "PDF":
                extract_pdf_pages(src, Path(dst_str), src_indices)
            elif self.doc.format == "DJVU":
                extract_djvu_pages(src, Path(dst_str), src_indices)
            self.open_new_file_requested.emit(dst_str)
            QMessageBox.information(self, tr("Готово"), tr("Извлечено страниц: {count}\n{path}", count=len(src_indices), path=dst_str))
        except Exception as exc:
            QMessageBox.critical(self, tr("Ошибка извлечения"), str(exc))

    def _on_export_images(self, page_indices: list[int]) -> None:
        out_dir = QFileDialog.getExistingDirectory(self, tr("Выберите папку для сохранения PNG"), str(Path(self.book.file_path).parent))
        if not out_dir:
            return
        try:
            files = export_pages_to_images(Path(self.book.file_path), Path(out_dir), page_indices, fmt="png", dpi=150)
            QMessageBox.information(self, tr("Экспорт завершён"), tr("Сохранено изображений PNG: {count}\nПапка: {path}", count=len(files), path=out_dir))
        except Exception as exc:
            QMessageBox.critical(self, tr("Ошибка экспорта"), str(exc))

    def _open_toc_editor(self) -> None:
        dlg = TocEditorDialog(self.doc.get_toc(), self.doc.page_count, self, file_path=self.book.file_path)
        if not dlg.exec():
            return
        src = Path(self.book.file_path).resolve()
        cur_pg = self.canvas.current_page
        try:
            self._release_all_doc_handles()
            if self.doc.format == "PDF":
                save_pdf_toc(src, src, dlg.result_toc)
            elif self.doc.format == "DJVU":
                save_djvu_toc(src, src, dlg.result_toc)
            self._reload_document_after_save(src, target_page=cur_pg)
        except Exception as exc:
            self._reload_document_after_save(src, target_page=cur_pg)
            QMessageBox.critical(self, tr("Ошибка оглавления"), str(exc))

    def _open_djvu_ocr_editor(self) -> None:
        pg = self.canvas.current_page
        src = Path(self.book.file_path).resolve()
        plain = get_djvu_page_plain_text(src, pg)
        dlg = DjvuOcrEditorDialog(pg + 1, plain, self)
        if not dlg.exec():
            return
        try:
            self._release_all_doc_handles()
            save_djvu_page_ocr_text(src, src, pg, dlg.edited_text)
            self._reload_document_after_save(src, target_page=pg)
        except Exception as exc:
            self._reload_document_after_save(src, target_page=pg)
            QMessageBox.critical(self, tr("Ошибка сохранения OCR"), str(exc))

    def commit_inplace_file_replacement(self, tmp_path: Path, dst_path: Path) -> None:
        """Close active handles on Windows, atomically replace the file, and reload viewer."""
        cur_pg = self.canvas.current_page
        try:
            self._release_all_doc_handles()
            os.replace(str(tmp_path), str(dst_path))
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            self._reload_document_after_save(dst_path, target_page=cur_pg)

    def _open_ocr_dialog(self) -> None:
        if self.doc.format not in ("PDF", "DJVU"):
            return
        dlg = OcrDigitizeDialog(
            self.book.file_path,
            current_page=self.canvas.current_page,
            total_pages=self.doc.page_count,
            commit_inplace_cb=self.commit_inplace_file_replacement,
            parent=self,
        )
        if dlg.exec() and dlg.output_path and dlg.chk_add_lib.isChecked():
            self.open_new_file_requested.emit(dlg.output_path)

    def _convert_current_to_pdf(self) -> None:
        dlg = ConvertDocumentDialog(self.book.file_path, self)
        if dlg.exec() and dlg.output_path and dlg.chk_add_lib.isChecked():
            self.open_new_file_requested.emit(dlg.output_path)
