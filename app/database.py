"""SQLite database layer for ReadErasmus + Backup/Restore sync."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import DB_PATH, ensure_dirs
from app.i18n import tr
from app.models import (
    Book,
    Bookmark,
    Collection,
    Quote,
    ReaderSettings,
    STATUS_FINISHED,
    STATUS_READING,
    STATUS_UNREAD,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class LibraryDB:
    """Thread-safe-per-call SQLite repository for the library and reading state."""

    def __init__(self, db_path: Path | None = None) -> None:
        ensure_dirs()
        self.db_path = db_path or DB_PATH
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS books (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_path TEXT UNIQUE NOT NULL,
                    file_hash TEXT DEFAULT '',
                    file_size INTEGER DEFAULT 0,
                    format TEXT NOT NULL,
                    title TEXT NOT NULL,
                    author TEXT DEFAULT '',
                    series TEXT DEFAULT '',
                    series_index TEXT DEFAULT '',
                    language TEXT DEFAULT '',
                    description TEXT DEFAULT '',
                    cover_path TEXT DEFAULT '',
                    status TEXT DEFAULT 'unread',
                    is_favorite INTEGER DEFAULT 0,
                    current_page INTEGER DEFAULT 0,
                    total_pages INTEGER DEFAULT 0,
                    progress REAL DEFAULT 0.0,
                    added_at TEXT NOT NULL,
                    last_opened_at TEXT DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_books_status ON books(status);
                CREATE INDEX IF NOT EXISTS idx_books_author ON books(author);
                CREATE INDEX IF NOT EXISTS idx_books_series ON books(series);
                CREATE INDEX IF NOT EXISTS idx_books_last_opened ON books(last_opened_at);

                CREATE TABLE IF NOT EXISTS quotes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                    page INTEGER NOT NULL,
                    progress REAL DEFAULT 0.0,
                    text TEXT NOT NULL,
                    note TEXT DEFAULT '',
                    color TEXT DEFAULT 'yellow',
                    rects_json TEXT DEFAULT '[]',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_quotes_book ON quotes(book_id);

                CREATE TABLE IF NOT EXISTS bookmarks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                    page INTEGER NOT NULL,
                    progress REAL DEFAULT 0.0,
                    title TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_bookmarks_book ON bookmarks(book_id);

                CREATE TABLE IF NOT EXISTS collections (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT UNIQUE NOT NULL,
                    color TEXT DEFAULT '#D97706'
                );

                CREATE TABLE IF NOT EXISTS book_collections (
                    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                    collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
                    PRIMARY KEY (book_id, collection_id)
                );

                CREATE TABLE IF NOT EXISTS watched_folders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT UNIQUE NOT NULL,
                    added_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS open_tabs (
                    position INTEGER PRIMARY KEY,
                    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE
                );
                """
            )

    # ── Books ─────────────────────────────────────────────────────────────────

    def _row_to_book(self, row: sqlite3.Row, collections_map: dict[int, list[str]] | None = None) -> Book:
        bid = int(row["id"])
        return Book(
            id=bid,
            file_path=row["file_path"],
            file_hash=row["file_hash"] or "",
            file_size=int(row["file_size"] or 0),
            format=row["format"],
            title=row["title"],
            author=row["author"] or "",
            series=row["series"] or "",
            series_index=row["series_index"] or "",
            language=row["language"] or "",
            description=row["description"] or "",
            cover_path=row["cover_path"] or "",
            status=row["status"] or STATUS_UNREAD,
            is_favorite=bool(row["is_favorite"]),
            current_page=int(row["current_page"] or 0),
            total_pages=int(row["total_pages"] or 0),
            progress=float(row["progress"] or 0.0),
            added_at=row["added_at"] or "",
            last_opened_at=row["last_opened_at"] or "",
            collections=(collections_map.get(bid, []) if collections_map else []),
        )

    def _fetch_collections_map(self, conn: sqlite3.Connection) -> dict[int, list[str]]:
        rows = conn.execute(
            """
            SELECT bc.book_id, c.name
            FROM book_collections bc
            JOIN collections c ON c.id = bc.collection_id
            ORDER BY c.name
            """
        ).fetchall()
        cmap: dict[int, list[str]] = {}
        for r in rows:
            cmap.setdefault(int(r["book_id"]), []).append(r["name"])
        return cmap

    def upsert_book(self, book: Book) -> Book:
        norm_path = str(Path(book.file_path).resolve())
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM books WHERE file_path = ?", (norm_path,)
            ).fetchone()
            if existing:
                bid = int(existing["id"])
                conn.execute(
                    """
                    UPDATE books
                    SET file_size = ?, cover_path = COALESCE(NULLIF(?, ''), cover_path)
                    WHERE id = ?
                    """,
                    (book.file_size, book.cover_path, bid),
                )
                row = conn.execute("SELECT * FROM books WHERE id = ?", (bid,)).fetchone()
                cmap = self._fetch_collections_map(conn)
                return self._row_to_book(row, cmap)

            now = _now_iso()
            cur = conn.execute(
                """
                INSERT INTO books (
                    file_path, file_hash, file_size, format, title, author,
                    series, series_index, language, description, cover_path,
                    status, is_favorite, current_page, total_pages, progress,
                    added_at, last_opened_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    norm_path,
                    book.file_hash,
                    book.file_size,
                    book.format,
                    book.title,
                    book.author,
                    book.series,
                    book.series_index,
                    book.language,
                    book.description,
                    book.cover_path,
                    book.status,
                    int(book.is_favorite),
                    book.current_page,
                    book.total_pages,
                    book.progress,
                    book.added_at or now,
                    book.last_opened_at,
                ),
            )
            bid = int(cur.lastrowid)
            row = conn.execute("SELECT * FROM books WHERE id = ?", (bid,)).fetchone()
            return self._row_to_book(row)

    def get_book(self, book_id: int) -> Book | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not row:
                return None
            cmap = self._fetch_collections_map(conn)
            return self._row_to_book(row, cmap)

    def get_book_by_path(self, file_path: str) -> Book | None:
        norm = str(Path(file_path).resolve())
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM books WHERE file_path = ?", (norm,)).fetchone()
            if not row:
                return None
            cmap = self._fetch_collections_map(conn)
            return self._row_to_book(row, cmap)

    def get_all_books(self) -> list[Book]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM books ORDER BY id DESC").fetchall()
            cmap = self._fetch_collections_map(conn)
            return [self._row_to_book(r, cmap) for r in rows]

    def update_book_metadata(
        self,
        book_id: int,
        title: str,
        author: str,
        series: str,
        series_index: str,
        description: str,
        status: str,
        is_favorite: bool,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE books
                SET title = ?, author = ?, series = ?, series_index = ?,
                    description = ?, status = ?, is_favorite = ?
                WHERE id = ?
                """,
                (title, author, series, series_index, description, status, int(is_favorite), book_id),
            )

    def update_reading_progress(
        self,
        book_id: int,
        current_page: int,
        total_pages: int,
        mark_opened: bool = True,
    ) -> None:
        progress = 0.0
        if total_pages > 1:
            progress = max(0.0, min(1.0, current_page / float(total_pages - 1)))
        elif total_pages == 1:
            progress = 1.0

        with self._connect() as conn:
            row = conn.execute("SELECT status FROM books WHERE id = ?", (book_id,)).fetchone()
            status = row["status"] if row else STATUS_UNREAD
            if total_pages > 0 and current_page >= total_pages - 1 and total_pages > 2:
                status = STATUS_FINISHED
            elif status in (STATUS_UNREAD, "to_read"):
                status = STATUS_READING

            if mark_opened:
                conn.execute(
                    """
                    UPDATE books
                    SET current_page = ?, total_pages = ?, progress = ?,
                        status = ?, last_opened_at = ?
                    WHERE id = ?
                    """,
                    (current_page, total_pages, progress, status, _now_iso(), book_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE books
                    SET current_page = ?, total_pages = ?, progress = ?, status = ?
                    WHERE id = ?
                    """,
                    (current_page, total_pages, progress, status, book_id),
                )

    def set_book_status(self, book_id: int, status: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE books SET status = ? WHERE id = ?", (status, book_id))

    def set_book_favorite(self, book_id: int, is_favorite: bool) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE books SET is_favorite = ? WHERE id = ?", (int(is_favorite), book_id))

    def refresh_book_file_stats(self, book_id: int, file_size: int, total_pages: int, cover_path: str = "") -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE books
                SET file_size = ?, total_pages = ?, cover_path = COALESCE(NULLIF(?, ''), cover_path)
                WHERE id = ?
                """,
                (file_size, total_pages, cover_path, book_id),
            )

    def delete_book(self, book_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM books WHERE id = ?", (book_id,))

    # ── Quotes ────────────────────────────────────────────────────────────────

    def add_quote(
        self,
        book_id: int,
        page: int,
        progress: float,
        text: str,
        note: str = "",
        color: str = "yellow",
        rects: list[list[float]] | None = None,
    ) -> Quote:
        now = _now_iso()
        rects_json = json.dumps(rects or [])
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO quotes (book_id, page, progress, text, note, color, rects_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (book_id, page, progress, text, note, color, rects_json, now),
            )
            qid = int(cur.lastrowid)
            row = conn.execute(
                """
                SELECT q.*, b.title AS book_title, b.author AS book_author
                FROM quotes q JOIN books b ON b.id = q.book_id
                WHERE q.id = ?
                """,
                (qid,),
            ).fetchone()
            return self._row_to_quote(row)

    def _row_to_quote(self, row: sqlite3.Row) -> Quote:
        return Quote(
            id=int(row["id"]),
            book_id=int(row["book_id"]),
            book_title=row["book_title"] or "",
            book_author=row["book_author"] or "",
            page=int(row["page"]),
            progress=float(row["progress"] or 0.0),
            text=row["text"],
            note=row["note"] or "",
            color=row["color"] or "yellow",
            rects_json=row["rects_json"] or "[]",
            created_at=row["created_at"] or "",
        )

    def get_quotes(self, book_id: int | None = None) -> list[Quote]:
        with self._connect() as conn:
            if book_id is not None:
                rows = conn.execute(
                    """
                    SELECT q.*, b.title AS book_title, b.author AS book_author
                    FROM quotes q JOIN books b ON b.id = q.book_id
                    WHERE q.book_id = ?
                    ORDER BY q.page ASC, q.id ASC
                    """,
                    (book_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT q.*, b.title AS book_title, b.author AS book_author
                    FROM quotes q JOIN books b ON b.id = q.book_id
                    ORDER BY q.created_at DESC
                    """
                ).fetchall()
            return [self._row_to_quote(r) for r in rows]

    def update_quote(self, quote_id: int, note: str, color: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE quotes SET note = ?, color = ? WHERE id = ?",
                (note, color, quote_id),
            )

    def delete_quote(self, quote_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM quotes WHERE id = ?", (quote_id,))

    # ── Bookmarks ─────────────────────────────────────────────────────────────

    def toggle_bookmark(self, book_id: int, page: int, progress: float, title: str = "") -> tuple[bool, Bookmark | None]:
        """Toggle bookmark on given page. Returns (added, bookmark_or_none)."""
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM bookmarks WHERE book_id = ? AND page = ?",
                (book_id, page),
            ).fetchone()
            if existing:
                conn.execute("DELETE FROM bookmarks WHERE id = ?", (existing["id"],))
                return False, None
            now = _now_iso()
            cur = conn.execute(
                """
                INSERT INTO bookmarks (book_id, page, progress, title, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (book_id, page, progress, title or tr("Страница {page}", page=page + 1), now),
            )
            bid = int(cur.lastrowid)
            return True, Bookmark(
                id=bid,
                book_id=book_id,
                page=page,
                progress=progress,
                title=title or tr("Страница {page}", page=page + 1),
                created_at=now,
            )

    def get_bookmarks(self, book_id: int) -> list[Bookmark]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM bookmarks WHERE book_id = ? ORDER BY page ASC",
                (book_id,),
            ).fetchall()
            return [
                Bookmark(
                    id=int(r["id"]),
                    book_id=int(r["book_id"]),
                    page=int(r["page"]),
                    progress=float(r["progress"] or 0.0),
                    title=r["title"] or "",
                    created_at=r["created_at"] or "",
                )
                for r in rows
            ]

    def delete_bookmark(self, bookmark_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM bookmarks WHERE id = ?", (bookmark_id,))

    # ── Collections ───────────────────────────────────────────────────────────

    def get_collections(self) -> list[Collection]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT c.id, c.name, c.color, COUNT(bc.book_id) AS book_count
                FROM collections c
                LEFT JOIN book_collections bc ON bc.collection_id = c.id
                GROUP BY c.id
                ORDER BY c.name ASC
                """
            ).fetchall()
            return [
                Collection(
                    id=int(r["id"]),
                    name=r["name"],
                    color=r["color"] or "#D97706",
                    book_count=int(r["book_count"] or 0),
                )
                for r in rows
            ]

    def create_collection(self, name: str, color: str = "#D97706") -> Collection:
        name = name.strip()
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO collections (name, color) VALUES (?, ?)",
                (name, color),
            )
            row = conn.execute("SELECT * FROM collections WHERE name = ?", (name,)).fetchone()
            return Collection(id=int(row["id"]), name=row["name"], color=row["color"])

    def delete_collection(self, collection_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM collections WHERE id = ?", (collection_id,))

    def set_book_collections(self, book_id: int, collection_names: list[str]) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM book_collections WHERE book_id = ?", (book_id,))
            for name in collection_names:
                name = name.strip()
                if not name:
                    continue
                conn.execute("INSERT OR IGNORE INTO collections (name) VALUES (?)", (name,))
                cid = conn.execute("SELECT id FROM collections WHERE name = ?", (name,)).fetchone()["id"]
                conn.execute(
                    "INSERT OR IGNORE INTO book_collections (book_id, collection_id) VALUES (?, ?)",
                    (book_id, cid),
                )

    # ── Watched Folders ───────────────────────────────────────────────────────

    def get_watched_folders(self) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT path FROM watched_folders ORDER BY path ASC").fetchall()
            return [r["path"] for r in rows]

    def add_watched_folder(self, folder_path: str) -> None:
        norm = str(Path(folder_path).resolve())
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO watched_folders (path, added_at) VALUES (?, ?)",
                (norm, _now_iso()),
            )

    def remove_watched_folder(self, folder_path: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM watched_folders WHERE path = ?", (folder_path,))

    # ── Settings & Open Tabs ──────────────────────────────────────────────────

    def load_settings(self) -> ReaderSettings:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = 'reader_settings'").fetchone()
            if not row:
                return ReaderSettings()
            try:
                return ReaderSettings.from_dict(json.loads(row["value"]))
            except Exception:
                return ReaderSettings()

    def save_settings(self, settings: ReaderSettings) -> None:
        payload = json.dumps(settings.to_dict(), ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('reader_settings', ?)",
                (payload,),
            )

    def save_open_tabs(self, book_ids: list[int]) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM open_tabs")
            for idx, bid in enumerate(book_ids):
                conn.execute(
                    "INSERT OR IGNORE INTO open_tabs (position, book_id) VALUES (?, ?)",
                    (idx, bid),
                )

    def get_open_tabs(self) -> list[int]:
        with self._connect() as conn:
            rows = conn.execute("SELECT book_id FROM open_tabs ORDER BY position ASC").fetchall()
            return [int(r["book_id"]) for r in rows]

    # ── Backup & Sync (JSON Export / Import) ──────────────────────────────────

    def export_backup(self, target_file: str | Path) -> dict[str, int]:
        """Export progress, metadata, quotes, bookmarks, collections, and settings to JSON."""
        books = self.get_all_books()
        quotes = self.get_quotes()
        settings = self.load_settings()
        collections = self.get_collections()
        folders = self.get_watched_folders()

        bookmarks_by_book: dict[int, list[dict[str, Any]]] = {}
        for b in books:
            bms = self.get_bookmarks(b.id)
            if bms:
                bookmarks_by_book[b.id] = [
                    {
                        "page": bm.page,
                        "progress": bm.progress,
                        "title": bm.title,
                        "created_at": bm.created_at,
                    }
                    for bm in bms
                ]

        quotes_by_book: dict[int, list[dict[str, Any]]] = {}
        for q in quotes:
            quotes_by_book.setdefault(q.book_id, []).append(
                {
                    "page": q.page,
                    "progress": q.progress,
                    "text": q.text,
                    "note": q.note,
                    "color": q.color,
                    "rects_json": q.rects_json,
                    "created_at": q.created_at,
                }
            )

        payload = {
            "version": 1,
            "exported_at": _now_iso(),
            "settings": settings.to_dict(),
            "watched_folders": folders,
            "collections": [{"name": c.name, "color": c.color} for c in collections],
            "books": [
                {
                    "file_path": b.file_path,
                    "file_name": Path(b.file_path).name,
                    "file_hash": b.file_hash,
                    "title": b.title,
                    "author": b.author,
                    "series": b.series,
                    "series_index": b.series_index,
                    "status": b.status,
                    "is_favorite": b.is_favorite,
                    "current_page": b.current_page,
                    "total_pages": b.total_pages,
                    "progress": b.progress,
                    "last_opened_at": b.last_opened_at,
                    "collections": b.collections,
                    "quotes": quotes_by_book.get(b.id, []),
                    "bookmarks": bookmarks_by_book.get(b.id, []),
                }
                for b in books
            ],
        }

        target = Path(target_file)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "books": len(books),
            "quotes": len(quotes),
            "bookmarks": sum(len(v) for v in bookmarks_by_book.values()),
        }

    def import_backup(self, source_file: str | Path) -> dict[str, int]:
        """
        Restore progress, quotes, bookmarks, collections & settings from a JSON backup.
        Matches existing books by file_hash, exact file_path, or file_name.
        """
        data = json.loads(Path(source_file).read_text(encoding="utf-8"))
        restored_books = 0
        restored_quotes = 0
        restored_bookmarks = 0

        if "settings" in data and isinstance(data["settings"], dict):
            self.save_settings(ReaderSettings.from_dict(data["settings"]))

        for col in data.get("collections", []):
            if col.get("name"):
                self.create_collection(col["name"], col.get("color", "#D97706"))

        for folder in data.get("watched_folders", []):
            if folder and Path(folder).exists():
                self.add_watched_folder(folder)

        all_books = self.get_all_books()
        by_hash = {b.file_hash: b for b in all_books if b.file_hash}
        by_path = {b.file_path.lower(): b for b in all_books}
        by_name = {Path(b.file_path).name.lower(): b for b in all_books}

        with self._connect() as conn:
            for item in data.get("books", []):
                target = (
                    (item.get("file_hash") and by_hash.get(item["file_hash"]))
                    or by_path.get((item.get("file_path") or "").lower())
                    or by_name.get((item.get("file_name") or "").lower())
                )
                if not target:
                    continue

                restored_books += 1
                conn.execute(
                    """
                    UPDATE books
                    SET status = ?, is_favorite = ?, current_page = ?, total_pages = ?,
                        progress = ?, last_opened_at = COALESCE(NULLIF(?, ''), last_opened_at),
                        title = COALESCE(NULLIF(?, ''), title),
                        author = COALESCE(NULLIF(?, ''), author),
                        series = COALESCE(NULLIF(?, ''), series),
                        series_index = COALESCE(NULLIF(?, ''), series_index)
                    WHERE id = ?
                    """,
                    (
                        item.get("status", target.status),
                        int(item.get("is_favorite", target.is_favorite)),
                        int(item.get("current_page", target.current_page)),
                        int(item.get("total_pages", target.total_pages)),
                        float(item.get("progress", target.progress)),
                        item.get("last_opened_at", ""),
                        item.get("title", ""),
                        item.get("author", ""),
                        item.get("series", ""),
                        item.get("series_index", ""),
                        target.id,
                    ),
                )

                # Restore collections using the active transaction connection
                if item.get("collections"):
                    conn.execute("DELETE FROM book_collections WHERE book_id = ?", (target.id,))
                    for cname in item["collections"]:
                        cname = cname.strip()
                        if not cname:
                            continue
                        conn.execute("INSERT OR IGNORE INTO collections (name) VALUES (?)", (cname,))
                        cid = conn.execute("SELECT id FROM collections WHERE name = ?", (cname,)).fetchone()["id"]
                        conn.execute(
                            "INSERT OR IGNORE INTO book_collections (book_id, collection_id) VALUES (?, ?)",
                            (target.id, cid),
                        )

                # Merge quotes (avoid exact duplicates)
                existing_q = {
                    (r["page"], r["text"])
                    for r in conn.execute("SELECT page, text FROM quotes WHERE book_id = ?", (target.id,))
                }
                for q in item.get("quotes", []):
                    key = (int(q["page"]), q["text"])
                    if key not in existing_q:
                        conn.execute(
                            """
                            INSERT INTO quotes (book_id, page, progress, text, note, color, rects_json, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                target.id,
                                int(q["page"]),
                                float(q.get("progress", 0.0)),
                                q["text"],
                                q.get("note", ""),
                                q.get("color", "yellow"),
                                q.get("rects_json", "[]"),
                                q.get("created_at") or _now_iso(),
                            ),
                        )
                        restored_quotes += 1

                # Merge bookmarks
                existing_bm = {
                    int(r["page"])
                    for r in conn.execute("SELECT page FROM bookmarks WHERE book_id = ?", (target.id,))
                }
                for bm in item.get("bookmarks", []):
                    pg = int(bm["page"])
                    if pg not in existing_bm:
                        conn.execute(
                            """
                            INSERT INTO bookmarks (book_id, page, progress, title, created_at)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (
                                target.id,
                                pg,
                                float(bm.get("progress", 0.0)),
                                bm.get("title", tr("Страница {page}", page=pg + 1)),
                                bm.get("created_at") or _now_iso(),
                            ),
                        )
                        restored_bookmarks += 1

        return {
            "books": restored_books,
            "quotes": restored_quotes,
            "bookmarks": restored_bookmarks,
        }
