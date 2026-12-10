# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Anima ex Machina
"""Stdlib-only internationalization (i18n) engine for ReadErasmus (App, Installer & Uninstaller)."""

from __future__ import annotations

import ctypes
import json
import locale
import os
import sqlite3
import sys
import threading
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class LanguageInfo:
    code: str
    native_name: str
    english_name: str
    qt_locale: str
    rtl: bool
    win_primary_lang_id: int


SUPPORTED_LANGUAGES: tuple[LanguageInfo, ...] = (
    LanguageInfo("en", "English", "English", "en", False, 0x09),
    LanguageInfo("ru", "Русский", "Russian", "ru", False, 0x19),
    LanguageInfo("zh", "中文 (简体)", "Chinese (Simplified)", "zh_CN", False, 0x04),
    LanguageInfo("es", "Español", "Spanish", "es", False, 0x0A),
    LanguageInfo("fr", "Français", "French", "fr", False, 0x0C),
    LanguageInfo("de", "Deutsch", "German", "de", False, 0x07),
    LanguageInfo("pt", "Português", "Portuguese", "pt_BR", False, 0x16),
    LanguageInfo("it", "Italiano", "Italian", "it", False, 0x10),
    LanguageInfo("ja", "日本語", "Japanese", "ja", False, 0x11),
    LanguageInfo("ko", "한국어", "Korean", "ko", False, 0x12),
    LanguageInfo("ar", "العربية", "Arabic", "ar", True, 0x01),
    LanguageInfo("hi", "हिन्दी", "Hindi", "hi", False, 0x39),
    LanguageInfo("tr", "Türkçe", "Turkish", "tr", False, 0x1F),
    LanguageInfo("uk", "Українська", "Ukrainian", "uk", False, 0x22),
    LanguageInfo("pl", "Polski", "Polish", "pl", False, 0x15),
)

LANGUAGE_MAP: dict[str, LanguageInfo] = {lang.code: lang for lang in SUPPORTED_LANGUAGES}
_WIN_PRIMARY_MAP: dict[int, str] = {lang.win_primary_lang_id: lang.code for lang in SUPPORTED_LANGUAGES}

_LOCK = threading.RLock()
_CURRENT_LANG: str | None = None
_CATALOG_CACHE: dict[str, dict[str, str]] = {}


def _normalize_lang_code(code: str | None) -> str:
    if not code:
        return ""
    raw = str(code).strip().lower().replace("-", "_")
    if raw in LANGUAGE_MAP:
        return raw
    prefix = raw.split("_", 1)[0].split(".", 1)[0]
    if prefix in LANGUAGE_MAP:
        return prefix
    return ""


def get_locales_dir() -> Path:
    """Locate bundled app/locales directory across dev mode and PyInstaller frozen builds."""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        if hasattr(sys, "_MEIPASS"):
            candidates.append(Path(sys._MEIPASS) / "app" / "locales")
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / "app" / "locales")
        candidates.append(exe_dir / "_internal" / "app" / "locales")
    candidates.append(Path(__file__).resolve().parent / "locales")
    for cand in candidates:
        if cand.is_dir():
            return cand
    return candidates[-1]


def detect_system_language() -> str:
    """Detect OS UI language and map to a supported language code (default 'en')."""
    if os.name == "nt":
        try:
            lang_id = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
            primary = lang_id & 0x3FF
            if primary in _WIN_PRIMARY_MAP:
                return _WIN_PRIMARY_MAP[primary]
            win_loc = getattr(locale, "windows_locale", {}).get(lang_id, "")
            norm = _normalize_lang_code(win_loc)
            if norm:
                return norm
        except Exception:
            pass

    for candidate in (
        *(locale.getlocale()[:1] or ()),
        os.environ.get("LC_ALL", ""),
        os.environ.get("LANG", ""),
        os.environ.get("LANGUAGE", ""),
    ):
        norm = _normalize_lang_code(candidate)
        if norm:
            return norm

    return "en"


def _default_exec_dir(exec_dir: Path | None = None) -> Path:
    if exec_dir is not None:
        return Path(exec_dir)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def read_install_lang_hint(exec_dir: Path | None = None) -> str:
    """Read optional lang.cfg left by the installer next to the executable."""
    cfg_path = _default_exec_dir(exec_dir) / "lang.cfg"
    try:
        if cfg_path.is_file():
            raw = cfg_path.read_text(encoding="utf-8", errors="ignore").strip()
            return _normalize_lang_code(raw)
    except OSError:
        pass
    return ""


def write_install_lang_hint(target_dir: Path, lang_code: str) -> None:
    """Persist installer-selected language to <target_dir>/lang.cfg for first-run detection."""
    norm = _normalize_lang_code(lang_code)
    if not norm:
        return
    try:
        Path(target_dir).mkdir(parents=True, exist_ok=True)
        (Path(target_dir) / "lang.cfg").write_text(f"{norm}\n", encoding="utf-8")
    except OSError:
        pass


def resolve_language(setting_value: str, exec_dir: Path | None = None) -> str:
    """Resolve explicit setting or 'auto' -> lang.cfg hint -> OS language -> 'en'."""
    norm = _normalize_lang_code(setting_value)
    if norm:
        return norm
    hint = read_install_lang_hint(exec_dir)
    if hint:
        return hint
    return detect_system_language()


def load_catalog(lang_code: str) -> dict[str, str]:
    """Load and cache JSON translation catalog for a normalized language code."""
    norm = _normalize_lang_code(lang_code) or "en"
    with _LOCK:
        if norm in _CATALOG_CACHE:
            return _CATALOG_CACHE[norm]
        path = get_locales_dir() / f"{norm}.json"
        data: dict[str, str] = {}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = {str(k): str(v) for k, v in loaded.items() if isinstance(k, str) and isinstance(v, str)}
            except Exception:
                data = {}
        _CATALOG_CACHE[norm] = data
        return data


def clear_catalog_cache() -> None:
    with _LOCK:
        _CATALOG_CACHE.clear()


def set_language(lang_code: str, exec_dir: Path | None = None) -> str:
    """Set the active application language and preload its catalog + English fallback."""
    global _CURRENT_LANG
    resolved = resolve_language(lang_code, exec_dir=exec_dir)
    with _LOCK:
        _CURRENT_LANG = resolved
        load_catalog(resolved)
        if resolved != "en":
            load_catalog("en")
    return resolved


def init_app_language(setting_value: str = "auto", exec_dir: Path | None = None) -> str:
    """Initialize language from user setting ('auto' or code) and return active code."""
    return set_language(setting_value, exec_dir=exec_dir)


def get_language() -> str:
    """Return active language code, initializing from system/hint if needed."""
    global _CURRENT_LANG
    with _LOCK:
        if _CURRENT_LANG is None:
            return set_language("auto")
        return _CURRENT_LANG


def get_language_info(lang_code: str | None = None) -> LanguageInfo:
    code = _normalize_lang_code(lang_code) if lang_code else get_language()
    return LANGUAGE_MAP.get(code or "en", LANGUAGE_MAP["en"])


def is_rtl(lang_code: str | None = None) -> bool:
    return get_language_info(lang_code).rtl


def detect_uninstaller_language(db_path: Path, exec_dir: Path) -> str:
    """Detect user language for --uninstall from SQLite DB settings, lang.cfg, or OS locale."""
    try:
        if Path(db_path).is_file():
            conn = sqlite3.connect(str(db_path), timeout=2.0)
            try:
                row = conn.execute("SELECT value FROM settings WHERE key = 'reader_settings'").fetchone()
                if row and row[0]:
                    parsed = json.loads(row[0])
                    if isinstance(parsed, dict):
                        ui_lang = str(parsed.get("ui_language", "") or "")
                        norm = _normalize_lang_code(ui_lang)
                        if norm:
                            return norm
            finally:
                conn.close()
    except Exception:
        pass
    return resolve_language("auto", exec_dir=exec_dir)


def N_(text: str) -> str:
    """Identity marker for static strings translated dynamically at render time via tr()."""
    return text


def tr(text: str, **kwargs) -> str:
    """Translate Russian source string using active catalog -> 'en' fallback -> source string."""
    lang = get_language()
    if lang == "ru":
        translated = text
    else:
        cat = load_catalog(lang)
        translated = cat.get(text)
        if not translated:
            en_cat = load_catalog("en") if lang != "en" else cat
            translated = en_cat.get(text) or text

    if not kwargs:
        return translated
    try:
        return translated.format(**kwargs)
    except (KeyError, ValueError, IndexError):
        try:
            return text.format(**kwargs)
        except Exception:
            return translated
