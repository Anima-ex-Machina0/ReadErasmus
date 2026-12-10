"""Dialogs for Student Document Tools: TOC Editor, DJVU OCR Editor, Merge, and Converter."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pymupdf
from app.qt_compat.QtCore import Qt, QThread, Signal
from app.qt_compat.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config import detect_book_format, get_file_dialog_filter
from app.editor.converter import (
    convert_document_to_pdf,
    export_pages_to_images,
    merge_djvu_files,
    merge_documents_to_pdf,
)
from app.editor.djvu_editor import save_djvu_toc
from app.editor.ocr_engine import (
    extract_ocr_text_from_document,
    get_available_ocr_languages,
    get_available_windows_ocr_languages,
    get_ocr_engines,
    get_ocr_quality_presets,
    ocr_djvu_document,
    ocr_pdf_document,
    parse_page_range,
    save_extracted_text_to_docx,
    smart_fix_djvu_document,
    smart_fix_pdf_document,
)
from app.editor.pdf_editor import save_pdf_toc
from app.editor.smart_toc import generate_smart_toc
from app.engine.djvu_engine import DjVuDocument
from app.i18n import N_, tr
from app.models import TocItem


class TocEditorDialog(QDialog):
    """Edit Table of Contents (bookmarks) for PDF and DJVU documents."""

    def __init__(self, toc_items: list[TocItem], total_pages: int, parent=None, file_path: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Редактор оглавления"))
        self.setMinimumSize(600, 480)
        self.total_pages = max(1, total_pages)
        self._items: list[TocItem] = [TocItem(it.level, it.title, it.page) for it in toc_items]
        self._file_path = file_path.strip()
        self._doc_format = detect_book_format(self._file_path) if self._file_path else ""
        self._worker: _OcrWorkerThread | None = None

        root = QVBoxLayout(self)
        root.setSpacing(10)

        # Smart Auto-TOC row (when editing an existing PDF/DJVU file)
        self.auto_strategy_combo: QComboBox | None = None
        self.btn_auto_toc: QPushButton | None = None
        self.auto_pbar: QProgressBar | None = None
        self.lbl_auto_status: QLabel | None = None
        if self._file_path and self._doc_format in ("PDF", "DJVU"):
            auto_row = QHBoxLayout()
            auto_lbl = QLabel(tr("Умное оглавление:"))
            auto_lbl.setStyleSheet("font-weight: 600;")
            self.auto_strategy_combo = QComboBox()
            self.auto_strategy_combo.addItem(tr("Авто (печатное «Содержание» → заголовки)"), "auto")
            self.auto_strategy_combo.addItem(tr("Из печатного «Содержания / Оглавления»"), "printed_toc")
            self.auto_strategy_combo.addItem(tr("По заголовкам глав и разделов в тексте"), "headings")
            self.btn_auto_toc = QPushButton(tr("Автосоздание"))
            self.btn_auto_toc.setObjectName("PrimaryBtn")
            self.btn_auto_toc.clicked.connect(self._run_auto_toc)
            auto_row.addWidget(auto_lbl)
            auto_row.addWidget(self.auto_strategy_combo, 1)
            auto_row.addWidget(self.btn_auto_toc)
            root.addLayout(auto_row)

            self.auto_pbar = QProgressBar()
            self.auto_pbar.hide()
            self.lbl_auto_status = QLabel("")
            self.lbl_auto_status.setStyleSheet("font-size: 11.5px; color: #E59A2B;")
            self.lbl_auto_status.setWordWrap(True)
            self.lbl_auto_status.hide()
            root.addWidget(self.auto_pbar)
            root.addWidget(self.lbl_auto_status)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([tr("Название раздела"), tr("Уровень"), tr("Страница")])
        self.tree.setColumnWidth(0, 340)
        self.tree.setColumnWidth(1, 70)
        self.tree.currentItemChanged.connect(self._on_selected)
        root.addWidget(self.tree, 1)

        # Edit fields for selected row
        form = QHBoxLayout()
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText(tr("Название главы..."))
        self.level_spin = QSpinBox()
        self.level_spin.setRange(1, 3)
        self.level_spin.setPrefix(tr("Ур. "))
        self.page_spin = QSpinBox()
        self.page_spin.setRange(1, self.total_pages)
        self.page_spin.setPrefix(tr("Стр. "))

        btn_add = QPushButton(tr("+ Добавить"))
        btn_add.clicked.connect(self._add_item)
        btn_upd = QPushButton(tr("Обновить"))
        btn_upd.clicked.connect(self._update_selected)

        form.addWidget(self.title_edit, 1)
        form.addWidget(self.level_spin)
        form.addWidget(self.page_spin)
        form.addWidget(btn_add)
        form.addWidget(btn_upd)
        root.addLayout(form)

        # Order & delete row
        ops = QHBoxLayout()
        btn_up = QPushButton(tr("↑ Вверх"))
        btn_up.clicked.connect(lambda: self._move(-1))
        btn_dn = QPushButton(tr("↓ Вниз"))
        btn_dn.clicked.connect(lambda: self._move(1))
        btn_del = QPushButton(tr("Удалить"))
        btn_del.clicked.connect(self._delete_selected)
        ops.addWidget(btn_up)
        ops.addWidget(btn_dn)
        ops.addWidget(btn_del)
        ops.addStretch()
        root.addLayout(ops)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Save).setText(tr("Сохранить оглавление"))
        btns.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Отмена"))
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

        self._refresh_tree()

    def _refresh_tree(self, select_idx: int = -1) -> None:
        self.tree.clear()
        for idx, it in enumerate(self._items):
            prefix = "  " * max(0, it.level - 1)
            row = QTreeWidgetItem([f"{prefix}{it.title}", str(it.level), str(it.page + 1)])
            row.setData(0, Qt.ItemDataRole.UserRole, idx)
            self.tree.addTopLevelItem(row)
        if 0 <= select_idx < self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(select_idx))

    def _current_idx(self) -> int:
        it = self.tree.currentItem()
        return int(it.data(0, Qt.ItemDataRole.UserRole)) if it else -1

    def _on_selected(self, cur, _prev) -> None:
        if not cur:
            return
        idx = int(cur.data(0, Qt.ItemDataRole.UserRole))
        if 0 <= idx < len(self._items):
            item = self._items[idx]
            self.title_edit.setText(item.title)
            self.level_spin.setValue(item.level)
            self.page_spin.setValue(max(1, min(self.total_pages, item.page + 1)))

    def _add_item(self) -> None:
        title = self.title_edit.text().strip() or tr("Раздел {num}", num=len(self._items) + 1)
        self._items.append(TocItem(self.level_spin.value(), title, self.page_spin.value() - 1))
        self._refresh_tree(len(self._items) - 1)

    def _update_selected(self) -> None:
        idx = self._current_idx()
        if 0 <= idx < len(self._items):
            self._items[idx] = TocItem(
                self.level_spin.value(),
                self.title_edit.text().strip() or self._items[idx].title,
                self.page_spin.value() - 1,
            )
            self._refresh_tree(idx)

    def _move(self, delta: int) -> None:
        idx = self._current_idx()
        tgt = idx + delta
        if 0 <= idx < len(self._items) and 0 <= tgt < len(self._items):
            self._items[idx], self._items[tgt] = self._items[tgt], self._items[idx]
            self._refresh_tree(tgt)

    def _delete_selected(self) -> None:
        idx = self._current_idx()
        if 0 <= idx < len(self._items):
            self._items.pop(idx)
            self._refresh_tree(min(idx, len(self._items) - 1))

    @property
    def result_toc(self) -> list[TocItem]:
        return list(self._items)

    def _run_auto_toc(self) -> None:
        if not self._file_path or self.auto_strategy_combo is None or self.btn_auto_toc is None:
            return
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self.btn_auto_toc.setText(tr("Отмена..."))
            return

        strategy = str(self.auto_strategy_combo.currentData() or "auto")
        src = Path(self._file_path)
        self.auto_strategy_combo.setEnabled(False)
        self.btn_auto_toc.setText(tr("Стоп"))
        if self.auto_pbar is not None:
            self.auto_pbar.setRange(0, 0)
            self.auto_pbar.show()
        if self.lbl_auto_status is not None:
            self.lbl_auto_status.setText(tr("Анализ структуры книги..."))
            self.lbl_auto_status.show()

        def task(cb, cancel_ev):
            return generate_smart_toc(
                src,
                strategy=strategy,
                allow_ocr_fallback=True,
                lang="rus",
                progress_cb=cb,
                cancel_event=cancel_ev,
            )

        self._worker = _OcrWorkerThread(task, self)
        self._worker.progress.connect(self._on_auto_toc_prog)
        self._worker.done.connect(self._on_auto_toc_done)
        self._worker.cancelled.connect(self._on_auto_toc_cancelled)
        self._worker.failed.connect(self._on_auto_toc_fail)
        self._worker.start()

    def _on_auto_toc_prog(self, cur: int, tot: int, msg: str) -> None:
        if self.auto_pbar is not None:
            self.auto_pbar.setRange(0, max(1, tot))
            self.auto_pbar.setValue(cur)
        if self.lbl_auto_status is not None:
            self.lbl_auto_status.setText(msg)

    def _reset_auto_toc_controls(self) -> None:
        if self.auto_strategy_combo is not None:
            self.auto_strategy_combo.setEnabled(True)
        if self.btn_auto_toc is not None:
            self.btn_auto_toc.setText(tr("Автосоздание"))
        if self.auto_pbar is not None:
            self.auto_pbar.hide()

    def _on_auto_toc_done(self, res: object) -> None:
        self._reset_auto_toc_controls()
        items = getattr(res, "items", None) or []
        summary = getattr(res, "summary", "") or tr("Готово")
        if self.lbl_auto_status is not None:
            self.lbl_auto_status.setText(summary)
            self.lbl_auto_status.show()
        if not items:
            QMessageBox.information(self, tr("Умное оглавление"), summary)
            return

        if self._items:
            ans = QMessageBox.question(
                self,
                tr("Обновить оглавление"),
                tr("{summary}.\nЗаменить текущее оглавление ({count} разд.)?", summary=summary, count=len(self._items)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            )
            if ans == QMessageBox.StandardButton.Cancel:
                return
            if ans == QMessageBox.StandardButton.Yes:
                self._items = [TocItem(it.level, it.title, it.page) for it in items]
            else:
                self._items.extend(TocItem(it.level, it.title, it.page) for it in items)
        else:
            self._items = [TocItem(it.level, it.title, it.page) for it in items]

        self._refresh_tree(0)

    def _on_auto_toc_cancelled(self) -> None:
        self._reset_auto_toc_controls()
        if self.lbl_auto_status is not None:
            self.lbl_auto_status.setText(tr("Построение оглавления отменено"))

    def _on_auto_toc_fail(self, err: str) -> None:
        self._reset_auto_toc_controls()
        if self.lbl_auto_status is not None:
            self.lbl_auto_status.hide()
        QMessageBox.critical(self, tr("Ошибка умного оглавления"), err)

    def reject(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(5000)
        super().reject()

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(5000)
        super().closeEvent(event)


class DjvuOcrEditorDialog(QDialog):
    """Edit the hidden searchable/selectable OCR text layer of a DjVu page."""

    def __init__(self, page_num_1based: int, initial_text: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("OCR-текст страницы {page} (DJVU)", page=page_num_1based))
        self.setMinimumSize(540, 420)

        layout = QVBoxLayout(self)
        info = QLabel(
            tr(
                "Отредактируйте распознанный текстовый слой этой страницы. "
                "После сохранения по этому тексту заработают поиск (Ctrl+F), выделение и цитаты."
            )
        )
        info.setWordWrap(True)
        info.setStyleSheet("opacity: 0.85;")
        layout.addWidget(info)

        self.text_edit = QTextEdit()
        self.text_edit.setPlainText(initial_text)
        layout.addWidget(self.text_edit, 1)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Save).setText(tr("Сохранить в DJVU"))
        btns.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Отмена"))
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    @property
    def edited_text(self) -> str:
        return self.text_edit.toPlainText()


class _WorkerThread(QThread):
    progress = Signal(int, int, str)
    done = Signal(str)
    cancelled = Signal()
    failed = Signal(str)

    def __init__(self, fn, parent=None) -> None:
        super().__init__(parent)
        self._fn = fn
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        try:
            res = self._fn(lambda c, t, m: self.progress.emit(c, t, m), self.cancel_event)
            if self.cancel_event.is_set():
                self.cancelled.emit()
            else:
                self.done.emit(str(res or ""))
        except InterruptedError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(exc))


class MergeDocumentsDialog(QDialog):
    """Merge multiple PDF / DJVU / DOCX / FB2 / EPUB / Images into one PDF or DJVU."""

    def __init__(self, initial_paths: list[str] | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Объединить документы"))
        self.setMinimumSize(580, 460)
        self.output_path: str = ""
        self._worker: _WorkerThread | None = None

        root = QVBoxLayout(self)
        root.setSpacing(10)

        desc = QLabel(
            tr(
                "Добавьте файлы (PDF, DJVU, DOCX, FB2, EPUB, TXT, фото/сканы), выстройте нужный порядок "
                "и объедините их в один документ."
            )
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("opacity: 0.85;")
        root.addWidget(desc)

        self.list_widget = QListWidget()
        for p in initial_paths or []:
            self._add_path_item(p)
        root.addWidget(self.list_widget, 1)

        row_btns = QHBoxLayout()
        btn_add = QPushButton(tr("+ Добавить файлы..."))
        btn_add.clicked.connect(self._add_files)
        btn_up = QPushButton(tr("↑ Вверх"))
        btn_up.clicked.connect(lambda: self._move(-1))
        btn_dn = QPushButton(tr("↓ Вниз"))
        btn_dn.clicked.connect(lambda: self._move(1))
        btn_del = QPushButton(tr("Убрать"))
        btn_del.clicked.connect(self._remove_selected)
        for w in (btn_add, btn_up, btn_dn, btn_del):
            row_btns.addWidget(w)
        row_btns.addStretch()
        root.addLayout(row_btns)

        opts = QFormLayout()
        self.fmt_combo = QComboBox()
        self.fmt_combo.addItem(tr("Объединить в PDF (любые форматы)"), "pdf")
        self.fmt_combo.addItem(tr("Объединить в DJVU (только из файлов .djvu)"), "djvu")
        opts.addRow(tr("Итоговый формат:"), self.fmt_combo)

        self.chk_add_lib = QCheckBox(tr("Добавить готовый файл в библиотеку"))
        self.chk_add_lib.setChecked(True)
        opts.addRow("", self.chk_add_lib)
        root.addLayout(opts)

        self.pbar = QProgressBar()
        self.pbar.hide()
        self.lbl_prog = QLabel("")
        self.lbl_prog.hide()
        root.addWidget(self.pbar)
        root.addWidget(self.lbl_prog)

        bottom = QHBoxLayout()
        bottom.addStretch()
        self.btn_run = QPushButton(tr("Объединить..."))
        self.btn_run.setObjectName("PrimaryBtn")
        self.btn_run.clicked.connect(self._run_merge)
        self.btn_cancel = QPushButton(tr("Закрыть"))
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        bottom.addWidget(self.btn_run)
        bottom.addWidget(self.btn_cancel)
        root.addLayout(bottom)

    def _add_path_item(self, p: str) -> None:
        it = QListWidgetItem(f"{Path(p).name}  ({p})")
        it.setData(Qt.ItemDataRole.UserRole, p)
        self.list_widget.addItem(it)

    def _add_files(self) -> None:
        flt = (
            tr("Документы и изображения")
            + " (*.pdf *.djvu *.djv *.docx *.fb2 *.fb2.zip *.epub *.txt *.rtf *.png *.jpg *.jpeg);;"
            + get_file_dialog_filter()
        )
        files, _ = QFileDialog.getOpenFileNames(self, tr("Выберите файлы для объединения"), "", flt)
        for f in files:
            self._add_path_item(f)

    def _move(self, delta: int) -> None:
        r = self.list_widget.currentRow()
        tgt = r + delta
        if 0 <= r < self.list_widget.count() and 0 <= tgt < self.list_widget.count():
            it = self.list_widget.takeItem(r)
            self.list_widget.insertItem(tgt, it)
            self.list_widget.setCurrentRow(tgt)

    def _remove_selected(self) -> None:
        r = self.list_widget.currentRow()
        if r >= 0:
            self.list_widget.takeItem(r)

    def _run_merge(self) -> None:
        paths = [Path(self.list_widget.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(self.list_widget.count())]
        if len(paths) < 2:
            QMessageBox.information(self, tr("Мало файлов"), tr("Добавьте минимум два файла для объединения."))
            return
        mode = str(self.fmt_combo.currentData())
        if mode == "djvu" and any(p.suffix.lower() not in (".djvu", ".djv") for p in paths):
            QMessageBox.warning(self, tr("Формат DJVU"), tr("Для прямого объединения в DJVU все входные файлы должны быть в формате .djvu."))
            return

        ext = ".djvu" if mode == "djvu" else ".pdf"
        default_name = str(paths[0].with_stem(paths[0].stem + "_merged").with_suffix(ext))
        out, _ = QFileDialog.getSaveFileName(self, tr("Сохранить объединённый документ"), default_name, f"*{ext}")
        if not out:
            return

        self.btn_run.setEnabled(False)
        self.btn_cancel.setText(tr("Отменить"))
        self.pbar.setRange(0, len(paths))
        self.pbar.show()
        self.lbl_prog.show()

        def task(cb, cancel_ev):
            if mode == "djvu":
                merge_djvu_files(paths, Path(out), progress_cb=cb)
            else:
                merge_documents_to_pdf(paths, Path(out), progress_cb=cb, cancel_event=cancel_ev)
            return out

        self._worker = _WorkerThread(task, self)
        self._worker.progress.connect(self._on_prog)
        self._worker.done.connect(self._on_done)
        self._worker.cancelled.connect(self._on_cancelled)
        self._worker.failed.connect(self._on_fail)
        self._worker.start()

    def _on_prog(self, cur: int, tot: int, msg: str) -> None:
        self.pbar.setRange(0, max(1, tot))
        self.pbar.setValue(cur)
        self.lbl_prog.setText(msg)

    def _on_done(self, out: str) -> None:
        self.output_path = out
        self.accept()

    def _on_cancelled(self) -> None:
        self.btn_run.setEnabled(True)
        self.btn_cancel.setText(tr("Закрыть"))
        self.pbar.hide()
        self.lbl_prog.setText(tr("Отменено"))

    def _on_fail(self, err: str) -> None:
        self.btn_run.setEnabled(True)
        self.btn_cancel.setText(tr("Закрыть"))
        self.pbar.hide()
        self.lbl_prog.hide()
        QMessageBox.critical(self, tr("Ошибка объединения"), err)

    def _on_cancel_clicked(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self.btn_cancel.setText(tr("Отмена..."))
            self.lbl_prog.setText(tr("Остановка операции..."))
        else:
            self.reject()

    def reject(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(5000)
        super().reject()

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(5000)
        super().closeEvent(event)


class ConvertDocumentDialog(QDialog):
    """Convert DJVU / Books / DOCX / Images -> Searchable PDF or PNG images."""

    _QUALITY_PRESETS = [
        (N_("Низкое — 110 DPI (минимальный размер, быстрее всего)"), "preset", 110, 75,
         N_("Подходит для толстых книг (500–1500 стр.), если важнее скорость и небольшой размер файла.")),
        (N_("Среднее — 150 DPI (рекомендуется для учёбы и чтения)"), "preset", 150, 82,
         N_("Оптимальный баланс чёткости, скорости конвертации и размера PDF (подходит и для больших учебников).")),
        (N_("Высокое — 220 DPI (чёткие формулы, схемы и мелкий текст)"), "preset", 220, 88,
         N_("Высокая чёткость графиков, чертежей и мелких формул; для книг на 1000+ стр. конвертация займёт больше времени.")),
        (N_("Максимальное — 300 DPI (для печати, большой файл)"), "preset", 300, 92,
         N_("Типографское качество; итоговый PDF может весить в несколько раз больше исходного файла.")),
        (N_("Своё значение (DPI)..."), "custom", 180, 85,
         N_("Укажите точное разрешение вручную (рекомендуемый диапазон для учебников: 120–220 DPI).")),
    ]

    def __init__(self, initial_file: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Конвертер документов"))
        self.setMinimumWidth(560)
        self.output_path: str = ""
        self._worker: _WorkerThread | None = None

        root = QVBoxLayout(self)
        root.setSpacing(12)

        form = QFormLayout()
        src_row = QHBoxLayout()
        self.src_edit = QLineEdit(initial_file)
        self.src_edit.setPlaceholderText(tr("Выберите файл (DJVU, FB2, EPUB, DOCX, RTF, TXT, CBZ...)"))
        btn_browse = QPushButton(tr("Обзор..."))
        btn_browse.clicked.connect(self._browse_src)
        src_row.addWidget(self.src_edit, 1)
        src_row.addWidget(btn_browse)
        form.addRow(tr("Исходный файл:"), src_row)

        self.target_combo = QComboBox()
        self.target_combo.addItem(tr("PDF (с текстовым слоем OCR и оглавлением)"), "pdf")
        self.target_combo.addItem(tr("Изображения PNG (по страницам в папку)"), "png")
        form.addRow(tr("Конвертировать в:"), self.target_combo)

        quality_row = QHBoxLayout()
        self.quality_combo = QComboBox()
        for label, kind, dpi_val, jq, _hint in self._QUALITY_PRESETS:
            self.quality_combo.addItem(tr(label), (kind, dpi_val, jq))
        self.quality_combo.setCurrentIndex(1)  # Среднее — 150 DPI by default
        self.quality_combo.currentIndexChanged.connect(self._on_quality_changed)

        self.dpi_spin = QSpinBox()
        self.dpi_spin.setRange(72, 400)
        self.dpi_spin.setSingleStep(10)
        self.dpi_spin.setValue(180)
        self.dpi_spin.setSuffix(" DPI")
        self.dpi_spin.hide()

        quality_row.addWidget(self.quality_combo, 1)
        quality_row.addWidget(self.dpi_spin)
        form.addRow(tr("Качество рендера:"), quality_row)

        self.lbl_quality_hint = QLabel("")
        self.lbl_quality_hint.setWordWrap(True)
        self.lbl_quality_hint.setStyleSheet("font-size: 11.5px; opacity: 0.72;")
        form.addRow("", self.lbl_quality_hint)

        self.chk_add_lib = QCheckBox(tr("Добавить готовый PDF в библиотеку и открыть"))
        self.chk_add_lib.setChecked(True)
        form.addRow("", self.chk_add_lib)
        root.addLayout(form)

        self._on_quality_changed(self.quality_combo.currentIndex())

        self.pbar = QProgressBar()
        self.pbar.hide()
        self.lbl_prog = QLabel("")
        self.lbl_prog.hide()
        root.addWidget(self.pbar)
        root.addWidget(self.lbl_prog)

        bottom = QHBoxLayout()
        bottom.addStretch()
        self.btn_run = QPushButton(tr("Конвертировать..."))
        self.btn_run.setObjectName("PrimaryBtn")
        self.btn_run.clicked.connect(self._run_convert)
        self.btn_cancel = QPushButton(tr("Закрыть"))
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        bottom.addWidget(self.btn_run)
        bottom.addWidget(self.btn_cancel)
        root.addLayout(bottom)

    def _on_quality_changed(self, idx: int) -> None:
        data = self.quality_combo.currentData()
        if data:
            kind, _dpi, _jq = data
            self.dpi_spin.setVisible(kind == "custom")
        if 0 <= idx < len(self._QUALITY_PRESETS):
            self.lbl_quality_hint.setText(tr(self._QUALITY_PRESETS[idx][4]))

    def _selected_quality(self) -> tuple[int, int]:
        kind, dpi_val, jq = self.quality_combo.currentData()
        if kind == "custom":
            return self.dpi_spin.value(), 85
        return dpi_val, jq

    def _browse_src(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, tr("Выберите исходный документ"), "", get_file_dialog_filter())
        if path:
            self.src_edit.setText(path)

    def _run_convert(self) -> None:
        src = Path(self.src_edit.text().strip())
        if not src.is_file():
            QMessageBox.warning(self, tr("Файл не выбран"), tr("Укажите существующий исходный файл."))
            return

        mode = str(self.target_combo.currentData())
        dpi, jpeg_quality = self._selected_quality()

        if mode == "pdf":
            out, _ = QFileDialog.getSaveFileName(
                self, tr("Сохранить как PDF"), str(src.with_suffix(".pdf")), tr("PDF файлы (*.pdf)")
            )
            if not out:
                return

            def task(cb, cancel_ev):
                convert_document_to_pdf(
                    src, Path(out), dpi=dpi, jpeg_quality=jpeg_quality, progress_cb=cb, cancel_event=cancel_ev
                )
                return out
        else:
            out_dir = QFileDialog.getExistingDirectory(self, tr("Выберите папку для сохранения PNG"), str(src.parent))
            if not out_dir:
                return

            def task(cb, _cancel_ev):
                cb(1, 1, tr("Экспорт страниц в PNG..."))
                export_pages_to_images(src, Path(out_dir), fmt="png", dpi=dpi)
                return ""

        self.btn_run.setEnabled(False)
        self.btn_cancel.setText(tr("Отменить"))
        self.pbar.setRange(0, 0)
        self.pbar.show()
        self.lbl_prog.setText(tr("Подготовка..."))
        self.lbl_prog.show()

        self._worker = _WorkerThread(task, self)
        self._worker.progress.connect(self._on_prog)
        self._worker.done.connect(self._on_done)
        self._worker.cancelled.connect(self._on_cancelled)
        self._worker.failed.connect(self._on_fail)
        self._worker.start()

    def _on_prog(self, cur: int, tot: int, msg: str) -> None:
        self.pbar.setRange(0, max(1, tot))
        self.pbar.setValue(cur)
        self.lbl_prog.setText(msg)

    def _on_done(self, out: str) -> None:
        self.output_path = out
        if not out:
            QMessageBox.information(self, tr("Готово"), tr("Страницы успешно экспортированы в PNG."))
        self.accept()

    def _on_cancelled(self) -> None:
        self.btn_run.setEnabled(True)
        self.btn_cancel.setText(tr("Закрыть"))
        self.pbar.hide()
        self.lbl_prog.setText(tr("Конвертация отменена"))

    def _on_fail(self, err: str) -> None:
        self.btn_run.setEnabled(True)
        self.btn_cancel.setText(tr("Закрыть"))
        self.pbar.hide()
        self.lbl_prog.hide()
        QMessageBox.critical(self, tr("Ошибка конвертации"), err)

    def _on_cancel_clicked(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self.btn_cancel.setText(tr("Отмена..."))
            self.lbl_prog.setText(tr("Остановка конвертации..."))
        else:
            self.reject()

    def reject(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(5000)
        super().reject()

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(5000)
        super().closeEvent(event)


class _OcrWorkerThread(QThread):
    progress = Signal(int, int, str)
    done = Signal(object)
    cancelled = Signal()
    failed = Signal(str)

    def __init__(self, fn, parent=None) -> None:
        super().__init__(parent)
        self._fn = fn
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        try:
            res = self._fn(lambda c, t, m: self.progress.emit(c, t, m), self.cancel_event)
            if self.cancel_event.is_set():
                self.cancelled.emit()
            else:
                self.done.emit(res)
        except InterruptedError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(exc))


class OcrDigitizeDialog(QDialog):
    """Digitize scanned images in PDF or DJVU: embed searchable OCR layer or extract text."""

    def __init__(
        self,
        file_path: str = "",
        current_page: int = 0,
        total_pages: int = 0,
        commit_inplace_cb=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Оцифровка текста с изображения (OCR)"))
        self.setMinimumSize(580, 480)
        self._initial_from_reader = bool(file_path and total_pages > 0)
        self._file_path = file_path.strip()
        self._current_page = max(0, int(current_page))
        self._total_pages = max(0, int(total_pages))
        self._doc_format = detect_book_format(self._file_path) if self._file_path else ""
        self._commit_inplace_cb = commit_inplace_cb
        self._worker: _OcrWorkerThread | None = None
        self.output_path: str = ""
        self.saved_in_place: bool = False

        if self._file_path and self._total_pages <= 0:
            self._inspect_file(Path(self._file_path))

        root = QVBoxLayout(self)
        root.setSpacing(10)

        intro = QLabel(
            tr(
                "Распознавание текста (OCR) со сканов и изображений в файлах PDF и DJVU. "
                "Можно встроить невидимый текстовый слой для поиска (Ctrl+F) и выделения или извлечь готовый текст."
            )
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("opacity: 0.82;")
        root.addWidget(intro)

        form = QFormLayout()
        form.setSpacing(8)

        # File chooser (interactive when opened from Library, info label when opened from ReaderTab)
        if not self._initial_from_reader:
            file_row = QHBoxLayout()
            self.src_edit = QLineEdit(self._file_path)
            self.src_edit.setPlaceholderText(tr("Выберите файл PDF или DJVU..."))
            self.src_edit.editingFinished.connect(self._on_src_edited)
            self.btn_browse = QPushButton(tr("Обзор..."))
            self.btn_browse.clicked.connect(self._browse_file)
            file_row.addWidget(self.src_edit, 1)
            file_row.addWidget(self.btn_browse)
            form.addRow(tr("Документ:"), file_row)
            self.lbl_file_info = QLabel("")
            self.lbl_file_info.setStyleSheet("font-size: 11.5px; opacity: 0.72;")
            form.addRow("", self.lbl_file_info)
        else:
            self.src_edit = None
            p_name = Path(self._file_path).name
            self.lbl_file_info = QLabel(
                f"<b>{p_name}</b>  ({tr('{fmt}, {pages} стр.', fmt=self._doc_format, pages=self._total_pages)})"
            )
            form.addRow(tr("Документ:"), self.lbl_file_info)

        # Action mode
        self.action_combo = QComboBox()
        self.action_combo.addItem(tr("Встроить текстовый слой в файл (поиск Ctrl+F, выделение, цитаты)"), "embed")
        self.action_combo.addItem(tr("Умная очистка мусора и досканирование пропусков (существующий слой)"), "smart_fix")
        self.action_combo.addItem(tr("Извлечь распознанный текст (копировать / сохранить в TXT или DOCX)"), "extract")
        self.action_combo.currentIndexChanged.connect(self._sync_ui_state)
        form.addRow(tr("Действие:"), self.action_combo)

        # Page scope
        scope_col = QVBoxLayout()
        scope_col.setSpacing(6)
        self.scope_combo = QComboBox()
        self.scope_combo.currentIndexChanged.connect(self._on_scope_changed)
        self.range_edit = QLineEdit()
        self.range_edit.setPlaceholderText(tr("Например: 1-10, 15, 20-25"))
        self.range_edit.hide()
        scope_col.addWidget(self.scope_combo)
        scope_col.addWidget(self.range_edit)
        form.addRow(tr("Страницы:"), scope_col)

        # Language (Russian-only first & recommended)
        self.lang_combo = QComboBox()
        langs = get_available_ocr_languages()
        if langs:
            for code, label in langs:
                self.lang_combo.addItem(label, code)
        else:
            self.lang_combo.addItem(tr("Языковые модели не найдены"), "")
        form.addRow(tr("Язык текста:"), self.lang_combo)

        # OCR Engine
        self.engine_combo = QComboBox()
        has_win_ocr = bool(get_available_windows_ocr_languages())
        if has_win_ocr:
            for code, label in get_ocr_engines():
                self.engine_combo.addItem(label, code)
        else:
            self.engine_combo.addItem(tr("Авто — Tesseract 5 Best (офлайн-модель)"), "auto")
            self.engine_combo.addItem(tr("Tesseract 5 Best (офлайн-модель повышенной точности)"), "tesseract")
        form.addRow(tr("Движок OCR:"), self.engine_combo)

        # Quality preset
        self.quality_combo = QComboBox()
        self._ocr_presets = get_ocr_quality_presets()
        for label, dpi_val, _hint in self._ocr_presets:
            self.quality_combo.addItem(label, dpi_val)
        self.quality_combo.setCurrentIndex(1)  # 220 DPI default
        self.quality_combo.currentIndexChanged.connect(self._on_quality_changed)
        form.addRow(tr("Качество OCR:"), self.quality_combo)

        self.lbl_quality_hint = QLabel("")
        self.lbl_quality_hint.setWordWrap(True)
        self.lbl_quality_hint.setStyleSheet("font-size: 11.5px; opacity: 0.72;")
        form.addRow("", self.lbl_quality_hint)

        # Smart cleanup & rescue options (available in all modes)
        smart_box = QWidget()
        sml = QVBoxLayout(smart_box)
        sml.setContentsMargins(0, 2, 0, 2)
        sml.setSpacing(5)
        self.chk_smart_clean = QCheckBox(tr("Умная очистка текстового мусора (сохранять ББК, УДК, авторский знак)"))
        self.chk_smart_clean.setChecked(True)
        self.chk_smart_rescue = QCheckBox(tr("Умное досканирование пропущенных фрагментов текста"))
        self.chk_smart_rescue.setChecked(True)
        sml.addWidget(self.chk_smart_clean)
        sml.addWidget(self.chk_smart_rescue)
        form.addRow(tr("Умный анализ:"), smart_box)

        # Embed & Smart-Fix file-modification options
        self.embed_opts_box = QWidget()
        eol = QVBoxLayout(self.embed_opts_box)
        eol.setContentsMargins(0, 2, 0, 2)
        eol.setSpacing(5)
        self.chk_skip_existing = QCheckBox(tr("Пропускать страницы, на которых уже есть текстовый слой"))
        self.chk_skip_existing.toggled.connect(self._sync_ui_state)
        self.chk_replace_existing = QCheckBox(tr("Заменить существующий текстовый слой (для PDF)"))
        self.chk_auto_toc = QCheckBox(tr("После завершения автоматически построить оглавление"))
        self.chk_auto_toc.setChecked(False)
        self.chk_save_copy = QCheckBox(tr("Сохранить результат в новый файл (не изменять исходный)"))
        self.chk_save_copy.toggled.connect(self._sync_ui_state)
        self.chk_add_lib = QCheckBox(tr("Добавить новый файл в библиотеку и открыть"))
        self.chk_add_lib.setChecked(True)
        for w in (
            self.chk_skip_existing,
            self.chk_replace_existing,
            self.chk_auto_toc,
            self.chk_save_copy,
            self.chk_add_lib,
        ):
            eol.addWidget(w)
        form.addRow("", self.embed_opts_box)

        root.addLayout(form)

        # Progress bar
        self.pbar = QProgressBar()
        self.pbar.hide()
        self.lbl_prog = QLabel("")
        self.lbl_prog.hide()
        root.addWidget(self.pbar)
        root.addWidget(self.lbl_prog)

        # Extracted text result area (shown after extraction completes)
        self.extract_box = QWidget()
        exl = QVBoxLayout(self.extract_box)
        exl.setContentsMargins(0, 4, 0, 0)
        exl.setSpacing(6)
        self.lbl_extract_stats = QLabel("")
        self.lbl_extract_stats.setStyleSheet("font-size: 12px; color: #E59A2B; font-weight: 600;")
        exl.addWidget(self.lbl_extract_stats)
        self.txt_result = QTextEdit()
        self.txt_result.setMinimumHeight(170)
        exl.addWidget(self.txt_result, 1)
        ex_btns = QHBoxLayout()
        btn_copy = QPushButton(tr("Копировать всё"))
        btn_copy.clicked.connect(self._copy_extracted_text)
        btn_save_txt = QPushButton(tr("Сохранить в .txt"))
        btn_save_txt.clicked.connect(self._save_extracted_txt)
        btn_save_docx = QPushButton(tr("Сохранить в .docx"))
        btn_save_docx.clicked.connect(self._save_extracted_docx)
        ex_btns.addWidget(btn_copy)
        ex_btns.addWidget(btn_save_txt)
        ex_btns.addWidget(btn_save_docx)
        ex_btns.addStretch()
        exl.addLayout(ex_btns)
        self.extract_box.hide()
        root.addWidget(self.extract_box, 1)

        # Bottom action buttons
        bottom = QHBoxLayout()
        bottom.addStretch()
        self.btn_run = QPushButton(tr("Распознать"))
        self.btn_run.setObjectName("PrimaryBtn")
        self.btn_run.clicked.connect(self._run_ocr)
        self.btn_cancel = QPushButton(tr("Закрыть"))
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        bottom.addWidget(self.btn_run)
        bottom.addWidget(self.btn_cancel)
        root.addLayout(bottom)

        self._rebuild_scope_options()
        self._on_quality_changed(self.quality_combo.currentIndex())
        self._update_file_info_label()
        self._sync_ui_state()

    def _inspect_file(self, path: Path) -> None:
        if not path.is_file():
            self._total_pages = 0
            self._doc_format = ""
            return
        fmt = detect_book_format(path)
        self._doc_format = fmt
        if fmt == "PDF":
            try:
                doc = pymupdf.open(str(path))
                try:
                    self._total_pages = len(doc)
                finally:
                    doc.close()
            except Exception:
                self._total_pages = 0
        elif fmt == "DJVU":
            try:
                ddoc = DjVuDocument(path)
                try:
                    self._total_pages = ddoc.page_count
                finally:
                    ddoc.close()
            except Exception:
                self._total_pages = 0
        else:
            self._total_pages = 0

    def _update_file_info_label(self) -> None:
        if self._initial_from_reader or not self.lbl_file_info:
            return
        if self._file_path and self._doc_format in ("PDF", "DJVU") and self._total_pages > 0:
            self.lbl_file_info.setText(tr("Формат: {fmt}, страниц: {pages}", fmt=self._doc_format, pages=self._total_pages))
        elif self._file_path:
            self.lbl_file_info.setText(tr("Выберите корректный файл PDF или DJVU."))
        else:
            self.lbl_file_info.setText("")

    def _browse_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Выберите документ для OCR"), "", tr("Документы PDF и DJVU (*.pdf *.djvu *.djv)")
        )
        if path and self.src_edit is not None:
            self.src_edit.setText(path)
            self._apply_chosen_file(path)

    def _on_src_edited(self) -> None:
        if self.src_edit is not None:
            txt = self.src_edit.text().strip()
            if txt != self._file_path:
                self._apply_chosen_file(txt)

    def _apply_chosen_file(self, path_str: str) -> None:
        self._file_path = path_str.strip()
        if self._file_path:
            self._inspect_file(Path(self._file_path))
        else:
            self._total_pages = 0
            self._doc_format = ""
        self._update_file_info_label()
        self._rebuild_scope_options()
        self._sync_ui_state()

    def _rebuild_scope_options(self) -> None:
        prev = self.scope_combo.currentData()
        self.scope_combo.blockSignals(True)
        self.scope_combo.clear()
        total = max(1, self._total_pages) if self._total_pages > 0 else 0
        if self._initial_from_reader:
            self.scope_combo.addItem(tr("Текущая страница (стр. {page})", page=self._current_page + 1), "current")
            self.scope_combo.addItem(tr("Диапазон страниц..."), "range")
            self.scope_combo.addItem(tr("Весь документ ({pages} стр.)", pages=total), "all")
        else:
            all_lbl = tr("Весь документ ({pages} стр.)", pages=total) if total else tr("Весь документ")
            self.scope_combo.addItem(all_lbl, "all")
            self.scope_combo.addItem(tr("Диапазон страниц..."), "range")
            self.scope_combo.addItem(tr("Только первая страница (стр. 1)"), "first")
        if prev is not None:
            idx = self.scope_combo.findData(prev)
            if idx >= 0:
                self.scope_combo.setCurrentIndex(idx)
        self.scope_combo.blockSignals(False)
        self._on_scope_changed()

    def _on_scope_changed(self) -> None:
        scope = str(self.scope_combo.currentData() or "")
        self.range_edit.setVisible(scope == "range")
        # For a single page, default to forcing OCR even if page has partial text
        if scope in ("current", "first"):
            self.chk_skip_existing.setChecked(False)
        else:
            self.chk_skip_existing.setChecked(True)
        self._sync_ui_state()

    def _on_quality_changed(self, idx: int) -> None:
        if 0 <= idx < len(self._ocr_presets):
            self.lbl_quality_hint.setText(self._ocr_presets[idx][2])

    def _sync_ui_state(self) -> None:
        action = str(self.action_combo.currentData() or "embed")
        is_embed = action == "embed"
        is_smart_fix = action == "smart_fix"
        is_modify = is_embed or is_smart_fix
        self.embed_opts_box.setVisible(is_modify)
        if is_modify:
            is_pdf = self._doc_format == "PDF"
            self.chk_skip_existing.setVisible(is_embed)
            self.chk_skip_existing.setEnabled(is_embed)
            self.chk_replace_existing.setVisible(is_embed)
            skip_on = self.chk_skip_existing.isChecked()
            self.chk_replace_existing.setEnabled(is_embed and (not skip_on) and is_pdf)
            if not is_pdf or not is_embed:
                self.chk_replace_existing.setChecked(False)
            self.chk_auto_toc.setVisible(True)
            self.chk_add_lib.setEnabled(self.chk_save_copy.isChecked())
        self.btn_run.setEnabled(bool(self.lang_combo.currentData()))

    def _set_controls_busy(self, busy: bool) -> None:
        for w in (
            self.action_combo,
            self.scope_combo,
            self.range_edit,
            self.lang_combo,
            self.engine_combo,
            self.quality_combo,
            self.chk_smart_clean,
            self.chk_smart_rescue,
            self.chk_auto_toc,
            self.embed_opts_box,
        ):
            w.setEnabled(not busy)
        if self.src_edit is not None:
            self.src_edit.setEnabled(not busy)
            self.btn_browse.setEnabled(not busy)
        self.btn_run.setEnabled(not busy)
        self.btn_cancel.setText(tr("Отменить") if busy else tr("Закрыть"))

    def _resolve_target_pages(self) -> list[int]:
        if self._total_pages <= 0:
            raise ValueError(tr("Не удалось определить количество страниц документа."))
        scope = str(self.scope_combo.currentData() or "all")
        if scope == "current":
            return [max(0, min(self._total_pages - 1, self._current_page))]
        if scope == "first":
            return [0]
        if scope == "all":
            return list(range(self._total_pages))
        return parse_page_range(self.range_edit.text(), self._total_pages)

    def _run_ocr(self) -> None:
        if self.src_edit is not None and self.src_edit.text().strip() != self._file_path:
            self._apply_chosen_file(self.src_edit.text())

        src = Path(self._file_path) if self._file_path else None
        if src is None or not src.is_file() or self._doc_format not in ("PDF", "DJVU"):
            QMessageBox.warning(self, tr("Файл не выбран"), tr("Укажите существующий файл формата PDF или DJVU."))
            return

        lang = str(self.lang_combo.currentData() or "")
        if not lang:
            QMessageBox.critical(self, tr("Нет моделей OCR"), tr("В папке app/bin/tessdata отсутствуют файлы моделей."))
            return

        try:
            page_indices = self._resolve_target_pages()
        except ValueError as exc:
            QMessageBox.warning(self, tr("Страницы"), str(exc))
            return

        action = str(self.action_combo.currentData() or "embed")
        dpi = int(self.quality_combo.currentData() or 220)
        engine = str(self.engine_combo.currentData() or "auto")
        smart_clean = self.chk_smart_clean.isChecked()
        smart_rescue = self.chk_smart_rescue.isChecked()
        auto_toc = self.chk_auto_toc.isChecked()

        if action in ("embed", "smart_fix"):
            save_copy = self.chk_save_copy.isChecked()
            skip_existing = self.chk_skip_existing.isChecked() if action == "embed" else False
            replace_existing = (action == "embed") and self.chk_replace_existing.isChecked() and not skip_existing
            if save_copy:
                ext = src.suffix
                suffix = "_ocr" if action == "embed" else "_fixed"
                dst_str, _ = QFileDialog.getSaveFileName(
                    self,
                    tr("Сохранить оцифрованный документ как..."),
                    str(src.with_stem(src.stem + suffix)),
                    f"*{ext}",
                )
                if not dst_str:
                    return
                dst = Path(dst_str).resolve()
                defer_replace = False
            else:
                dst = src.resolve()
                defer_replace = True

            self.extract_box.hide()

            def task(cb, cancel_ev):
                if action == "smart_fix":
                    if self._doc_format == "PDF":
                        res = smart_fix_pdf_document(
                            src,
                            dst,
                            page_indices,
                            lang=lang,
                            dpi=dpi,
                            smart_clean=smart_clean,
                            smart_rescue=smart_rescue,
                            progress_cb=cb,
                            cancel_event=cancel_ev,
                            defer_replace=defer_replace,
                            engine=engine,
                        )
                    else:
                        res = smart_fix_djvu_document(
                            src,
                            dst,
                            page_indices,
                            lang=lang,
                            dpi=dpi,
                            smart_clean=smart_clean,
                            smart_rescue=smart_rescue,
                            progress_cb=cb,
                            cancel_event=cancel_ev,
                            defer_replace=defer_replace,
                            engine=engine,
                        )
                elif self._doc_format == "PDF":
                    res = ocr_pdf_document(
                        src,
                        dst,
                        page_indices,
                        lang=lang,
                        dpi=dpi,
                        skip_existing_text=skip_existing,
                        replace_existing_text=replace_existing,
                        progress_cb=cb,
                        cancel_event=cancel_ev,
                        defer_replace=defer_replace,
                        engine=engine,
                        smart_clean=smart_clean,
                        smart_rescue=smart_rescue,
                    )
                else:
                    res = ocr_djvu_document(
                        src,
                        dst,
                        page_indices,
                        lang=lang,
                        dpi=dpi,
                        skip_existing_text=skip_existing,
                        progress_cb=cb,
                        cancel_event=cancel_ev,
                        defer_replace=defer_replace,
                        engine=engine,
                        smart_clean=smart_clean,
                        smart_rescue=smart_rescue,
                    )

                if auto_toc:
                    toc_target = Path(res["temp_path"]) if res.get("temp_path") else Path(res["dst_path"])
                    toc_res = generate_smart_toc(
                        toc_target,
                        strategy="auto",
                        allow_ocr_fallback=False,
                        lang=lang,
                        progress_cb=cb,
                        cancel_event=cancel_ev,
                    )
                    if toc_res.items:
                        if self._doc_format == "PDF":
                            save_pdf_toc(toc_target, toc_target, toc_res.items)
                        else:
                            save_djvu_toc(toc_target, toc_target, toc_res.items)
                    res["auto_toc_count"] = len(toc_res.items)
                    res["auto_toc_summary"] = toc_res.summary

                res["mode"] = action
                res["save_copy"] = save_copy
                return res
        else:
            self.extract_box.hide()

            def task(cb, cancel_ev):
                ex_stats: dict = {}
                text, total_words = extract_ocr_text_from_document(
                    src,
                    page_indices,
                    lang=lang,
                    dpi=dpi,
                    progress_cb=cb,
                    cancel_event=cancel_ev,
                    engine=engine,
                    smart_clean=smart_clean,
                    smart_rescue=smart_rescue,
                    stats_out=ex_stats,
                )
                return {
                    "mode": "extract",
                    "text": text,
                    "total_words": total_words,
                    "pages_count": len(page_indices),
                    "removed_garbage": int(ex_stats.get("removed_garbage", 0)),
                    "protected_codes": int(ex_stats.get("protected_codes", 0)),
                    "rescued_words": int(ex_stats.get("rescued_words", 0)),
                }

        self._set_controls_busy(True)
        self.pbar.setRange(0, max(1, len(page_indices)))
        self.pbar.setValue(0)
        self.pbar.show()
        self.lbl_prog.setText(tr("Инициализация OCR..."))
        self.lbl_prog.show()

        self._worker = _OcrWorkerThread(task, self)
        self._worker.progress.connect(self._on_prog)
        self._worker.done.connect(self._on_done)
        self._worker.cancelled.connect(self._on_cancelled)
        self._worker.failed.connect(self._on_fail)
        self._worker.start()

    def _on_prog(self, cur: int, tot: int, msg: str) -> None:
        self.pbar.setRange(0, max(1, tot))
        self.pbar.setValue(cur)
        self.lbl_prog.setText(msg)

    def _on_done(self, res: object) -> None:
        self._set_controls_busy(False)
        data = res if isinstance(res, dict) else {}
        mode = data.get("mode")

        if mode == "extract":
            self.pbar.hide()
            self.lbl_prog.setText(tr("Распознавание завершено"))
            txt = str(data.get("text", ""))
            words_cnt = int(data.get("total_words", 0))
            pages_cnt = int(data.get("pages_count", 0))
            rem_g = int(data.get("removed_garbage", 0))
            prot_c = int(data.get("protected_codes", 0))
            resc_w = int(data.get("rescued_words", 0))
            self.lbl_extract_stats.setText(
                tr(
                    "Страниц: {pages} · Слов: {words} · Убрано мусора: {rem} · Шифры (ББК/А47): {prot} · Досканировано: {resc}",
                    pages=pages_cnt,
                    words=words_cnt,
                    rem=rem_g,
                    prot=prot_c,
                    resc=resc_w,
                )
            )
            self.txt_result.setPlainText(txt)
            self.extract_box.show()
            if not txt.strip():
                QMessageBox.information(
                    self,
                    tr("Текст не обнаружен"),
                    tr("На выбранных страницах не удалось распознать читаемый текст. Попробуйте увеличить качество до 300 DPI."),
                )
            return

        # Embed / Smart-Fix mode
        dst_path = Path(str(data.get("dst_path", self._file_path)))
        temp_path_str = str(data.get("temp_path", ""))
        save_copy = bool(data.get("save_copy", False))
        try:
            if temp_path_str:
                tmp_p = Path(temp_path_str)
                if self._commit_inplace_cb is not None:
                    self._commit_inplace_cb(tmp_p, dst_path)
                else:
                    os.replace(str(tmp_p), str(dst_path))
                self.saved_in_place = True
            elif save_copy:
                self.output_path = str(dst_path)
        except Exception as exc:
            self.pbar.hide()
            self.lbl_prog.hide()
            QMessageBox.critical(self, tr("Ошибка сохранения файла"), tr("Не удалось записать результат:\n{err}", err=exc))
            return

        self.pbar.hide()
        self.lbl_prog.setText(tr("Готово!"))
        proc = int(data.get("processed_pages", 0))
        skip = int(data.get("skipped_pages", 0))
        words = int(data.get("total_words", 0))
        rem_g = int(data.get("removed_garbage", 0))
        prot_c = int(data.get("protected_codes", 0))
        resc_w = int(data.get("rescued_words", 0))
        toc_cnt = int(data.get("auto_toc_count", 0))
        toc_sum = str(data.get("auto_toc_summary", ""))

        title = tr("Умная коррекция завершена") if mode == "smart_fix" else tr("Оцифровка завершена")
        lines = [
            f"{title}.",
            tr("Обработано страниц: {count}", count=proc),
        ]
        if mode == "embed":
            lines.append(tr("Пропущено (уже был текст): {count}", count=skip))
        else:
            lines.append(tr("Изменено страниц: {count}", count=int(data.get("modified_pages", 0))))
        lines.extend([
            tr("Слов в слое: {count}", count=words),
            tr(
                "Удалено мусора: {rem} · Сохранено шифров (ББК/А47): {prot} · Досканировано слов: {resc}",
                rem=rem_g,
                prot=prot_c,
                resc=resc_w,
            ),
        ])
        if "auto_toc_count" in data:
            lines.append(tr("Умное оглавление: {val}", val=toc_sum or tr("{count} разд.", count=toc_cnt)))
        lines.append(tr("Файл: {path}", path=dst_path))
        QMessageBox.information(self, title, "\n".join(lines))
        self.accept()

    def _on_cancelled(self) -> None:
        self._set_controls_busy(False)
        self._sync_ui_state()
        self.pbar.hide()
        self.lbl_prog.setText(tr("Распознавание отменено"))

    def _on_fail(self, err: str) -> None:
        self._set_controls_busy(False)
        self._sync_ui_state()
        self.pbar.hide()
        self.lbl_prog.hide()
        QMessageBox.critical(self, tr("Ошибка OCR"), err)

    def _copy_extracted_text(self) -> None:
        txt = self.txt_result.toPlainText()
        if txt:
            QApplication.clipboard().setText(txt)
            self.lbl_prog.setText(tr("Текст скопирован в буфер обмена"))
            self.lbl_prog.show()

    def _save_extracted_txt(self) -> None:
        txt = self.txt_result.toPlainText()
        if not txt.strip():
            return
        src = Path(self._file_path)
        out, _ = QFileDialog.getSaveFileName(
            self, tr("Сохранить текст в TXT"), str(src.with_suffix(".txt")), tr("Текстовые файлы (*.txt)")
        )
        if out:
            Path(out).write_text(txt, encoding="utf-8")
            QMessageBox.information(self, tr("Сохранено"), tr("Текст сохранён:\n{path}", path=out))

    def _save_extracted_docx(self) -> None:
        txt = self.txt_result.toPlainText()
        if not txt.strip():
            return
        src = Path(self._file_path)
        out, _ = QFileDialog.getSaveFileName(
            self, tr("Сохранить текст в DOCX"), str(src.with_suffix(".docx")), tr("Документы Word (*.docx)")
        )
        if out:
            save_extracted_text_to_docx(txt, Path(out), title=src.stem)
            QMessageBox.information(self, tr("Сохранено"), tr("Документ Word сохранён:\n{path}", path=out))

    def _on_cancel_clicked(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self.btn_cancel.setText(tr("Отмена..."))
            self.lbl_prog.setText(tr("Остановка распознавания..."))
        else:
            self.reject()

    def reject(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(5000)
        super().reject()

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(5000)
        super().closeEvent(event)
