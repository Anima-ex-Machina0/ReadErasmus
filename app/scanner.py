"""Background folder scanner and file importer using QThread."""

from __future__ import annotations

import os
from pathlib import Path

from app.qt_compat.QtCore import QThread, Signal

from app.config import detect_book_format
from app.database import LibraryDB
from app.metadata_extractor import extract_book_metadata
from app.models import Book


class LibraryScannerThread(QThread):
    """Scans directories or individual files in the background without blocking UI."""

    progress = Signal(int, int, str)       # current, total, filename
    book_imported = Signal(object)         # Book
    finished_scan = Signal(int)            # total newly added or updated count

    def __init__(
        self,
        db: LibraryDB,
        paths: list[str | Path],
        recursive: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.paths = [Path(p) for p in paths]
        self.recursive = recursive
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def _collect_files(self) -> list[Path]:
        found: list[Path] = []
        seen: set[str] = set()
        for p in self.paths:
            if not p.exists():
                continue
            if p.is_file():
                if detect_book_format(p):
                    key = str(p.resolve()).lower()
                    if key not in seen:
                        seen.add(key)
                        found.append(p.resolve())
            elif p.is_dir():
                if self.recursive:
                    for root, dirs, files in os.walk(p):
                        # Skip hidden/system folders
                        dirs[:] = [
                            d for d in dirs
                            if not d.startswith(".") and d.lower() not in ("$recycle.bin", "system volume information")
                        ]
                        for fname in files:
                            fp = Path(root) / fname
                            if detect_book_format(fp):
                                key = str(fp.resolve()).lower()
                                if key not in seen:
                                    seen.add(key)
                                    found.append(fp.resolve())
                else:
                    for fp in p.iterdir():
                        if fp.is_file() and detect_book_format(fp):
                            key = str(fp.resolve()).lower()
                            if key not in seen:
                                seen.add(key)
                                found.append(fp.resolve())
        return found

    def run(self) -> None:
        files = self._collect_files()
        total = len(files)
        imported = 0

        existing_paths = {b.file_path.lower() for b in self.db.get_all_books()}

        for idx, fp in enumerate(files, start=1):
            if self._cancelled:
                break
            self.progress.emit(idx, total, fp.name)
            norm = str(fp.resolve()).lower()
            if norm in existing_paths:
                continue
            try:
                book = extract_book_metadata(fp)
                if book:
                    saved = self.db.upsert_book(book)
                    existing_paths.add(norm)
                    imported += 1
                    self.book_imported.emit(saved)
            except Exception:
                continue

        self.finished_scan.emit(imported)
