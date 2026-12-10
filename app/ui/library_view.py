"""ReadErasmus PC Library View with sidebar shelves, grouping, search, quotes, and drag-and-drop."""

from __future__ import annotations

import os
from collections import Counter
from pathlib import Path

from app.qt_compat.QtCore import QSize, Qt, Signal
from app.qt_compat.QtGui import QAction, QDragEnterEvent, QDropEvent, QPixmap
from app.qt_compat.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.config import get_file_dialog_filter
from app.database import LibraryDB
from app.i18n import SUPPORTED_LANGUAGES, detect_system_language, get_language_info, tr
from app.models import (
    Book,
    HIGHLIGHT_COLORS,
    Quote,
    ReaderSettings,
    STATUS_FINISHED,
    STATUS_READING,
    STATUS_TO_READ,
    STATUS_UNREAD,
    get_status_label,
)
from app.ui.dialogs import (
    AboutDialog,
    BackupSyncDialog,
    BookDetailsDialog,
    ShortcutsDialog,
    WatchedFoldersDialog,
    WindowsDefaultsDialog,
)
from app.ui.editor_dialogs import ConvertDocumentDialog, MergeDocumentsDialog
from app.ui.flow_layout import FlowLayout
from app.ui.icons import make_icon


class BookCardWidget(QFrame):
    """Clickable book card (Grid or List layout) with cover, progress bar, favorite & context menu."""

    open_requested = Signal(int, str)  # book_id, mode ("view"|"edit"|"pages")
    convert_requested = Signal(str)    # file_path
    ocr_requested = Signal(str)        # file_path
    changed = Signal()

    def __init__(self, db: LibraryDB, book: Book, list_mode: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self.book = book
        self.list_mode = list_mode
        self.setObjectName("BookCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        if list_mode:
            self._build_list_layout()
        else:
            self._build_grid_layout()

    def _load_cover_pixmap(self, w: int, h: int) -> QPixmap:
        if self.book.cover_path and Path(self.book.cover_path).exists():
            pm = QPixmap(self.book.cover_path)
            if not pm.isNull():
                return pm.scaled(
                    w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation
                )
        pm = QPixmap(w, h)
        pm.fill(Qt.GlobalColor.darkGray)
        return pm

    def _build_grid_layout(self) -> None:
        self.setFixedSize(184, 326)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        # Cover container with overlaid format badge & favorite button
        cover_holder = QWidget()
        cover_holder.setFixedSize(164, 224)
        cover_lbl = QLabel(cover_holder)
        cover_lbl.setGeometry(0, 0, 164, 224)
        cover_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cover_lbl.setPixmap(self._load_cover_pixmap(164, 224))
        cover_lbl.setStyleSheet("border-radius: 7px;")

        badge = QLabel(self.book.format, cover_holder)
        badge.setStyleSheet(
            "background: rgba(16, 18, 24, 0.84); color: #F3F4F6; font-size: 10px; "
            "font-weight: 700; padding: 2px 6px; border-radius: 4px;"
        )
        badge.move(6, 6)
        badge.adjustSize()

        fav_btn = QToolButton(cover_holder)
        fav_btn.setIcon(
            make_icon(
                "star_filled" if self.book.is_favorite else "star",
                "#F59E0B" if self.book.is_favorite else "#E5E7EB",
                15,
            )
        )
        fav_btn.setStyleSheet(
            "QToolButton { background: rgba(16,18,24,0.72); border-radius: 13px; padding: 4px; border: none; }"
            "QToolButton:hover { background: rgba(16,18,24,0.92); }"
        )
        fav_btn.setFixedSize(26, 26)
        fav_btn.move(132, 6)
        fav_btn.clicked.connect(self._toggle_favorite)

        layout.addWidget(cover_holder)

        # Thin progress bar
        pbar = QProgressBar()
        pbar.setRange(0, 100)
        pbar.setValue(self.book.progress_percent)
        pbar.setTextVisible(False)
        pbar.setFixedHeight(4)
        layout.addWidget(pbar)

        title = QLabel(self.book.title)
        title.setWordWrap(True)
        title.setMaximumHeight(34)
        title.setStyleSheet("font-weight: 600; font-size: 12.5px;")
        layout.addWidget(title)

        sub_text = self.book.author or tr("Автор не указан")
        if self.book.series:
            s_idx = f" #{self.book.series_index}" if self.book.series_index else ""
            sub_text = f"{sub_text} · {self.book.series}{s_idx}"
        sub = QLabel(sub_text)
        sub.setStyleSheet("font-size: 11px; opacity: 0.72;")
        sub.setMaximumHeight(16)
        layout.addWidget(sub)

        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        status_lbl = QLabel(get_status_label(self.book.status))
        status_lbl.setStyleSheet("font-size: 10.5px; color: #E59A2B; font-weight: 500;")
        pct_lbl = QLabel(f"{self.book.progress_percent}%" if self.book.progress > 0 else "")
        pct_lbl.setStyleSheet("font-size: 10.5px; opacity: 0.7;")
        meta_row.addWidget(status_lbl)
        meta_row.addStretch()
        meta_row.addWidget(pct_lbl)
        layout.addLayout(meta_row)

    def _build_list_layout(self) -> None:
        self.setMinimumHeight(96)
        self.setMaximumHeight(104)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 14, 10)
        layout.setSpacing(14)

        cover_lbl = QLabel()
        cover_lbl.setFixedSize(56, 78)
        cover_lbl.setPixmap(self._load_cover_pixmap(56, 78))
        cover_lbl.setStyleSheet("border-radius: 5px;")
        layout.addWidget(cover_lbl)

        center = QVBoxLayout()
        center.setSpacing(3)
        title_row = QHBoxLayout()
        title = QLabel(self.book.title)
        title.setStyleSheet("font-weight: 600; font-size: 14px;")
        badge = QLabel(self.book.format)
        badge.setStyleSheet(
            "background: rgba(229,154,43,0.18); color: #E59A2B; font-size: 10px; "
            "font-weight: 700; padding: 2px 7px; border-radius: 4px;"
        )
        title_row.addWidget(title)
        title_row.addWidget(badge)
        title_row.addStretch()
        center.addLayout(title_row)

        author_line = self.book.author or tr("Автор не указан")
        if self.book.series:
            s_idx = f" #{self.book.series_index}" if self.book.series_index else ""
            author_line += f"  ·  {tr('Серия:')} {self.book.series}{s_idx}"
        author_lbl = QLabel(author_line)
        author_lbl.setStyleSheet("font-size: 12px; opacity: 0.78;")
        center.addWidget(author_lbl)

        # Progress bar + status
        prog_row = QHBoxLayout()
        pbar = QProgressBar()
        pbar.setRange(0, 100)
        pbar.setValue(self.book.progress_percent)
        pbar.setTextVisible(False)
        pbar.setFixedWidth(180)
        pbar.setFixedHeight(5)
        prog_lbl = QLabel(
            f"{self.book.progress_percent}%  ·  {get_status_label(self.book.status)}"
        )
        prog_lbl.setStyleSheet("font-size: 11px; opacity: 0.75;")
        prog_row.addWidget(pbar)
        prog_row.addWidget(prog_lbl)
        prog_row.addStretch()
        center.addLayout(prog_row)

        layout.addLayout(center, 1)

        fav_btn = QToolButton()
        fav_btn.setIcon(
            make_icon(
                "star_filled" if self.book.is_favorite else "star",
                "#F59E0B" if self.book.is_favorite else "#9CA3AF",
                18,
            )
        )
        fav_btn.clicked.connect(self._toggle_favorite)
        layout.addWidget(fav_btn)

    def _toggle_favorite(self) -> None:
        self.book.is_favorite = not self.book.is_favorite
        self.db.set_book_favorite(self.book.id, self.book.is_favorite)
        self.changed.emit()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.open_requested.emit(self.book.id, "view")
        elif event.button() == Qt.MouseButton.RightButton:
            self._show_context_menu(event.globalPosition().toPoint())
        super().mousePressEvent(event)

    def _show_context_menu(self, pos) -> None:
        menu = QMenu(self)
        act_open = menu.addAction(tr("Открыть документ"))
        act_edit = menu.addAction(tr("Редактировать / Разметка"))
        act_pages = menu.addAction(tr("Менеджер страниц")) if self.book.format in ("PDF", "DJVU", "CBZ") else None
        act_ocr = menu.addAction(tr("Оцифровать текст (OCR)...")) if self.book.format in ("PDF", "DJVU") else None
        act_conv = menu.addAction(tr("Конвертировать в PDF / PNG..."))
        act_info = menu.addAction(tr("О документе и метаданные..."))
        menu.addSeparator()

        status_menu = menu.addMenu(tr("Статус / Полка"))
        status_actions: dict[QAction, str] = {}
        for key in (STATUS_READING, STATUS_TO_READ, STATUS_FINISHED, STATUS_UNREAD):
            a = status_menu.addAction(get_status_label(key))
            a.setCheckable(True)
            a.setChecked(self.book.status == key)
            status_actions[a] = key

        act_fav = menu.addAction(tr("Убрать из избранного") if self.book.is_favorite else tr("Добавить в избранное ★"))
        act_folder = menu.addAction(tr("Показать файл в Проводнике"))
        menu.addSeparator()
        act_del = menu.addAction(tr("Удалить из библиотеки"))

        chosen = menu.exec(pos)
        if chosen == act_open:
            self.open_requested.emit(self.book.id, "view")
        elif chosen == act_edit:
            self.open_requested.emit(self.book.id, "edit")
        elif act_pages and chosen == act_pages:
            self.open_requested.emit(self.book.id, "pages")
        elif act_ocr and chosen == act_ocr:
            self.ocr_requested.emit(self.book.file_path)
        elif chosen == act_conv:
            self.convert_requested.emit(self.book.file_path)
        elif chosen == act_info:
            dlg = BookDetailsDialog(self.db, self.book, self)
            if dlg.exec():
                self.changed.emit()
        elif chosen in status_actions:
            self.db.set_book_status(self.book.id, status_actions[chosen])
            self.changed.emit()
        elif chosen == act_fav:
            self._toggle_favorite()
        elif chosen == act_folder:
            p = Path(self.book.file_path)
            if p.exists():
                os.startfile(str(p.parent))
        elif chosen == act_del:
            ans = QMessageBox.question(
                self,
                tr("Удалить из библиотеки?"),
                tr(
                    "Удалить «{title}» из списка библиотеки?\n(Сам файл на диске останется нетронутым.)",
                    title=self.book.title,
                ),
            )
            if ans == QMessageBox.StandardButton.Yes:
                self.db.delete_book(self.book.id)
                self.changed.emit()


class LibraryView(QWidget):
    """Main Student Document Workbench Library screen."""

    open_book_requested = Signal(int, int, str)  # book_id, target_page (-1 = resume), mode
    import_paths_requested = Signal(list)       # list[str]
    scan_folders_requested = Signal()
    app_theme_toggled = Signal()
    settings_restored = Signal()
    ocr_requested = Signal(str)  # file_path (empty to pick in dialog)
    language_changed = Signal(str)  # 'auto' or language code

    def __init__(self, db: LibraryDB, settings: ReaderSettings, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self.settings = settings
        self.setAcceptDrops(True)

        self._all_books: list[Book] = []
        self._active_section: str = "all"       # reading, all, favorites, to_read, finished, authors, series, collections, folders, quotes
        self._group_filter: str | None = None   # selected author/series/collection/folder name

        self._nav_buttons: dict[str, QPushButton] = {}
        self._sidebar_user_pinned: bool | None = None
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        self.setMinimumWidth(0)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ── Left Sidebar ──────────────────────────────────────────────────────
        self.sidebar = QWidget()
        self.sidebar.setObjectName("LibrarySidebar")
        self.sidebar.setFixedWidth(236)
        sb_layout = QVBoxLayout(self.sidebar)
        sb_layout.setContentsMargins(14, 16, 14, 14)
        sb_layout.setSpacing(4)

        brand = QLabel("ReadErasmus")
        brand.setStyleSheet("font-size: 17px; font-weight: 700; color: #E59A2B; padding: 2px 6px 0px 6px;")
        sb_layout.addWidget(brand)
        sub_brand = QLabel(tr("Работа с документами"))
        sub_brand.setStyleSheet("font-size: 11px; opacity: 0.65; padding: 0px 6px 8px 6px;")
        sb_layout.addWidget(sub_brand)

        # Action buttons row
        add_row = QHBoxLayout()
        add_row.setSpacing(6)
        btn_add = QPushButton(tr("Добавить"))
        btn_add.setObjectName("PrimaryBtn")
        btn_add.setIcon(make_icon("plus", "#111317", 15))
        btn_add.clicked.connect(self._pick_files)

        btn_folders = QPushButton(tr("Папки"))
        btn_folders.setIcon(make_icon("folder", "#E59A2B", 15))
        btn_folders.clicked.connect(self._open_watched_folders)

        add_row.addWidget(btn_add, 1)
        add_row.addWidget(btn_folders)
        sb_layout.addLayout(add_row)
        sb_layout.addSpacing(8)

        # Primary Shelves
        shelves = [
            ("reading", tr("В работе"), "book_open"),
            ("all", tr("Все документы"), "library"),
            ("favorites", tr("Избранное"), "star"),
        ]
        for key, label, icon_name in shelves:
            btn = self._create_nav_button(key, label, icon_name)
            sb_layout.addWidget(btn)

        div = QFrame()
        div.setFrameShape(QFrame.Shape.HLine)
        div.setStyleSheet("background: rgba(128,128,128,0.22); max-height: 1px; margin: 8px 4px;")
        sb_layout.addWidget(div)

        # Grouping views
        groups = [
            ("authors", tr("Авторы"), "users"),
            ("collections", tr("Коллекции"), "tag"),
            ("folders", tr("Папки на диске"), "folder"),
            ("quotes", tr("Конспекты и цитаты"), "quote"),
        ]
        for key, label, icon_name in groups:
            btn = self._create_nav_button(key, label, icon_name)
            sb_layout.addWidget(btn)

        div2 = QFrame()
        div2.setFrameShape(QFrame.Shape.HLine)
        div2.setStyleSheet("background: rgba(128,128,128,0.22); max-height: 1px; margin: 8px 4px;")
        sb_layout.addWidget(div2)

        tools_lbl = QLabel(tr("ИНСТРУМЕНТЫ"))
        tools_lbl.setStyleSheet("font-size: 10px; font-weight: 700; opacity: 0.55; padding: 2px 8px;")
        sb_layout.addWidget(tools_lbl)

        btn_merge = QPushButton(f"  {tr('Объединить файлы')}")
        btn_merge.setProperty("class", "nav-btn")
        btn_merge.setIcon(make_icon("layers", "#E59A2B", 15))
        btn_merge.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_merge.clicked.connect(self._open_merge_dialog)
        sb_layout.addWidget(btn_merge)

        btn_convert = QPushButton(f"  {tr('Конвертер (в PDF / PNG)')}")
        btn_convert.setProperty("class", "nav-btn")
        btn_convert.setIcon(make_icon("refresh", "#E59A2B", 15))
        btn_convert.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_convert.clicked.connect(lambda: self._open_convert_dialog(""))
        sb_layout.addWidget(btn_convert)

        btn_ocr = QPushButton(f"  {tr('Оцифровать текст (OCR)')}")
        btn_ocr.setProperty("class", "nav-btn")
        btn_ocr.setIcon(make_icon("ocr", "#E59A2B", 15))
        btn_ocr.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ocr.clicked.connect(lambda: self.ocr_requested.emit(""))
        sb_layout.addWidget(btn_ocr)

        self.btn_defaults = QPushButton(f"  {tr('По умолчанию в Windows')}")
        self.btn_defaults.setProperty("class", "nav-btn")
        self.btn_defaults.setIcon(make_icon("check_circle", "#E59A2B", 15))
        self.btn_defaults.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_defaults.clicked.connect(lambda: WindowsDefaultsDialog(self).exec())
        sb_layout.addWidget(self.btn_defaults)

        sb_layout.addStretch()

        # Scan progress banner (hidden when idle)
        self.scan_status_lbl = QLabel("")
        self.scan_status_lbl.setWordWrap(True)
        self.scan_status_lbl.setStyleSheet("font-size: 11px; color: #E59A2B; padding: 4px;")
        self.scan_status_lbl.hide()
        sb_layout.addWidget(self.scan_status_lbl)

        # Bottom utility buttons
        util_row = QHBoxLayout()
        util_row.setSpacing(4)
        btn_backup = QToolButton()
        btn_backup.setToolTip(tr("Синхронизация и бэкап"))
        btn_backup.setIcon(make_icon("backup", "#9AA3B2", 17))
        btn_backup.clicked.connect(self._open_backup_dialog)

        btn_theme = QToolButton()
        btn_theme.setToolTip(tr("Светлая / тёмная тема интерфейса"))
        btn_theme.setIcon(make_icon("sun" if self.settings.app_dark_mode else "moon", "#9AA3B2", 17))
        btn_theme.clicked.connect(self.app_theme_toggled.emit)
        self.btn_theme_toggle = btn_theme

        btn_keys = QToolButton()
        btn_keys.setToolTip(tr("Горячие клавиши ПК"))
        btn_keys.setIcon(make_icon("keyboard", "#9AA3B2", 17))
        btn_keys.clicked.connect(lambda: ShortcutsDialog(self).exec())

        btn_rescan = QToolButton()
        btn_rescan.setToolTip(tr("Пересканировать папки"))
        btn_rescan.setIcon(make_icon("refresh", "#9AA3B2", 17))
        btn_rescan.clicked.connect(self.scan_folders_requested.emit)

        self.btn_language = QToolButton()
        self.btn_language.setToolTip(tr("Язык интерфейса"))
        self.btn_language.setIcon(make_icon("globe", "#9AA3B2", 17))
        self.btn_language.clicked.connect(self._open_language_menu)

        btn_about = QToolButton()
        btn_about.setToolTip(tr("О программе и лицензия"))
        btn_about.setIcon(make_icon("info", "#9AA3B2", 17))
        btn_about.clicked.connect(self._open_about)

        util_row.addWidget(btn_backup)
        util_row.addWidget(btn_rescan)
        util_row.addWidget(btn_theme)
        util_row.addWidget(btn_keys)
        util_row.addWidget(self.btn_language)
        util_row.addWidget(btn_about)
        util_row.addStretch()
        sb_layout.addLayout(util_row)

        outer.addWidget(self.sidebar)

        # ── Main Content Area ─────────────────────────────────────────────────
        main_panel = QWidget()
        main_panel.setMinimumWidth(0)
        main_layout = QVBoxLayout(main_panel)
        main_layout.setContentsMargins(16, 14, 16, 12)
        main_layout.setSpacing(10)

        # Header & Search/Filter bar (FlowLayout wraps smoothly on narrow windows)
        top_bar = FlowLayout(margin=0, h_spacing=8, v_spacing=6)

        self.btn_toggle_sidebar = QToolButton()
        self.btn_toggle_sidebar.setIcon(make_icon("toc", "#D1D5DB", 16))
        self.btn_toggle_sidebar.setToolTip(tr("Показать / скрыть боковую панель"))
        self.btn_toggle_sidebar.clicked.connect(self._toggle_sidebar_manual)
        self.btn_toggle_sidebar.hide()
        top_bar.addWidget(self.btn_toggle_sidebar)

        self.section_title = QLabel(tr("Все документы"))
        self.section_title.setStyleSheet("font-size: 20px; font-weight: 700; padding-right: 6px;")
        top_bar.addWidget(self.section_title)

        self.back_group_btn = QPushButton(tr("← Назад к списку"))
        self.back_group_btn.clicked.connect(self._clear_group_filter)
        self.back_group_btn.hide()
        top_bar.addWidget(self.back_group_btn)

        self.new_collection_btn = QPushButton(tr("+ Коллекция"))
        self.new_collection_btn.clicked.connect(self._create_collection)
        self.new_collection_btn.hide()
        top_bar.addWidget(self.new_collection_btn)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(tr("Поиск по названию, автору..."))
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setMinimumWidth(140)
        self.search_input.setMaximumWidth(250)
        self.search_input.textChanged.connect(self._render_content)
        top_bar.addWidget(self.search_input)

        self.format_filter = QComboBox()
        self.format_filter.addItem(tr("Все форматы"), "ALL")
        for fmt in ("FB2", "EPUB", "PDF", "MOBI", "DOCX", "TXT", "RTF", "CBZ", "CBR", "DJVU"):
            self.format_filter.addItem(fmt, fmt)
        self.format_filter.currentIndexChanged.connect(self._render_content)
        top_bar.addWidget(self.format_filter)

        self.sort_combo = QComboBox()
        self.sort_combo.addItem(tr("Недавние"), "recent")
        self.sort_combo.addItem(tr("По названию"), "title")
        self.sort_combo.addItem(tr("По автору"), "author")
        self.sort_combo.addItem(tr("По прогрессу"), "progress")
        self.sort_combo.addItem(tr("По дате добавления"), "added")
        s_idx = self.sort_combo.findData(self.settings.library_sort_by)
        if s_idx >= 0:
            self.sort_combo.setCurrentIndex(s_idx)
        self.sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        top_bar.addWidget(self.sort_combo)

        self.btn_grid = QToolButton()
        self.btn_grid.setCheckable(True)
        self.btn_grid.setChecked(self.settings.library_view_mode == "grid")
        self.btn_grid.setIcon(make_icon("grid", "#D1D5DB", 16))
        self.btn_grid.setToolTip(tr("Сетка обложек"))
        self.btn_grid.clicked.connect(lambda: self._set_view_mode("grid"))

        self.btn_list = QToolButton()
        self.btn_list.setCheckable(True)
        self.btn_list.setChecked(self.settings.library_view_mode == "list")
        self.btn_list.setIcon(make_icon("list", "#D1D5DB", 16))
        self.btn_list.setToolTip(tr("Список"))
        self.btn_list.clicked.connect(lambda: self._set_view_mode("list"))

        top_bar.addWidget(self.btn_grid)
        top_bar.addWidget(self.btn_list)
        main_layout.addLayout(top_bar)

        # Scrollable grid/list viewport
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setMinimumWidth(0)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.content_container = QWidget()
        self.content_layout = QVBoxLayout(self.content_container)
        self.content_layout.setContentsMargins(0, 4, 8, 20)
        self.content_layout.setSpacing(12)
        self.scroll.setWidget(self.content_container)
        main_layout.addWidget(self.scroll, 1)

        outer.addWidget(main_panel, 1)
        self._update_nav_styles()

    def _create_nav_button(self, key: str, label: str, icon_name: str) -> QPushButton:
        btn = QPushButton(f"  {label}")
        btn.setProperty("class", "nav-btn")
        btn.setObjectName(f"nav_{key}")
        btn.setProperty("nav_label", label)
        btn.setProperty("nav_icon", icon_name)
        btn.setIcon(make_icon(icon_name, "#9AA3B2", 16))
        btn.setIconSize(QSize(16, 16))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda checked=False, k=key: self._select_section(k))
        self._nav_buttons[key] = btn
        return btn

    def _update_nav_styles(self) -> None:
        for k, btn in self._nav_buttons.items():
            active = k == self._active_section
            btn.setProperty("active", "true" if active else "false")
            icon_name = btn.property("nav_icon")
            btn.setIcon(make_icon(icon_name, "#E59A2B" if active else "#9AA3B2", 16))
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _select_section(self, key: str) -> None:
        self._active_section = key
        self._group_filter = None
        self._update_nav_styles()
        self._render_content()

    def _clear_group_filter(self) -> None:
        self._group_filter = None
        self._render_content()

    def _set_view_mode(self, mode: str) -> None:
        self.settings.library_view_mode = mode
        self.db.save_settings(self.settings)
        self.btn_grid.setChecked(mode == "grid")
        self.btn_list.setChecked(mode == "list")
        self._render_content()

    def _on_sort_changed(self) -> None:
        self.settings.library_sort_by = str(self.sort_combo.currentData())
        self.db.save_settings(self.settings)
        self._render_content()

    def _open_language_menu(self) -> None:
        menu = QMenu(self)
        cur_setting = (self.settings.ui_language or "auto").strip().lower()
        sys_info = get_language_info(detect_system_language())
        act_auto = menu.addAction(tr("Авто (язык Windows: {lang})", lang=sys_info.native_name))
        act_auto.setCheckable(True)
        act_auto.setChecked(cur_setting == "auto")
        act_auto.setData("auto")
        menu.addSeparator()

        for lang_info in SUPPORTED_LANGUAGES:
            act = menu.addAction(lang_info.native_name)
            act.setCheckable(True)
            act.setChecked(cur_setting == lang_info.code)
            act.setData(lang_info.code)

        chosen = menu.exec(self.btn_language.mapToGlobal(self.btn_language.rect().topLeft()))
        if chosen is not None and chosen.data():
            self.language_changed.emit(str(chosen.data()))

    def _open_about(self) -> None:
        AboutDialog(self).exec()

    def get_view_state(self) -> dict:
        return {
            "section": self._active_section,
            "group_filter": self._group_filter,
            "search_text": self.search_input.text(),
            "fmt_data": self.format_filter.currentData(),
            "sidebar_pinned": self._sidebar_user_pinned,
        }

    def restore_view_state(
        self,
        section: str = "all",
        group_filter: str | None = None,
        search_text: str = "",
        fmt_data: object = "ALL",
        sidebar_pinned: bool | None = None,
    ) -> None:
        self._active_section = section
        self._group_filter = group_filter
        self._sidebar_user_pinned = sidebar_pinned
        self.search_input.blockSignals(True)
        self.search_input.setText(search_text)
        self.search_input.blockSignals(False)
        self.format_filter.blockSignals(True)
        f_idx = self.format_filter.findData(fmt_data)
        if f_idx >= 0:
            self.format_filter.setCurrentIndex(f_idx)
        self.format_filter.blockSignals(False)
        self._update_nav_styles()
        self._render_content()

    def set_scan_status(self, text: str) -> None:
        if text:
            self.scan_status_lbl.setText(text)
            self.scan_status_lbl.show()
        else:
            self.scan_status_lbl.hide()

    def refresh(self) -> None:
        self._all_books = self.db.get_all_books()
        self._update_sidebar_counts()
        self._render_content()

    def _update_sidebar_counts(self) -> None:
        counts = {
            "reading": sum(1 for b in self._all_books if b.status == STATUS_READING),
            "all": len(self._all_books),
            "favorites": sum(1 for b in self._all_books if b.is_favorite),
            "to_read": sum(1 for b in self._all_books if b.status == STATUS_TO_READ),
            "finished": sum(1 for b in self._all_books if b.status == STATUS_FINISHED),
        }
        for key, count in counts.items():
            btn = self._nav_buttons.get(key)
            if btn:
                base = btn.property("nav_label")
                btn.setText(f"  {base}  ({count})" if count else f"  {base}")

    def _clear_content(self) -> None:
        while self.content_layout.count():
            item = self.content_layout.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _render_content(self) -> None:
        self._clear_content()

        titles = {
            "reading": tr("В работе"),
            "all": tr("Все документы"),
            "favorites": tr("Избранное"),
            "authors": tr("Авторы"),
            "collections": tr("Коллекции"),
            "folders": tr("Папки на диске"),
            "quotes": tr("Конспекты и цитаты"),
        }
        base_title = titles.get(self._active_section, tr("Библиотека"))
        if self._group_filter:
            self.section_title.setText(f"{base_title}: {self._group_filter}")
            self.back_group_btn.show()
        else:
            self.section_title.setText(base_title)
            self.back_group_btn.hide()

        self.new_collection_btn.setVisible(self._active_section == "collections" and not self._group_filter)

        if self._active_section == "quotes":
            self._render_quotes_view()
            return

        if self._active_section in ("authors", "series", "collections", "folders") and not self._group_filter:
            self._render_group_index(self._active_section)
            return

        books = self._filter_and_sort_books()
        if not books:
            self._render_empty_state()
            return

        if self.settings.library_view_mode == "list":
            for b in books:
                card = BookCardWidget(self.db, b, list_mode=True)
                card.open_requested.connect(lambda bid, mode: self.open_book_requested.emit(bid, -1, mode))
                card.convert_requested.connect(self._open_convert_dialog)
                card.ocr_requested.connect(self.ocr_requested.emit)
                card.changed.connect(self.refresh)
                self.content_layout.addWidget(card)
            self.content_layout.addStretch()
        else:
            grid_host = QWidget()
            grid = QGridLayout(grid_host)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(14)
            avail_w = max(200, self.scroll.viewport().width() - 16)
            cols = max(1, avail_w // 198)
            for idx, b in enumerate(books):
                card = BookCardWidget(self.db, b, list_mode=False)
                card.open_requested.connect(lambda bid, mode: self.open_book_requested.emit(bid, -1, mode))
                card.convert_requested.connect(self._open_convert_dialog)
                card.ocr_requested.connect(self.ocr_requested.emit)
                card.changed.connect(self.refresh)
                grid.addWidget(card, idx // cols, idx % cols, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            grid.setColumnStretch(cols, 1)
            self.content_layout.addWidget(grid_host)
            self.content_layout.addStretch()

    def _filter_and_sort_books(self) -> list[Book]:
        books = list(self._all_books)
        sec = self._active_section
        if sec == "reading":
            books = [b for b in books if b.status == STATUS_READING]
        elif sec == "favorites":
            books = [b for b in books if b.is_favorite]
        elif sec == "to_read":
            books = [b for b in books if b.status == STATUS_TO_READ]
        elif sec == "finished":
            books = [b for b in books if b.status == STATUS_FINISHED]
        elif sec == "authors" and self._group_filter:
            no_author = tr("Без автора")
            books = [b for b in books if (b.author or no_author) == self._group_filter]
        elif sec == "series" and self._group_filter:
            books = [b for b in books if b.series == self._group_filter]
        elif sec == "collections" and self._group_filter:
            books = [b for b in books if self._group_filter in b.collections]
        elif sec == "folders" and self._group_filter:
            books = [b for b in books if str(Path(b.file_path).parent) == self._group_filter]

        fmt = str(self.format_filter.currentData())
        if fmt and fmt != "ALL":
            books = [b for b in books if b.format == fmt]

        q = self.search_input.text().strip().lower()
        if q:
            books = [
                b for b in books
                if q in b.title.lower() or q in b.author.lower() or q in b.series.lower() or q in b.format.lower()
            ]

        sort_by = self.settings.library_sort_by
        if sec == "series" and self._group_filter:
            books.sort(key=lambda b: (int(b.series_index) if b.series_index.isdigit() else 9999, b.title.lower()))
        elif sort_by == "title":
            books.sort(key=lambda b: b.title.lower())
        elif sort_by == "author":
            books.sort(key=lambda b: (b.author.lower() or "\uffff", b.title.lower()))
        elif sort_by == "progress":
            books.sort(key=lambda b: b.progress, reverse=True)
        elif sort_by == "added":
            books.sort(key=lambda b: b.added_at, reverse=True)
        else:  # recent
            books.sort(key=lambda b: (b.last_opened_at or "", b.added_at), reverse=True)

        return books

    def _render_group_index(self, kind: str) -> None:
        q = self.search_input.text().strip().lower()
        counter: Counter[str] = Counter()

        if kind == "authors":
            no_author = tr("Без автора")
            for b in self._all_books:
                counter[b.author or no_author] += 1
        elif kind == "series":
            for b in self._all_books:
                if b.series:
                    counter[b.series] += 1
        elif kind == "collections":
            for c in self.db.get_collections():
                counter[c.name] = c.book_count
        elif kind == "folders":
            for b in self._all_books:
                counter[str(Path(b.file_path).parent)] += 1

        items = [(k, v) for k, v in sorted(counter.items(), key=lambda kv: kv[0].lower()) if not q or q in k.lower()]
        if not items:
            self._render_empty_state(
                tr("Здесь пока пусто.") if kind != "collections" else tr("Создайте первую коллекцию кнопкой «+ Коллекция».")
            )
            return

        for name, count in items:
            row = QFrame()
            row.setObjectName("BookCard")
            row.setCursor(Qt.CursorShape.PointingHandCursor)
            hl = QHBoxLayout(row)
            hl.setContentsMargins(16, 12, 16, 12)
            lbl = QLabel(name)
            lbl.setStyleSheet("font-size: 14px; font-weight: 600;")
            cnt = QLabel(tr("{count} кн.", count=count))
            cnt.setStyleSheet("font-size: 12px; color: #E59A2B; font-weight: 600;")
            hl.addWidget(lbl, 1)
            hl.addWidget(cnt)
            row.mousePressEvent = lambda ev, n=name: self._enter_group(n)
            self.content_layout.addWidget(row)

        self.content_layout.addStretch()

    def _enter_group(self, name: str) -> None:
        self._group_filter = name
        self._render_content()

    def _render_quotes_view(self) -> None:
        quotes = self.db.get_quotes()
        q = self.search_input.text().strip().lower()
        if q:
            quotes = [
                item for item in quotes
                if q in item.text.lower() or q in item.note.lower() or q in item.book_title.lower()
            ]
        if not quotes:
            self._render_empty_state(
                tr("У вас пока нет сохранённых цитат.\nВыделите любой фрагмент текста во время чтения, чтобы сохранить цитату.")
            )
            return

        for item in quotes:
            card = self._build_quote_card(item)
            self.content_layout.addWidget(card)
        self.content_layout.addStretch()

    def _build_quote_card(self, q: Quote) -> QFrame:
        card = QFrame()
        card.setObjectName("BookCard")
        hex_c = HIGHLIGHT_COLORS.get(q.color, HIGHLIGHT_COLORS["yellow"])["hex"]
        card.setStyleSheet(f"QFrame#BookCard {{ border-left: 4px solid {hex_c}; }}")
        vl = QVBoxLayout(card)
        vl.setContentsMargins(16, 12, 16, 12)
        vl.setSpacing(6)

        header = QHBoxLayout()
        book_lbl = QLabel(f"<b>{q.book_title}</b>" + (f" · {q.book_author}" if q.book_author else ""))
        book_lbl.setStyleSheet("font-size: 12px; opacity: 0.8;")
        pg_lbl = QLabel(tr("Стр. {page}", page=q.page + 1))
        pg_lbl.setStyleSheet("font-size: 11px; color: #E59A2B; font-weight: 600;")
        jump_btn = QPushButton(tr("Перейти"))
        jump_btn.clicked.connect(lambda checked=False, bid=q.book_id, pg=q.page: self.open_book_requested.emit(bid, pg, "view"))
        del_btn = QToolButton()
        del_btn.setIcon(make_icon("trash", "#9CA3AF", 15))
        del_btn.clicked.connect(lambda checked=False, qid=q.id: self._delete_quote(qid))

        header.addWidget(book_lbl, 1)
        header.addWidget(pg_lbl)
        header.addWidget(jump_btn)
        header.addWidget(del_btn)
        vl.addLayout(header)

        txt = QLabel(f"«{q.text}»")
        txt.setWordWrap(True)
        txt.setStyleSheet("font-size: 13.5px; font-style: italic;")
        vl.addWidget(txt)

        if q.note:
            note_lbl = QLabel(tr("Заметка: {note}", note=q.note))
            note_lbl.setWordWrap(True)
            note_lbl.setStyleSheet("font-size: 12px; opacity: 0.85; padding-top: 2px;")
            vl.addWidget(note_lbl)

        return card

    def _delete_quote(self, quote_id: int) -> None:
        self.db.delete_quote(quote_id)
        self._render_content()

    def _render_empty_state(self, custom_msg: str | None = None) -> None:
        box = QWidget()
        vl = QVBoxLayout(box)
        vl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        vl.setSpacing(12)
        vl.addSpacing(60)

        icon_lbl = QLabel()
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_lbl.setPixmap(make_icon("book_open", "#E59A2B", 48).pixmap(48, 48))
        vl.addWidget(icon_lbl)

        msg = QLabel(
            custom_msg
            or tr(
                "Перетащите файлы или папки с книгами прямо в это окно\n"
                "либо нажмите «Добавить» / «Папки» для сканирования библиотеки.\n\n"
                "Поддержка: FB2, EPUB, PDF, MOBI, DOCX, RTF, TXT, CBZ, CBR, DJVU"
            )
        )
        msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        msg.setStyleSheet("font-size: 14px; opacity: 0.78;")
        vl.addWidget(msg)

        if not custom_msg:
            btn_row = QHBoxLayout()
            btn_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
            b1 = QPushButton(tr("Выбрать книги..."))
            b1.setObjectName("PrimaryBtn")
            b1.clicked.connect(self._pick_files)
            b2 = QPushButton(tr("Добавить папку для автоскана..."))
            b2.clicked.connect(self._open_watched_folders)
            btn_row.addWidget(b1)
            btn_row.addWidget(b2)
            vl.addLayout(btn_row)

        self.content_layout.addWidget(box, 1)

    def _pick_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, tr("Открыть книги"), "", get_file_dialog_filter())
        if files:
            self.import_paths_requested.emit(files)

    def _open_watched_folders(self) -> None:
        dlg = WatchedFoldersDialog(self.db, self)
        dlg.exec()
        if dlg.scan_requested:
            self.scan_folders_requested.emit()

    def _open_backup_dialog(self) -> None:
        dlg = BackupSyncDialog(self.db, self)
        dlg.exec()
        if dlg.restored:
            self.settings_restored.emit()
            self.refresh()

    def _open_merge_dialog(self) -> None:
        dlg = MergeDocumentsDialog(parent=self)
        if dlg.exec() and dlg.output_path:
            if dlg.chk_add_lib.isChecked():
                self.import_paths_requested.emit([dlg.output_path])

    def _open_convert_dialog(self, file_path: str = "") -> None:
        dlg = ConvertDocumentDialog(file_path, parent=self)
        if dlg.exec() and dlg.output_path:
            if dlg.chk_add_lib.isChecked():
                self.import_paths_requested.emit([dlg.output_path])

    def _create_collection(self) -> None:
        name, ok = QInputDialog.getText(self, tr("Новая коллекция"), tr("Введите название коллекции:"))
        if ok and name.strip():
            self.db.create_collection(name.strip())
            self._render_content()

    def _toggle_sidebar_manual(self) -> None:
        show = not self.sidebar.isVisible()
        self._sidebar_user_pinned = show
        self.sidebar.setVisible(show)

    def _update_responsive_sidebar(self) -> None:
        narrow = self.width() < 760
        self.btn_toggle_sidebar.setVisible(narrow)
        if narrow:
            if self._sidebar_user_pinned is not True:
                self.sidebar.setVisible(False)
        else:
            self._sidebar_user_pinned = None
            self.sidebar.setVisible(True)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_responsive_sidebar()
        if self.settings.library_view_mode == "grid" and self._all_books and self._active_section != "quotes":
            self._render_content()

    # Drag & drop books or folders directly onto the library
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.import_paths_requested.emit(paths)
