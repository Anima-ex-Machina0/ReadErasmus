"""Domain models for ReadErasmus."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.i18n import N_, tr


# Reading status constants (library shelves)
STATUS_UNREAD = "unread"
STATUS_READING = "reading"
STATUS_TO_READ = "to_read"
STATUS_FINISHED = "finished"

STATUS_LABELS: dict[str, str] = {
    STATUS_UNREAD: N_("Новая"),
    STATUS_READING: N_("Читаю сейчас"),
    STATUS_TO_READ: N_("Хочу прочитать"),
    STATUS_FINISHED: N_("Прочитано"),
}

HIGHLIGHT_COLORS: dict[str, dict[str, str]] = {
    "yellow": {"name": N_("Жёлтый"), "hex": "#FFD54F", "rgba": "rgba(255, 213, 79, 0.42)"},
    "green": {"name": N_("Зелёный"), "hex": "#81C784", "rgba": "rgba(129, 199, 132, 0.40)"},
    "blue": {"name": N_("Голубой"), "hex": "#64B5F6", "rgba": "rgba(100, 181, 246, 0.40)"},
    "pink": {"name": N_("Розовый"), "hex": "#F06292", "rgba": "rgba(240, 98, 146, 0.38)"},
    "orange": {"name": N_("Оранжевый"), "hex": "#FFB74D", "rgba": "rgba(255, 183, 77, 0.42)"},
}


def get_status_label(status: str) -> str:
    raw = STATUS_LABELS.get(status, "")
    return tr(raw) if raw else ""


def get_highlight_color_name(color_key: str) -> str:
    entry = HIGHLIGHT_COLORS.get(color_key)
    if not entry:
        return color_key
    return tr(entry["name"])


@dataclass
class Book:
    id: int = 0
    file_path: str = ""
    file_hash: str = ""
    file_size: int = 0
    format: str = ""
    title: str = ""
    author: str = ""
    series: str = ""
    series_index: str = ""
    language: str = ""
    description: str = ""
    cover_path: str = ""
    status: str = STATUS_UNREAD
    is_favorite: bool = False
    current_page: int = 0
    total_pages: int = 0
    progress: float = 0.0  # 0.0 .. 1.0
    added_at: str = ""
    last_opened_at: str = ""
    collections: list[str] = field(default_factory=list)

    @property
    def progress_percent(self) -> int:
        return max(0, min(100, int(round(self.progress * 100))))


@dataclass
class Quote:
    id: int = 0
    book_id: int = 0
    book_title: str = ""
    book_author: str = ""
    page: int = 0
    progress: float = 0.0
    text: str = ""
    note: str = ""
    color: str = "yellow"
    rects_json: str = "[]"  # Normalized [x0, y0, x1, y1] rects on page
    created_at: str = ""


@dataclass
class Bookmark:
    id: int = 0
    book_id: int = 0
    page: int = 0
    progress: float = 0.0
    title: str = ""
    created_at: str = ""


@dataclass
class Collection:
    id: int = 0
    name: str = ""
    color: str = "#D97706"
    book_count: int = 0


@dataclass
class TocItem:
    level: int
    title: str
    page: int  # 0-based page index


@dataclass
class SearchMatch:
    page: int  # 0-based page index
    snippet: str
    rects: list[tuple[float, float, float, float]] = field(default_factory=list)


@dataclass
class ReaderSettings:
    theme: str = "sepia"              # day, night, sepia, console, twilight
    app_dark_mode: bool = True        # App chrome (library & sidebars)
    font_family: str = "Georgia"
    font_size: int = 18               # pt for reflowable books (10..36)
    line_height: float = 1.55         # 1.1 .. 2.4
    margin_horizontal: int = 48       # px padding left/right (16..140)
    margin_vertical: int = 36         # px padding top/bottom (16..100)
    text_align: str = "justify"       # justify, left
    paragraph_indent: float = 1.4     # em (0.0 .. 3.0)
    view_mode: str = "single"         # single, spread, scroll
    scroll_columns: int = 1           # scroll layout: 1 (single column), 2, 3, or 0 (auto)
    pdf_fit_mode: str = "fit_page"    # fit_page, fit_width, custom
    pdf_zoom: float = 1.0             # 0.4 .. 4.0
    crop_margins: bool = False        # Auto-trim PDF white margins
    tint_pdf_with_theme: bool = True  # Apply Day/Night/Sepia/Console LUT to PDFs
    show_footer: bool = True          # Page number, chapter, progress %
    click_turn_pages: bool = True     # Left/right edge mouse clicks turn pages
    library_view_mode: str = "grid"   # grid, list
    library_sort_by: str = "recent"   # recent, title, author, added, progress
    ui_language: str = "auto"         # 'auto' or ISO code from app.i18n.SUPPORTED_LANGUAGES

    def to_dict(self) -> dict:
        return {
            "theme": self.theme,
            "app_dark_mode": self.app_dark_mode,
            "font_family": self.font_family,
            "font_size": self.font_size,
            "line_height": self.line_height,
            "margin_horizontal": self.margin_horizontal,
            "margin_vertical": self.margin_vertical,
            "text_align": self.text_align,
            "paragraph_indent": self.paragraph_indent,
            "view_mode": self.view_mode,
            "scroll_columns": self.scroll_columns,
            "pdf_fit_mode": self.pdf_fit_mode,
            "pdf_zoom": self.pdf_zoom,
            "crop_margins": self.crop_margins,
            "tint_pdf_with_theme": self.tint_pdf_with_theme,
            "show_footer": self.show_footer,
            "click_turn_pages": self.click_turn_pages,
            "library_view_mode": self.library_view_mode,
            "library_sort_by": self.library_sort_by,
            "ui_language": self.ui_language,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ReaderSettings":
        obj = cls()
        for k, v in data.items():
            if hasattr(obj, k):
                setattr(obj, k, v)
        return obj
