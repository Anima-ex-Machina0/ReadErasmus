# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Anima ex Machina
"""Application paths, constants, and supported book formats."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from app.arch import get_process_arch
from app.i18n import N_, tr

APP_NAME = "ReadErasmus"
APP_ORG = "ReadErasmus"
APP_AUTHOR = "Anima ex Machina"
APP_LICENSE = "GPL-3.0-or-later"
APP_VERSION = "1.3.0"
APP_ARCH = get_process_arch()
APP_USER_MODEL_ID = "ReadErasmus.Desktop.1"

IS_FROZEN: bool = bool(getattr(sys, "frozen", False))
APP_EXEC_DIR: Path = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent.parent
RESOURCE_ROOT: Path = Path(getattr(sys, "_MEIPASS", APP_EXEC_DIR)) if IS_FROZEN else APP_EXEC_DIR
PROJECT_ROOT: Path = APP_EXEC_DIR


def _detect_portable() -> bool:
    """Dev mode uses project ./data; frozen builds use ./data when portable marker or data dir exists."""
    if not IS_FROZEN:
        return True
    if "--portable" in sys.argv:
        return True
    if (APP_EXEC_DIR / "portable.mode").exists():
        return True
    if (APP_EXEC_DIR / "data").is_dir():
        return True
    return False


IS_PORTABLE: bool = _detect_portable()

if IS_PORTABLE:
    DATA_DIR = APP_EXEC_DIR / "data"
else:
    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    DATA_DIR = Path(local_app_data) / "ReadErasmus" / "data"

COVERS_DIR = DATA_DIR / "covers"
CACHE_DIR = DATA_DIR / "cache"
BACKUPS_DIR = DATA_DIR / "backups"
DB_PATH = DATA_DIR / "library.db"


def get_resource_path(*parts: str) -> Path:
    """Locate bundled read-only asset/binary across _MEIPASS and executable directory."""
    cand = RESOURCE_ROOT.joinpath(*parts)
    if cand.exists():
        return cand
    return APP_EXEC_DIR.joinpath(*parts)


def get_app_icon_path() -> Path:
    """Return path to the bundled .ico application icon."""
    return get_resource_path("app", "assets", "readerasmus.ico")


def ensure_dirs() -> None:
    for d in (DATA_DIR, COVERS_DIR, CACHE_DIR, BACKUPS_DIR):
        d.mkdir(parents=True, exist_ok=True)


# Supported file extensions (lowercase, including compound .fb2.zip)
SUPPORTED_EXTENSIONS: tuple[str, ...] = (
    ".fb2",
    ".fb2.zip",
    ".epub",
    ".pdf",
    ".mobi",
    ".azw",
    ".azw3",
    ".txt",
    ".docx",
    ".rtf",
    ".cbz",
    ".cbr",
    ".djvu",
    ".djv",
    ".xps",
    ".oxps",
)

FIXED_LAYOUT_FORMATS: frozenset[str] = frozenset({
    "PDF", "CBZ", "CBR", "DJVU", "XPS",
})

REFLOWABLE_FORMATS: frozenset[str] = frozenset({
    "EPUB", "FB2", "MOBI", "AZW", "AZW3", "TXT", "DOCX", "RTF",
})

FILE_DIALOG_FILTER = (
    "Все книги (*.fb2 *.fb2.zip *.epub *.pdf *.mobi *.azw *.azw3 *.txt *.docx *.rtf *.cbz *.cbr *.djvu *.djv *.xps);;"
    "Художественные (FB2, EPUB, MOBI) (*.fb2 *.fb2.zip *.epub *.mobi *.azw *.azw3);;"
    "Документы (PDF, DOCX, RTF, TXT, DJVU, XPS) (*.pdf *.docx *.rtf *.txt *.djvu *.djv *.xps);;"
    "Комиксы (CBZ, CBR) (*.cbz *.cbr);;"
    "Все файлы (*.*)"
)


def get_file_dialog_filter() -> str:
    """Return localized QFileDialog filter string for supported book/document formats."""
    return ";;".join([
        f"{tr('Все книги')} (*.fb2 *.fb2.zip *.epub *.pdf *.mobi *.azw *.azw3 *.txt *.docx *.rtf *.cbz *.cbr *.djvu *.djv *.xps)",
        f"{tr('Художественные (FB2, EPUB, MOBI)')} (*.fb2 *.fb2.zip *.epub *.mobi *.azw *.azw3)",
        f"{tr('Документы (PDF, DOCX, RTF, TXT, DJVU, XPS)')} (*.pdf *.docx *.rtf *.txt *.djvu *.djv *.xps)",
        f"{tr('Комиксы (CBZ, CBR)')} (*.cbz *.cbr)",
        f"{tr('Все файлы')} (*.*)",
    ])


# Standard Windows font files for reliable Cyrillic & Latin rendering in MuPDF + Qt
WINDOWS_FONTS_DIR = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"

FONT_CATALOG: list[dict[str, str]] = [
    {"name": "Georgia", "label": N_("Georgia (Антиква)"), "regular": "georgia.ttf", "bold": "georgiab.ttf", "italic": "georgiai.ttf", "bold_italic": "georgiaz.ttf"},
    {"name": "Times New Roman", "label": "Times New Roman", "regular": "times.ttf", "bold": "timesbd.ttf", "italic": "timesi.ttf", "bold_italic": "timesbi.ttf"},
    {"name": "Palatino Linotype", "label": N_("Palatino (Книжный)"), "regular": "pala.ttf", "bold": "palab.ttf", "italic": "palai.ttf", "bold_italic": "palabi.ttf"},
    {"name": "Segoe UI", "label": N_("Segoe UI (Без засечек)"), "regular": "segoeui.ttf", "bold": "segoeuib.ttf", "italic": "segoeuii.ttf", "bold_italic": "segoeuiz.ttf"},
    {"name": "Calibri", "label": "Calibri", "regular": "calibri.ttf", "bold": "calibrib.ttf", "italic": "calibrii.ttf", "bold_italic": "calibriz.ttf"},
    {"name": "Verdana", "label": "Verdana", "regular": "verdana.ttf", "bold": "verdanab.ttf", "italic": "verdanai.ttf", "bold_italic": "verdanaz.ttf"},
    {"name": "Arial", "label": "Arial", "regular": "arial.ttf", "bold": "arialbd.ttf", "italic": "ariali.ttf", "bold_italic": "arialbi.ttf"},
    {"name": "Consolas", "label": N_("Consolas (Моноширинный)"), "regular": "consola.ttf", "bold": "consolab.ttf", "italic": "consolai.ttf", "bold_italic": "consolaz.ttf"},
]


def get_available_fonts() -> list[dict[str, str]]:
    """Return fonts from FONT_CATALOG whose regular TTF file exists on this Windows PC."""
    available: list[dict[str, str]] = []
    for entry in FONT_CATALOG:
        reg_path = WINDOWS_FONTS_DIR / entry["regular"]
        if reg_path.exists():
            item = dict(entry)
            item["label"] = tr(entry["label"])
            item["regular_path"] = str(reg_path)
            for variant in ("bold", "italic", "bold_italic"):
                vp = WINDOWS_FONTS_DIR / entry[variant]
                item[f"{variant}_path"] = str(vp) if vp.exists() else str(reg_path)
            available.append(item)
    return available


def detect_book_format(path: str | Path) -> str | None:
    """Return normalized format string (e.g. 'FB2', 'EPUB', 'PDF') or None if unsupported."""
    name = Path(path).name.lower()
    if name.endswith(".fb2.zip"):
        return "FB2"
    ext = Path(name).suffix.lower()
    mapping = {
        ".fb2": "FB2",
        ".epub": "EPUB",
        ".pdf": "PDF",
        ".mobi": "MOBI",
        ".azw": "AZW",
        ".azw3": "AZW3",
        ".txt": "TXT",
        ".docx": "DOCX",
        ".rtf": "RTF",
        ".cbz": "CBZ",
        ".cbr": "CBR",
        ".djvu": "DJVU",
        ".djv": "DJVU",
        ".xps": "XPS",
        ".oxps": "XPS",
    }
    return mapping.get(ext)
