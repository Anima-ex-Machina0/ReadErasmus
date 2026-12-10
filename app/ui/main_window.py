"""Main Window with Multi-Book Tabs, Session Restore, Global Shortcuts, and Auto-Scan."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QSpinBox,
    QTabBar,
    QTabWidget,
    QTextEdit,
)

from app.config import APP_EXEC_DIR, APP_NAME, detect_book_format, get_app_icon_path, get_file_dialog_filter
from app.database import LibraryDB
from app.i18n import get_language, init_app_language, tr
from app.metadata_extractor import extract_book_metadata
from app.models import ReaderSettings
from app.scanner import LibraryScannerThread
from app.ui.editor_dialogs import OcrDigitizeDialog
from app.ui.i18n_qt import apply_qt_locale
from app.ui.icons import make_icon
from app.ui.library_view import LibraryView
from app.ui.reader_tab import ReaderTab
from app.ui.styles import get_app_stylesheet


class MiddleClickTabBar(QTabBar):
    """TabBar that allows middle-clicking any book tab (>0) to close it."""

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton:
            idx = self.tabAt(event.position().toPoint())
            if idx > 0:
                self.tabCloseRequested.emit(idx)
                return
        super().mouseReleaseEvent(event)


class MainWindow(QMainWindow):
    """Multi-tab ReadErasmus main window."""

    def __init__(self, initial_files: list[str] | None = None, db: LibraryDB | None = None) -> None:
        super().__init__()
        self.db = db or LibraryDB()
        self.settings: ReaderSettings = self.db.load_settings()
        init_app_language(self.settings.ui_language, exec_dir=APP_EXEC_DIR)
        apply_qt_locale(QApplication.instance())
        self._scanner: LibraryScannerThread | None = None
        self._reader_tabs: dict[int, ReaderTab] = {}  # book_id -> ReaderTab
        self._is_fullscreen: bool = False

        self.setWindowTitle(APP_NAME)
        icon_p = get_app_icon_path()
        if icon_p.exists():
            self.setWindowIcon(QIcon(str(icon_p)))
        self.resize(1320, 860)
        self.setMinimumSize(460, 420)
        self.setAcceptDrops(True)

        self._apply_app_chrome_theme()
        self._build_ui()
        self._setup_shortcuts()

        # Restore previously open book tabs
        self._restore_open_tabs()

        # Handle files passed via CLI / drag onto exe
        if initial_files:
            self.import_paths(initial_files, auto_open_single=True)

        # Background auto-scan of watched folders on startup
        if self.db.get_watched_folders():
            self.scan_watched_folders()

    def _apply_app_chrome_theme(self) -> None:
        QApplication.instance().setStyleSheet(get_app_stylesheet(self.settings.app_dark_mode))

    def _build_ui(self) -> None:
        self.tabs = QTabWidget()
        self.tabs.setObjectName("MainTabs")
        self.tabs.setTabBar(MiddleClickTabBar())
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.tabs.tabCloseRequested.connect(self._close_tab)
        self.tabs.currentChanged.connect(self._on_tab_changed)

        # Tab 0: Pinned Library View
        self.library_view = self._create_library_view()
        self.tabs.addTab(self.library_view, make_icon("library", "#E59A2B", 16), tr("Библиотека"))
        self._pin_library_tab()

        self.setCentralWidget(self.tabs)

    def _create_library_view(self) -> LibraryView:
        lv = LibraryView(self.db, self.settings)
        lv.open_book_requested.connect(self.open_book)
        lv.import_paths_requested.connect(lambda paths: self.import_paths(paths, auto_open_single=True))
        lv.scan_folders_requested.connect(self.scan_watched_folders)
        lv.app_theme_toggled.connect(self._toggle_app_theme)
        lv.settings_restored.connect(self._on_settings_restored)
        lv.ocr_requested.connect(self.open_ocr_dialog)
        lv.language_changed.connect(self._change_language)
        return lv

    def _pin_library_tab(self) -> None:
        self.tabs.tabBar().setTabButton(0, QTabBar.ButtonPosition.RightSide, None)
        self.tabs.tabBar().setTabButton(0, QTabBar.ButtonPosition.LeftSide, None)

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+O"), self, self._open_file_dialog)
        QShortcut(QKeySequence("Ctrl+W"), self, self._close_current_tab)
        QShortcut(QKeySequence("Ctrl+S"), self, self._shortcut_save)
        QShortcut(QKeySequence("Ctrl+Z"), self, self._shortcut_undo)
        QShortcut(QKeySequence("Ctrl+Y"), self, self._shortcut_redo)
        QShortcut(QKeySequence("Ctrl+Shift+Z"), self, self._shortcut_redo)
        QShortcut(QKeySequence("Ctrl+F"), self, self._shortcut_search)
        QShortcut(QKeySequence("Ctrl+T"), self, self._shortcut_toc)
        QShortcut(QKeySequence("Ctrl+B"), self, self._shortcut_bookmark)
        QShortcut(QKeySequence("Ctrl+D"), self, self._shortcut_spread)
        QShortcut(QKeySequence("Ctrl+Shift+S"), self, self._shortcut_scroll_mode)
        QShortcut(QKeySequence("F11"), self, self.toggle_fullscreen)
        QShortcut(QKeySequence("Escape"), self, self._exit_fullscreen_or_clear)
        QShortcut(QKeySequence("Ctrl++"), self, lambda: self._shortcut_scale(1))
        QShortcut(QKeySequence("Ctrl+="), self, lambda: self._shortcut_scale(1))
        QShortcut(QKeySequence("Ctrl+-"), self, lambda: self._shortcut_scale(-1))
        QShortcut(QKeySequence("Ctrl+0"), self, self._shortcut_scale_reset)

    def _active_reader(self) -> ReaderTab | None:
        w = self.tabs.currentWidget()
        return w if isinstance(w, ReaderTab) else None

    def _is_text_input_focused(self) -> bool:
        fw = QApplication.focusWidget()
        return isinstance(fw, (QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox))

    def keyPressEvent(self, event) -> None:
        reader = self._active_reader()
        if reader and not self._is_text_input_focused():
            key = event.key()
            if reader.canvas.is_scroll_mode:
                step = max(200, int(reader.canvas.height() * 0.85))
                if key == Qt.Key.Key_Down:
                    reader.canvas.scroll_by(120)
                    event.accept()
                    return
                if key == Qt.Key.Key_Up:
                    reader.canvas.scroll_by(-120)
                    event.accept()
                    return
                if key in (Qt.Key.Key_PageDown, Qt.Key.Key_Space):
                    reader.canvas.scroll_by(step)
                    event.accept()
                    return
                if key in (Qt.Key.Key_PageUp, Qt.Key.Key_Backspace):
                    reader.canvas.scroll_by(-step)
                    event.accept()
                    return
                if key == Qt.Key.Key_Right:
                    reader.canvas.next_page()
                    event.accept()
                    return
                if key == Qt.Key.Key_Left:
                    reader.canvas.prev_page()
                    event.accept()
                    return
            else:
                if key in (Qt.Key.Key_Right, Qt.Key.Key_PageDown, Qt.Key.Key_Space, Qt.Key.Key_Down):
                    reader.canvas.next_page()
                    event.accept()
                    return
                if key in (Qt.Key.Key_Left, Qt.Key.Key_PageUp, Qt.Key.Key_Backspace, Qt.Key.Key_Up):
                    reader.canvas.prev_page()
                    event.accept()
                    return
            if key == Qt.Key.Key_Home:
                reader.canvas.go_to_page(0)
                event.accept()
                return
            if key == Qt.Key.Key_End:
                reader.canvas.go_to_page(max(0, reader.doc.page_count - 1))
                event.accept()
                return
        super().keyPressEvent(event)

    # ── Book Opening & Multi-Tab Management ───────────────────────────────────

    def _safe_file_exists(self, file_path: str) -> bool:
        try:
            return Path(file_path).exists()
        except OSError:
            return False

    def open_book(self, book_id: int, target_page: int = -1, initial_mode: str = "view") -> None:
        if book_id in self._reader_tabs:
            tab = self._reader_tabs[book_id]
            idx = self.tabs.indexOf(tab)
            if idx >= 0:
                self.tabs.setCurrentIndex(idx)
                if target_page >= 0:
                    tab.canvas.go_to_page(target_page)
                if initial_mode in ("view", "edit", "pages"):
                    tab.set_mode(initial_mode)
                return

        book = self.db.get_book(book_id)
        if not book:
            return
        if not self._safe_file_exists(book.file_path):
            QMessageBox.warning(
                self,
                tr("Файл не найден"),
                tr("Файл документа больше не существует по пути:\n{path}", path=book.file_path),
            )
            return

        try:
            tab = ReaderTab(self.db, book, self.settings, initial_page=target_page, initial_mode=initial_mode)
        except Exception as exc:
            QMessageBox.critical(
                self,
                tr("Ошибка открытия документа"),
                tr("Не удалось открыть «{title}»:\n{err}", title=book.title, err=exc),
            )
            return

        tab.progress_updated.connect(lambda _bid: None)
        tab.settings_updated.connect(lambda src=tab: self._sync_settings_to_other_tabs(src))
        tab.fullscreen_requested.connect(self.toggle_fullscreen)
        tab.open_new_file_requested.connect(lambda p: self.import_paths([p], auto_open_single=True))

        short_title = book.title[:26] + ("…" if len(book.title) > 26 else "")
        idx = self.tabs.addTab(tab, make_icon("book_open", "#E59A2B", 15), short_title)
        self.tabs.setTabToolTip(idx, f"{book.title}\n{book.author}")
        self.tabs.setCurrentIndex(idx)
        self._reader_tabs[book_id] = tab
        self._persist_open_tabs()
        tab.canvas.setFocus()

    def _close_tab(self, index: int) -> None:
        if index <= 0:
            return  # Library tab is pinned
        widget = self.tabs.widget(index)
        if isinstance(widget, ReaderTab):
            bid = widget.book.id
            widget.cleanup()
            self._reader_tabs.pop(bid, None)
        self.tabs.removeTab(index)
        if widget:
            widget.deleteLater()
        self._persist_open_tabs()
        self.library_view.refresh()

    def _close_current_tab(self) -> None:
        idx = self.tabs.currentIndex()
        if idx > 0:
            self._close_tab(idx)

    def _on_tab_changed(self, index: int) -> None:
        if index == 0:
            self.library_view.refresh()
        else:
            w = self.tabs.widget(index)
            if isinstance(w, ReaderTab):
                w.canvas.setFocus()

    def _persist_open_tabs(self) -> None:
        book_ids: list[int] = []
        for i in range(1, self.tabs.count()):
            w = self.tabs.widget(i)
            if isinstance(w, ReaderTab):
                book_ids.append(w.book.id)
        self.db.save_open_tabs(book_ids)

    def _restore_open_tabs(self) -> None:
        for bid in self.db.get_open_tabs():
            book = self.db.get_book(bid)
            if book and self._safe_file_exists(book.file_path):
                try:
                    tab = ReaderTab(self.db, book, self.settings, initial_page=-1)
                    tab.settings_updated.connect(lambda src=tab: self._sync_settings_to_other_tabs(src))
                    tab.fullscreen_requested.connect(self.toggle_fullscreen)
                    tab.open_new_file_requested.connect(lambda p: self.import_paths([p], auto_open_single=True))
                    short_title = book.title[:26] + ("…" if len(book.title) > 26 else "")
                    idx = self.tabs.addTab(tab, make_icon("book_open", "#E59A2B", 15), short_title)
                    self.tabs.setTabToolTip(idx, f"{book.title}\n{book.author}")
                    self._reader_tabs[bid] = tab
                except Exception:
                    continue
        # Start on Library tab by default so the user sees their shelves right away
        self.tabs.setCurrentIndex(0)

    def _sync_settings_to_other_tabs(self, source_tab: ReaderTab) -> None:
        for tab in self._reader_tabs.values():
            if tab is not source_tab:
                tab.apply_external_settings(self.settings)

    def _on_settings_restored(self) -> None:
        prev_lang = get_language()
        self.settings = self.db.load_settings()
        self._apply_app_chrome_theme()
        new_resolved = init_app_language(self.settings.ui_language, exec_dir=APP_EXEC_DIR)
        if new_resolved != prev_lang:
            self._apply_language(notify_unsaved=False)
            return
        for tab in self._reader_tabs.values():
            tab.apply_external_settings(self.settings)

    def _change_language(self, lang_setting: str) -> None:
        self.settings.ui_language = lang_setting
        self.db.save_settings(self.settings)
        self._apply_language(notify_unsaved=True)

    def _apply_language(self, notify_unsaved: bool = False) -> None:
        init_app_language(self.settings.ui_language, exec_dir=APP_EXEC_DIR)
        apply_qt_locale(QApplication.instance())

        cur_widget = self.tabs.currentWidget()
        active_book_id = cur_widget.book.id if isinstance(cur_widget, ReaderTab) else None
        view_state = self.library_view.get_view_state()

        # Rebuild Tab 0 (LibraryView) cleanly with fresh translations
        old_lv = self.library_view
        try:
            old_lv.disconnect()
        except Exception:
            pass
        self.tabs.blockSignals(True)
        try:
            self.tabs.removeTab(0)
            old_lv.deleteLater()
            self.library_view = self._create_library_view()
            self.library_view.restore_view_state(**view_state)
            self.tabs.insertTab(0, self.library_view, make_icon("library", "#E59A2B", 16), tr("Библиотека"))
            self._pin_library_tab()

            # Rebuild open ReaderTabs that have no unsaved edits
            unsaved_titles: list[str] = []
            snapshot: list[tuple[int, ReaderTab]] = []
            for idx in range(1, self.tabs.count()):
                w = self.tabs.widget(idx)
                if isinstance(w, ReaderTab):
                    snapshot.append((idx, w))

            for idx, tab in snapshot:
                if tab.has_unsaved_changes():
                    unsaved_titles.append(tab.book.title)
                    continue
                book = tab.book
                cur_page = tab.canvas.current_page
                cur_mode = tab._mode
                side_visible = tab.side_panel.isVisible()

                tab.cleanup()
                self._reader_tabs.pop(book.id, None)
                self.tabs.removeTab(idx)
                tab.deleteLater()

                try:
                    new_tab = ReaderTab(self.db, book, self.settings, initial_page=cur_page, initial_mode=cur_mode)
                except Exception:
                    continue
                new_tab.progress_updated.connect(lambda _bid: None)
                new_tab.settings_updated.connect(lambda src=new_tab: self._sync_settings_to_other_tabs(src))
                new_tab.fullscreen_requested.connect(self.toggle_fullscreen)
                new_tab.open_new_file_requested.connect(lambda p: self.import_paths([p], auto_open_single=True))
                if side_visible and not new_tab.side_panel.isVisible():
                    new_tab.toggle_side_panel()
                if self._is_fullscreen:
                    new_tab.set_fullscreen_chrome(True)

                short_title = book.title[:26] + ("…" if len(book.title) > 26 else "")
                self.tabs.insertTab(idx, new_tab, make_icon("book_open", "#E59A2B", 15), short_title)
                self.tabs.setTabToolTip(idx, f"{book.title}\n{book.author}")
                self._reader_tabs[book.id] = new_tab

            if active_book_id is not None and active_book_id in self._reader_tabs:
                self.tabs.setCurrentWidget(self._reader_tabs[active_book_id])
            else:
                self.tabs.setCurrentIndex(0)
        finally:
            self.tabs.blockSignals(False)

        if notify_unsaved and unsaved_titles:
            QMessageBox.information(
                self,
                tr("Язык интерфейса обновлён"),
                tr(
                    "Открытые вкладки с несохранёнными изменениями ({titles}) обновят язык после сохранения или повторного открытия.",
                    titles=", ".join(unsaved_titles),
                ),
            )

    # ── Importing & Background Scanning ───────────────────────────────────────

    def _open_file_dialog(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, tr("Открыть книги"), "", get_file_dialog_filter())
        if files:
            self.import_paths(files, auto_open_single=True)

    def import_paths(self, paths: list[str], auto_open_single: bool = False) -> None:
        # Fast path: single book file -> import immediately & open right away
        if auto_open_single and len(paths) == 1 and Path(paths[0]).is_file() and detect_book_format(paths[0]):
            existing = self.db.get_book_by_path(paths[0])
            if existing:
                self.open_book(existing.id)
                return
            book = extract_book_metadata(paths[0])
            if book:
                saved = self.db.upsert_book(book)
                self.library_view.refresh()
                self.open_book(saved.id)
                return

        self._start_scan(paths)

    def scan_watched_folders(self) -> None:
        folders = self.db.get_watched_folders()
        if folders:
            self._start_scan(folders)

    def _start_scan(self, paths: list[str]) -> None:
        if self._scanner and self._scanner.isRunning():
            self._scanner.cancel()
            self._scanner.wait(2000)

        self._scanner = LibraryScannerThread(self.db, paths, recursive=True, parent=self)
        self._scanner.progress.connect(
            lambda cur, tot, name: self.library_view.set_scan_status(tr("Сканирование {cur}/{tot}: {name}", cur=cur, tot=tot, name=name[:24]))
        )
        self._scanner.book_imported.connect(lambda _book: self.library_view.refresh())
        self._scanner.finished_scan.connect(self._on_scan_finished)
        self._scanner.start()

    def _on_scan_finished(self, count: int) -> None:
        self.library_view.set_scan_status("")
        self.library_view.refresh()

    # ── Theme & Fullscreen & Shortcuts ────────────────────────────────────────

    def open_ocr_dialog(self, file_path: str = "") -> None:
        total_pages = 0
        current_page = 0
        if file_path:
            resolved = Path(file_path).resolve()
            matched_tab = next(
                (t for t in self._reader_tabs.values() if Path(t.book.file_path).resolve() == resolved),
                None,
            )
            if matched_tab is not None:
                total_pages = matched_tab.doc.page_count
                current_page = matched_tab.canvas.current_page

        def commit_cb(tmp_path: Path, dst_path: Path) -> None:
            resolved_dst = dst_path.resolve()
            tab = next(
                (t for t in self._reader_tabs.values() if Path(t.book.file_path).resolve() == resolved_dst),
                None,
            )
            if tab is not None:
                tab.commit_inplace_file_replacement(tmp_path, dst_path)
            else:
                os.replace(str(tmp_path), str(dst_path))

        dlg = OcrDigitizeDialog(
            file_path=file_path,
            current_page=current_page,
            total_pages=total_pages,
            commit_inplace_cb=commit_cb,
            parent=self,
        )
        res = dlg.exec()
        if res and dlg.output_path and dlg.chk_add_lib.isChecked():
            self.import_paths([dlg.output_path], auto_open_single=True)
        self.library_view.refresh()

    def _toggle_app_theme(self) -> None:
        self.settings.app_dark_mode = not self.settings.app_dark_mode
        self.db.save_settings(self.settings)
        self._apply_app_chrome_theme()
        self.library_view.btn_theme_toggle.setIcon(
            make_icon("sun" if self.settings.app_dark_mode else "moon", "#9AA3B2", 17)
        )

    def toggle_fullscreen(self) -> None:
        self._is_fullscreen = not self._is_fullscreen
        if self._is_fullscreen:
            self.tabs.tabBar().hide()
            for tab in self._reader_tabs.values():
                tab.set_fullscreen_chrome(True)
            self.showFullScreen()
        else:
            self.tabs.tabBar().show()
            for tab in self._reader_tabs.values():
                tab.set_fullscreen_chrome(False)
            self.showNormal()

    def _exit_fullscreen_or_clear(self) -> None:
        if self._is_fullscreen:
            self.toggle_fullscreen()
        else:
            reader = self._active_reader()
            if reader:
                reader.settings_popover.hide()
                reader.btn_settings.setChecked(False)
                reader.canvas.clear_selection()

    def _shortcut_search(self) -> None:
        reader = self._active_reader()
        if reader:
            reader.open_search_panel()
        else:
            self.library_view.search_input.setFocus()

    def _shortcut_toc(self) -> None:
        reader = self._active_reader()
        if reader:
            reader.toggle_side_panel()

    def _shortcut_bookmark(self) -> None:
        reader = self._active_reader()
        if reader:
            reader.toggle_bookmark()

    def _shortcut_spread(self) -> None:
        reader = self._active_reader()
        if reader:
            reader.toggle_spread()

    def _shortcut_scroll_mode(self) -> None:
        reader = self._active_reader()
        if reader:
            reader.toggle_scroll_mode()

    def _shortcut_scale(self, delta: int) -> None:
        reader = self._active_reader()
        if reader:
            reader.adjust_scale(delta)

    def _shortcut_scale_reset(self) -> None:
        reader = self._active_reader()
        if reader:
            reader.reset_scale()

    def _shortcut_save(self) -> None:
        reader = self._active_reader()
        if reader and reader._mode in ("edit", "pages"):
            reader.save_current_mode(save_as=False)

    def _shortcut_undo(self) -> None:
        reader = self._active_reader()
        if reader and reader._mode == "edit" and not self._is_text_input_focused():
            reader.undo_edit()

    def _shortcut_redo(self) -> None:
        reader = self._active_reader()
        if reader and reader._mode == "edit" and not self._is_text_input_focused():
            reader.redo_edit()

    def handle_external_open(self, paths: list[str]) -> None:
        """Open file(s) forwarded by Explorer shell/IPC and bring existing window to front."""
        if paths:
            self.import_paths(paths, auto_open_single=True)
        self.setWindowState(
            (self.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive
        )
        self.show()
        self.raise_()
        self.activateWindow()

    # Global Drag & Drop anywhere on window
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.import_paths(paths, auto_open_single=True)

    def closeEvent(self, event) -> None:
        self._persist_open_tabs()
        if self._scanner and self._scanner.isRunning():
            self._scanner.cancel()
            self._scanner.wait(1500)
        for tab in list(self._reader_tabs.values()):
            tab.cleanup()
        super().closeEvent(event)
