"""Qt translation and RTL layout direction integration (PySide6 / PyQt5)."""

from __future__ import annotations

from pathlib import Path

from app.qt_compat import get_qt_translations_dir
from app.qt_compat.QtCore import QLocale, Qt, QTranslator
from app.qt_compat.QtWidgets import QApplication

from app.i18n import get_language, get_language_info, is_rtl


def apply_qt_locale(app: QApplication | None, lang_code: str | None = None) -> None:
    """Install Qt base translations (standard buttons/dialogs) and set LTR/RTL layout direction."""
    if app is None:
        return

    code = lang_code or get_language()
    info = get_language_info(code)

    prev = getattr(app, "_qt_translator", None)
    if prev is not None:
        try:
            app.removeTranslator(prev)
        except Exception:
            pass
        app._qt_translator = None

    trans_dir = get_qt_translations_dir()
    translator = QTranslator(app)
    loaded = False
    if trans_dir.is_dir():
        for prefix in ("qtbase_", "qt_"):
            if translator.load(f"{prefix}{info.qt_locale}", str(trans_dir)):
                loaded = True
                break
        if not loaded and "_" in info.qt_locale:
            short = info.qt_locale.split("_", 1)[0]
            for prefix in ("qtbase_", "qt_"):
                if translator.load(f"{prefix}{short}", str(trans_dir)):
                    loaded = True
                    break

    if loaded:
        app.installTranslator(translator)
        app._qt_translator = translator

    QLocale.setDefault(QLocale(info.qt_locale))
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft if is_rtl(info.code) else Qt.LayoutDirection.LeftToRight)
