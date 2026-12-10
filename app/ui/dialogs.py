"""Dialogs for Book Details, Quotes, Watched Folders, Backup/Sync, and Shortcuts."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from app.qt_compat import QT_BACKEND
from app.qt_compat.QtCore import Qt
from app.qt_compat.QtGui import QFontDatabase, QPixmap
from app.qt_compat.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.config import (
    APP_ARCH,
    APP_AUTHOR,
    APP_LICENSE,
    APP_NAME,
    APP_VERSION,
    BACKUPS_DIR,
    DATA_DIR,
    IS_FROZEN,
    IS_PORTABLE,
    ensure_dirs,
    get_app_icon_path,
    get_resource_path,
)
from app.database import LibraryDB
from app.i18n import tr
from app.windows_integration import (
    get_association_groups,
    get_association_status,
    open_windows_default_apps_settings,
    register_file_associations,
    resolve_current_launch_command,
    unregister_file_associations,
)
from app.models import (
    Book,
    HIGHLIGHT_COLORS,
    STATUS_FINISHED,
    STATUS_READING,
    STATUS_TO_READ,
    STATUS_UNREAD,
    get_highlight_color_name,
    get_status_label,
)


def _fmt_size(num: int) -> str:
    size = float(num)
    b_unit = tr("Б")
    for unit in (b_unit, tr("КБ"), tr("МБ"), tr("ГБ")):
        if size < 1024.0:
            return f"{size:.1f} {unit}" if unit != b_unit else f"{int(size)} {unit}"
        size /= 1024.0
    return f"{size:.1f} {tr('ТБ')}"


class BookDetailsDialog(QDialog):
    """View and edit book metadata, reading status, favorite, and collections."""

    def __init__(self, db: LibraryDB, book: Book, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self.book = book
        self.setWindowTitle(tr("О книге — {title}", title=book.title))
        self.setMinimumWidth(560)

        root = QVBoxLayout(self)
        root.setSpacing(14)

        top = QHBoxLayout()
        top.setSpacing(16)

        # Cover preview
        cover_lbl = QLabel()
        cover_lbl.setFixedSize(120, 174)
        cover_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cover_lbl.setStyleSheet("border-radius: 8px; background: rgba(128,128,128,0.12);")
        if book.cover_path and Path(book.cover_path).exists():
            pm = QPixmap(book.cover_path).scaled(
                120, 174, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            cover_lbl.setPixmap(pm)
        top.addWidget(cover_lbl, 0, Qt.AlignmentFlag.AlignTop)

        form = QFormLayout()
        form.setSpacing(8)
        self.title_edit = QLineEdit(book.title)
        self.author_edit = QLineEdit(book.author)

        series_row = QHBoxLayout()
        self.series_edit = QLineEdit(book.series)
        self.series_edit.setPlaceholderText(tr("Название серии"))
        self.series_idx_edit = QLineEdit(book.series_index)
        self.series_idx_edit.setPlaceholderText(tr("№"))
        self.series_idx_edit.setFixedWidth(64)
        series_row.addWidget(self.series_edit, 1)
        series_row.addWidget(self.series_idx_edit)

        self.status_combo = QComboBox()
        for key in (STATUS_UNREAD, STATUS_READING, STATUS_TO_READ, STATUS_FINISHED):
            self.status_combo.addItem(get_status_label(key), key)
        idx = self.status_combo.findData(book.status)
        if idx >= 0:
            self.status_combo.setCurrentIndex(idx)

        self.fav_check = QCheckBox(tr("В избранном ★"))
        self.fav_check.setChecked(book.is_favorite)

        form.addRow(tr("Название:"), self.title_edit)
        form.addRow(tr("Автор:"), self.author_edit)
        form.addRow(tr("Серия:"), series_row)
        form.addRow(tr("Полка:"), self.status_combo)
        form.addRow("", self.fav_check)
        top.addLayout(form, 1)
        root.addLayout(top)

        # Collections selector
        col_header = QHBoxLayout()
        col_header.addWidget(QLabel(tr("Коллекции:")))
        add_col_btn = QPushButton(tr("+ Новая коллекция"))
        add_col_btn.clicked.connect(self._add_collection)
        col_header.addStretch()
        col_header.addWidget(add_col_btn)
        root.addLayout(col_header)

        self.collections_list = QListWidget()
        self.collections_list.setMaximumHeight(110)
        self._populate_collections()
        root.addWidget(self.collections_list)

        # Description
        root.addWidget(QLabel(tr("Аннотация:")))
        self.desc_edit = QTextEdit()
        self.desc_edit.setPlainText(book.description)
        self.desc_edit.setMaximumHeight(95)
        root.addWidget(self.desc_edit)

        # File info strip
        info_row = QHBoxLayout()
        info_lbl = QLabel(
            tr(
                "Формат: <b>{fmt}</b> · Размер: <b>{size}</b> · Прогресс: <b>{pct}%</b>",
                fmt=book.format,
                size=_fmt_size(book.file_size),
                pct=book.progress_percent,
            )
        )
        info_lbl.setStyleSheet("opacity: 0.85;")
        open_dir_btn = QPushButton(tr("Показать в папке"))
        open_dir_btn.clicked.connect(self._open_in_explorer)
        info_row.addWidget(info_lbl, 1)
        info_row.addWidget(open_dir_btn)
        root.addLayout(info_row)

        path_lbl = QLabel(book.file_path)
        path_lbl.setWordWrap(True)
        path_lbl.setStyleSheet("font-size: 11px; opacity: 0.65;")
        root.addWidget(path_lbl)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr("Сохранить"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Отмена"))
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _populate_collections(self) -> None:
        self.collections_list.clear()
        assigned = set(self.book.collections)
        for col in self.db.get_collections():
            item = QListWidgetItem(col.name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if col.name in assigned else Qt.CheckState.Unchecked)
            self.collections_list.addItem(item)

    def _add_collection(self) -> None:
        name, ok = QInputDialog.getText(self, tr("Новая коллекция"), tr("Название коллекции:"))
        if ok and name.strip():
            self.db.create_collection(name.strip())
            self.book.collections.append(name.strip())
            self._populate_collections()

    def _open_in_explorer(self) -> None:
        p = Path(self.book.file_path)
        if p.exists():
            os.startfile(str(p.parent))

    def _save(self) -> None:
        title = self.title_edit.text().strip() or self.book.title
        self.db.update_book_metadata(
            book_id=self.book.id,
            title=title,
            author=self.author_edit.text().strip(),
            series=self.series_edit.text().strip(),
            series_index=self.series_idx_edit.text().strip(),
            description=self.desc_edit.toPlainText().strip(),
            status=str(self.status_combo.currentData()),
            is_favorite=self.fav_check.isChecked(),
        )
        selected_cols = []
        for i in range(self.collections_list.count()):
            it = self.collections_list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                selected_cols.append(it.text())
        self.db.set_book_collections(self.book.id, selected_cols)
        self.accept()


class QuoteEditDialog(QDialog):
    """Create or edit a quote note and highlight color."""

    def __init__(self, quote_text: str, note: str = "", color: str = "yellow", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Цитата и заметка"))
        self.setMinimumWidth(460)
        self.selected_color = color

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        lbl_q = QLabel(f"«{quote_text[:450]}{'…' if len(quote_text) > 450 else ''}»")
        lbl_q.setWordWrap(True)
        lbl_q.setStyleSheet(
            "padding: 10px 12px; border-left: 3px solid #E59A2B; "
            "background: rgba(229,154,43,0.08); border-radius: 6px; font-style: italic;"
        )
        layout.addWidget(lbl_q)

        # Color picker strip
        color_row = QHBoxLayout()
        color_row.addWidget(QLabel(tr("Цвет маркера:")))
        self._color_buttons: dict[str, QPushButton] = {}
        for cid, cinfo in HIGHLIGHT_COLORS.items():
            btn = QPushButton("")
            btn.setFixedSize(26, 26)
            btn.setToolTip(get_highlight_color_name(cid))
            btn.clicked.connect(lambda checked=False, c=cid: self._select_color(c))
            self._color_buttons[cid] = btn
            color_row.addWidget(btn)
        color_row.addStretch()
        layout.addLayout(color_row)
        self._refresh_color_buttons()

        layout.addWidget(QLabel(tr("Заметка (необязательно):")))
        self.note_edit = QTextEdit()
        self.note_edit.setPlainText(note)
        self.note_edit.setPlaceholderText(tr("Добавьте комментарий или мысль к цитате..."))
        self.note_edit.setMaximumHeight(110)
        layout.addWidget(self.note_edit)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr("Сохранить"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Отмена"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _select_color(self, cid: str) -> None:
        self.selected_color = cid
        self._refresh_color_buttons()

    def _refresh_color_buttons(self) -> None:
        for cid, btn in self._color_buttons.items():
            hex_c = HIGHLIGHT_COLORS[cid]["hex"]
            border = "3px solid #FFFFFF" if cid == self.selected_color else "1px solid rgba(0,0,0,0.25)"
            btn.setStyleSheet(
                f"background-color: {hex_c}; border: {border}; border-radius: 13px; padding: 0;"
            )

    @property
    def note_text(self) -> str:
        return self.note_edit.toPlainText().strip()


class WatchedFoldersDialog(QDialog):
    """Manage folders that ReadErasmus automatically scans for books."""

    def __init__(self, db: LibraryDB, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self.scan_requested = False
        self.setWindowTitle(tr("Папки библиотеки (автосканирование)"))
        self.setMinimumSize(520, 360)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        desc = QLabel(
            tr(
                "Добавьте папки с книгами на вашем ПК — приложение автоматически найдёт все "
                "поддерживаемые форматы (FB2, EPUB, PDF, MOBI, DOCX, RTF, TXT, CBZ, CBR, DJVU)."
            )
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("opacity: 0.85;")
        layout.addWidget(desc)

        self.list_widget = QListWidget()
        self._reload()
        layout.addWidget(self.list_widget, 1)

        row = QHBoxLayout()
        add_btn = QPushButton(tr("+ Добавить папку"))
        add_btn.setObjectName("PrimaryBtn")
        add_btn.clicked.connect(self._add_folder)

        del_btn = QPushButton(tr("Удалить выбранную"))
        del_btn.clicked.connect(self._remove_selected)

        scan_btn = QPushButton(tr("Сканировать сейчас"))
        scan_btn.clicked.connect(self._scan_now)

        close_btn = QPushButton(tr("Закрыть"))
        close_btn.clicked.connect(self.accept)

        row.addWidget(add_btn)
        row.addWidget(del_btn)
        row.addStretch()
        row.addWidget(scan_btn)
        row.addWidget(close_btn)
        layout.addLayout(row)

    def _reload(self) -> None:
        self.list_widget.clear()
        for folder in self.db.get_watched_folders():
            self.list_widget.addItem(folder)

    def _add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("Выберите папку с книгами"))
        if folder:
            self.db.add_watched_folder(folder)
            self._reload()
            self.scan_requested = True

    def _remove_selected(self) -> None:
        item = self.list_widget.currentItem()
        if item:
            self.db.remove_watched_folder(item.text())
            self._reload()

    def _scan_now(self) -> None:
        self.scan_requested = True
        self.accept()


class BackupSyncDialog(QDialog):
    """Export / Import library progress, quotes, bookmarks, collections, and settings."""

    def __init__(self, db: LibraryDB, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self.restored = False
        self.setWindowTitle(tr("Синхронизация и резервное копирование"))
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)
        layout.setSpacing(14)

        info = QLabel(
            tr(
                "Вы можете сохранить весь прогресс чтения, цитаты, закладки, коллекции и настройки "
                "в единый файл резервной копии (JSON). Сохраните его в папку OneDrive, Google Диск "
                "или Яндекс.Диск для синхронизации между разными ПК."
            )
        )
        info.setWordWrap(True)
        info.setStyleSheet("opacity: 0.85;")
        layout.addWidget(info)

        btn_export = QPushButton(tr("Экспортировать резервную копию (.json)..."))
        btn_export.setObjectName("PrimaryBtn")
        btn_export.clicked.connect(self._export_backup)
        layout.addWidget(btn_export)

        btn_import = QPushButton(tr("Восстановить / объединить из копии (.json)..."))
        btn_import.clicked.connect(self._import_backup)
        layout.addWidget(btn_import)

        btn_quotes_md = QPushButton(tr("Экспортировать все цитаты в Markdown (.md)..."))
        btn_quotes_md.clicked.connect(self._export_quotes_md)
        layout.addWidget(btn_quotes_md)

        close_row = QHBoxLayout()
        close_row.addStretch()
        close_btn = QPushButton(tr("Закрыть"))
        close_btn.clicked.connect(self.accept)
        close_row.addWidget(close_btn)
        layout.addLayout(close_row)

    def _export_backup(self) -> None:
        ensure_dirs()
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M")
        default_path = str(BACKUPS_DIR / f"readerasmus_backup_{stamp}.json")
        path, _ = QFileDialog.getSaveFileName(
            self, tr("Сохранить резервную копию"), default_path, tr("JSON Backup (*.json)")
        )
        if not path:
            return
        stats = self.db.export_backup(path)
        QMessageBox.information(
            self,
            tr("Бэкап сохранён"),
            tr(
                "Резервная копия успешно сохранена:\n{path}\n\n"
                "Книг: {books} · Цитат: {quotes} · Закладок: {bookmarks}",
                path=path,
                books=stats["books"],
                quotes=stats["quotes"],
                bookmarks=stats["bookmarks"],
            ),
        )

    def _import_backup(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Выберите файл резервной копии"), str(BACKUPS_DIR), tr("JSON Backup (*.json)")
        )
        if not path:
            return
        try:
            stats = self.db.import_backup(path)
            self.restored = True
            QMessageBox.information(
                self,
                tr("Восстановление завершено"),
                tr(
                    "Обновлено книг: {books}\nДобавлено цитат: {quotes}\nДобавлено закладок: {bookmarks}",
                    books=stats["books"],
                    quotes=stats["quotes"],
                    bookmarks=stats["bookmarks"],
                ),
            )
        except Exception as exc:
            QMessageBox.critical(self, tr("Ошибка импорта"), tr("Не удалось прочитать бэкап:\n{err}", err=exc))

    def _export_quotes_md(self) -> None:
        quotes = self.db.get_quotes()
        if not quotes:
            QMessageBox.information(self, tr("Нет цитат"), tr("В библиотеке пока нет сохранённых цитат."))
            return
        path, _ = QFileDialog.getSaveFileName(
            self, tr("Экспорт цитат в Markdown"), str(BACKUPS_DIR / "quotes.md"), "Markdown (*.md)"
        )
        if not path:
            return

        by_book: dict[str, list] = {}
        for q in quotes:
            key = f"{q.book_title}" + (f" — {q.book_author}" if q.book_author else "")
            by_book.setdefault(key, []).append(q)

        lines = [f"# {tr('Цитаты и заметки — ReadErasmus')}\n"]
        for btitle, qlist in by_book.items():
            lines.append(f"\n## {btitle}\n")
            for q in qlist:
                lines.append(f"> {q.text}\n")
                meta = f"*{tr('Стр. {page}', page=q.page + 1)}*"
                if q.note:
                    meta += f" — **{tr('Заметка:')}** {q.note}"
                lines.append(f"{meta}\n")

        Path(path).write_text("\n".join(lines), encoding="utf-8")
        QMessageBox.information(
            self,
            tr("Готово"),
            tr("Экспортировано цитат: {count}\nФайл: {path}", count=len(quotes), path=path),
        )


class ShortcutsDialog(QDialog):
    """Display PC keyboard and mouse shortcuts."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Горячие клавиши и управление ПК"))
        self.setMinimumWidth(480)

        layout = QVBoxLayout(self)
        rows = [
            (tr("→ / Пробел / PgDn"), tr("Следующая страница (или разворот)")),
            (tr("← / Backspace / PgUp"), tr("Предыдущая страница")),
            ("Home / End", tr("В начало / в конец книги")),
            (tr("Колесо мыши"), tr("Листание страниц / прокрутка")),
            (tr("Ctrl + Колесо / Ctrl + (+ / -)"), tr("Размер шрифта или масштаб PDF")),
            (tr("ЛКМ + перетаскивание"), tr("Выделить текст (в т.ч. через несколько страниц) → Цитата / Маркер / Копировать")),
            ("Ctrl + C", tr("Копировать выделенный текст")),
            ("Ctrl + A", tr("Выделить весь текст текущей страницы")),
            (tr("ПКМ на странице"), tr("Контекстное меню копирования, выделения и OCR")),
            (tr("Клик по левому/правому краю"), tr("Перелистнуть страницу назад / вперёд (в постраничном режиме)")),
            ("Ctrl + F", tr("Поиск по тексту книги")),
            ("Ctrl + T", tr("Открыть/скрыть Оглавление")),
            ("Ctrl + B", tr("Поставить/убрать закладку на странице")),
            ("Ctrl + D", tr("Переключить двухстраничный разворот")),
            ("Ctrl + Shift + S", tr("Переключить многостраничный режим «Лента»")),
            ("F11", tr("Полноэкранный режим чтения")),
            ("Ctrl + O", tr("Открыть файл книги")),
            (tr("Ctrl + W / СКМ по вкладке"), tr("Закрыть текущую вкладку книги")),
            ("Drag & Drop", tr("Перетащите файлы или папки в окно для импорта")),
        ]
        table_rows = "".join(f"<tr><td class='k'>{k}</td><td>{v}</td></tr>" for k, v in rows)
        html = (
            "<style>"
            "table { width: 100%; border-collapse: collapse; }"
            "td { padding: 6px 8px; border-bottom: 1px solid rgba(128,128,128,0.2); }"
            ".k { font-weight: bold; color: #E59A2B; white-space: nowrap; }"
            "</style>"
            f"<table>{table_rows}</table>"
        )
        lbl = QLabel(html)
        lbl.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(lbl)

        btn = QPushButton(tr("Понятно"))
        btn.setObjectName("PrimaryBtn")
        btn.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(btn)
        layout.addLayout(row)


class WindowsDefaultsDialog(QDialog):
    """Configure ReadErasmus as Windows default reader & show runtime storage mode."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Программа по умолчанию в Windows"))
        self.setMinimumSize(580, 440)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        if not IS_FROZEN:
            mode_title = tr("Режим разработки (Python)")
        elif IS_PORTABLE:
            mode_title = tr("Портативный режим (данные хранятся рядом с .exe)")
        else:
            mode_title = tr("Установлена в Windows (нативный режим)")

        mode_box = QWidget()
        mode_box.setStyleSheet(
            "background: rgba(229,154,43,0.10); border: 1px solid rgba(229,154,43,0.35); border-radius: 8px;"
        )
        mvl = QVBoxLayout(mode_box)
        mvl.setContentsMargins(12, 8, 12, 8)
        mvl.setSpacing(3)
        lbl_mode = QLabel(f"<b>{tr('Режим работы:')}</b> {mode_title}")
        lbl_data = QLabel(tr("Папка библиотеки: {path}", path=DATA_DIR))
        lbl_data.setStyleSheet("font-size: 11.5px; opacity: 0.82;")
        lbl_data.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        mvl.addWidget(lbl_mode)
        mvl.addWidget(lbl_data)
        root.addWidget(mode_box)

        info = QLabel(
            tr(
                "Выберите форматы документов, которые будут открываться в ReadErasmus при двойном клике "
                "в Проводнике Windows:"
            )
        )
        info.setWordWrap(True)
        root.addWidget(info)

        self._group_checks: list[tuple[str, list[str], QCheckBox, QLabel]] = []
        for grp_id, label, exts in get_association_groups():
            row = QHBoxLayout()
            chk = QCheckBox(label)
            chk.setChecked(True)
            st_lbl = QLabel("")
            st_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(chk, 1)
            row.addWidget(st_lbl)
            root.addLayout(row)
            self._group_checks.append((grp_id, exts, chk, st_lbl))

        root.addSpacing(4)
        note = QLabel(
            tr(
                "Примечание: в Windows 10/11 уже занятые форматы (например PDF или DOCX) могут требовать "
                "подтверждения в системном разделе «Приложения по умолчанию»."
            )
        )
        note.setWordWrap(True)
        note.setStyleSheet("font-size: 11.5px; opacity: 0.72;")
        root.addWidget(note)
        root.addStretch()

        btns = QHBoxLayout()
        btn_apply = QPushButton(tr("Сделать программой по умолчанию"))
        btn_apply.setObjectName("PrimaryBtn")
        btn_apply.clicked.connect(self._on_apply)

        btn_win = QPushButton(tr("Открыть «Приложения по умолчанию» Windows"))
        btn_win.clicked.connect(open_windows_default_apps_settings)

        btn_unreg = QPushButton(tr("Снять ассоциации"))
        btn_unreg.clicked.connect(self._on_unregister)

        btn_close = QPushButton(tr("Закрыть"))
        btn_close.clicked.connect(self.accept)

        btns.addWidget(btn_apply)
        btns.addWidget(btn_win)
        btns.addWidget(btn_unreg)
        btns.addStretch()
        btns.addWidget(btn_close)
        root.addLayout(btns)

        self._refresh_status()

    def _refresh_status(self) -> None:
        all_exts = [ext for _g, exts, _c, _l in self._group_checks for ext in exts]
        status_map = get_association_status(all_exts)
        for _grp_id, exts, _chk, st_lbl in self._group_checks:
            states = [status_map.get(e, {}) for e in exts]
            if all(s.get("is_default") for s in states):
                st_lbl.setText(tr("✓ По умолчанию"))
                st_lbl.setStyleSheet("font-size: 11.5px; color: #34D399; font-weight: 600;")
            elif any(s.get("registered") for s in states):
                st_lbl.setText(tr("• Зарегистрировано (подтвердите в Windows)"))
                st_lbl.setStyleSheet("font-size: 11.5px; color: #E59A2B;")
            else:
                st_lbl.setText(tr("Не назначено"))
                st_lbl.setStyleSheet("font-size: 11.5px; opacity: 0.65;")

    def _on_apply(self) -> None:
        selected: list[str] = []
        for _g, exts, chk, _l in self._group_checks:
            if chk.isChecked():
                selected.extend(exts)
        if not selected:
            QMessageBox.information(self, tr("Форматы не выбраны"), tr("Отметьте хотя бы одну группу форматов."))
            return

        exe_path, cmd = resolve_current_launch_command()
        icon_p = get_app_icon_path()
        res = register_file_associations(
            exe_path=exe_path,
            extensions=selected,
            icon_path=icon_p if icon_p.exists() else None,
            launch_command=cmd,
            notify_shell=True,
        )
        self._refresh_status()

        imm = res.get("immediate_defaults", [])
        need_win = res.get("needs_windows_confirm", [])
        msg_lines = [tr("Зарегистрировано форматов: {count}.", count=res.get("registered", 0))]
        if imm:
            msg_lines.append(tr("Назначены сразу по умолчанию: {exts}", exts=", ".join(imm)))
        if need_win:
            msg_lines.append(
                tr("Требуют подтверждения в Windows (т.к. уже заняты другой программой): {exts}", exts=", ".join(need_win))
            )
            msg_lines.append("\n" + tr("Открыть системные настройки «Приложения по умолчанию» для ReadErasmus?"))
            ans = QMessageBox.question(
                self,
                tr("Ассоциации файлов обновлены"),
                "\n".join(msg_lines),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                open_windows_default_apps_settings()
        else:
            QMessageBox.information(self, tr("Готово"), "\n".join(msg_lines))

    def _on_unregister(self) -> None:
        unregister_file_associations(notify_shell=True)
        self._refresh_status()
        QMessageBox.information(self, tr("Готово"), tr("Ассоциации файлов ReadErasmus удалены из реестра Windows."))


class AboutDialog(QDialog):
    """Dialog showing application version, GNU GPL v3.0 license, and third-party notices."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("О программе {app}", app=APP_NAME))
        self.setMinimumSize(620, 500)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(12)

        logo_path = get_resource_path("app", "assets", "readerasmus.png")
        if logo_path.is_file():
            pix = QPixmap(str(logo_path))
            if not pix.isNull():
                logo_lbl = QLabel()
                logo_lbl.setPixmap(
                    pix.scaled(
                        48,
                        48,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                header.addWidget(logo_lbl, 0, Qt.AlignmentFlag.AlignTop)

        meta_col = QVBoxLayout()
        meta_col.setSpacing(3)

        title_lbl = QLabel(f"{APP_NAME} {APP_VERSION} ({APP_ARCH} · {QT_BACKEND})")
        title_lbl.setStyleSheet("font-size: 18px; font-weight: 700;")
        meta_col.addWidget(title_lbl)

        sub_lbl = QLabel(tr("Настольная читалка книг, OCR-студия и библиотека"))
        sub_lbl.setWordWrap(True)
        sub_lbl.setStyleSheet("font-size: 12.5px; opacity: 0.85;")
        meta_col.addWidget(sub_lbl)

        copy_lbl = QLabel(
            tr("© 2026 {author} · Лицензия GNU GPL v3.0 ({spdx})", author=APP_AUTHOR, spdx=APP_LICENSE)
        )
        copy_lbl.setWordWrap(True)
        copy_lbl.setStyleSheet("font-size: 12px; opacity: 0.78;")
        meta_col.addWidget(copy_lbl)

        header.addLayout(meta_col, 1)
        layout.addLayout(header)

        tabs = QTabWidget()

        about_tab = self._make_readonly_view(
            "\n\n".join(
                [
                    tr(
                        "ReadErasmus — открытая настольная программа для чтения документов, "
                        "управления локальной библиотекой и автономного OCR-распознавания сканов."
                    ),
                    tr(
                        "Поддерживаемые форматы: FB2, EPUB, PDF, DJVU, MOBI, DOCX, RTF, TXT, CBZ, CBR. "
                        "Включает встроенный редактор страниц, экспорт в DjVu, цитаты и закладки, "
                        "резервное копирование и 15 языков интерфейса с поддержкой RTL."
                    ),
                    tr(
                        "Эта программа распространяется в надежде, что она будет полезной, "
                        "но БЕЗО ВСЯКИХ ГАРАНТИЙ; даже без подразумеваемой гарантии ТОВАРНОГО ВИДА "
                        "или ПРИГОДНОСТИ ДЛЯ ОПРЕДЕЛЁННЫХ ЦЕЛЕЙ. Подробнее см. текст GNU GPL v3.0."
                    ),
                ]
            ),
            monospace=False,
        )
        tabs.addTab(about_tab, tr("О программе"))

        license_tab = self._make_readonly_view(
            self._read_bundled_text("LICENSE", tr("Файл лицензии LICENSE не найден.")),
            monospace=True,
        )
        tabs.addTab(license_tab, tr("Лицензия GPL-3.0"))

        notices_tab = self._make_readonly_view(
            self._read_bundled_text("THIRD_PARTY_NOTICES.md", tr("Файл THIRD_PARTY_NOTICES.md не найден.")),
            monospace=True,
        )
        tabs.addTab(notices_tab, tr("Сторонние компоненты"))

        layout.addWidget(tabs, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_close = QPushButton(tr("Закрыть"))
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)
        layout.addLayout(btn_row)

    @staticmethod
    def _make_readonly_view(text: str, *, monospace: bool) -> QTextEdit:
        view = QTextEdit()
        view.setReadOnly(True)
        view.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        if monospace:
            view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        view.setPlainText(text)
        return view

    @staticmethod
    def _read_bundled_text(filename: str, fallback: str) -> str:
        path = get_resource_path(filename)
        if path.is_file():
            try:
                return path.read_text(encoding="utf-8")
            except OSError:
                pass
        return fallback
