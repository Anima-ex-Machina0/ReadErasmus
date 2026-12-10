# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Anima ex Machina
"""Unified Qt6 (PySide6) / Qt5 (PyQt5) compatibility layer for x64, ARM64, and x86 Windows."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import types


def _select_backend() -> str:
    forced = os.environ.get("READERASMUS_QT_BACKEND", "").strip().lower()
    if forced == "pyqt5":
        return "PyQt5"
    if forced == "pyside6":
        return "PySide6"
    try:
        import PySide6  # noqa: F401
        return "PySide6"
    except ImportError:
        import PyQt5  # noqa: F401
        return "PyQt5"


QT_BACKEND: str = _select_backend()

if QT_BACKEND == "PySide6":
    from PySide6 import QtCore, QtGui, QtNetwork, QtSvg, QtWidgets  # type: ignore[no-redef]
else:
    from PyQt5 import QtCore, QtGui, QtNetwork, QtSvg, QtWidgets  # type: ignore[no-redef]

    if not hasattr(QtCore, "Signal"):
        QtCore.Signal = QtCore.pyqtSignal  # type: ignore[attr-defined]
    if not hasattr(QtCore, "Slot"):
        QtCore.Slot = QtCore.pyqtSlot  # type: ignore[attr-defined]

    if not hasattr(QtGui, "QAction"):
        QtGui.QAction = QtWidgets.QAction  # type: ignore[attr-defined]
    if not hasattr(QtGui, "QShortcut"):
        QtGui.QShortcut = QtWidgets.QShortcut  # type: ignore[attr-defined]

    _QT_NAMESPACE_SCOPES = (
        "AlignmentFlag",
        "AspectRatioMode",
        "BrushStyle",
        "CheckState",
        "ContextMenuPolicy",
        "CursorShape",
        "FocusPolicy",
        "GlobalColor",
        "HighDpiScaleFactorRoundingPolicy",
        "ItemDataRole",
        "ItemFlag",
        "Key",
        "KeyboardModifier",
        "LayoutDirection",
        "MouseButton",
        "Orientation",
        "PenCapStyle",
        "PenJoinStyle",
        "PenStyle",
        "TextElideMode",
        "TextFlag",
        "TextFormat",
        "TextInteractionFlag",
        "ToolButtonStyle",
        "TransformationMode",
        "WindowState",
    )
    for _scope in _QT_NAMESPACE_SCOPES:
        if not hasattr(QtCore.Qt, _scope):
            setattr(QtCore.Qt, _scope, QtCore.Qt)

    _CLASS_ENUM_SCOPES: tuple[tuple[object, tuple[str, ...]], ...] = (
        (QtCore.QEvent, ("Type",)),
        (QtCore.QLibraryInfo, ("LibraryPath",)),
        (QtGui.QFont, ("Weight",)),
        (QtGui.QFontDatabase, ("SystemFont",)),
        (QtGui.QImage, ("Format",)),
        (QtGui.QKeySequence, ("StandardKey",)),
        (QtGui.QPainter, ("RenderHint",)),
        (QtGui.QTextCursor, ("MoveOperation", "SelectionType")),
        (QtWidgets.QAbstractItemView, ("EditTrigger",)),
        (QtWidgets.QDialogButtonBox, ("StandardButton",)),
        (QtWidgets.QFrame, ("Shape",)),
        (QtWidgets.QListView, ("Movement", "ResizeMode", "ViewMode")),
        (QtWidgets.QListWidget, ("ScrollHint", "SelectionMode")),
        (QtWidgets.QMessageBox, ("ButtonRole", "Icon", "StandardButton")),
        (QtWidgets.QSizePolicy, ("Policy",)),
        (QtWidgets.QTabBar, ("ButtonPosition",)),
        (QtWidgets.QTextEdit, ("LineWrapMode",)),
        (QtWidgets.QToolButton, ("ToolButtonPopupMode",)),
    )
    for _cls, _scopes in _CLASS_ENUM_SCOPES:
        for _scope in _scopes:
            if not hasattr(_cls, _scope):
                setattr(_cls, _scope, _cls)


def _register_submodule(sub_name: str, mod: types.ModuleType) -> None:
    full_name = f"{__name__}.{sub_name}"
    sys.modules[full_name] = mod


_register_submodule("QtCore", QtCore)
_register_submodule("QtGui", QtGui)
_register_submodule("QtWidgets", QtWidgets)
_register_submodule("QtNetwork", QtNetwork)
_register_submodule("QtSvg", QtSvg)


def event_pos(event) -> QtCore.QPoint:
    """Return integer widget position from QMouseEvent/QWheelEvent in both Qt6 and Qt5."""
    if hasattr(event, "position"):
        return event.position().toPoint()
    return event.pos()


def get_qt_translations_dir() -> Path:
    """Return path to Qt's bundled translations directory across Qt6 and Qt5."""
    if hasattr(QtCore.QLibraryInfo, "path"):
        return Path(QtCore.QLibraryInfo.path(QtCore.QLibraryInfo.LibraryPath.TranslationsPath))
    return Path(QtCore.QLibraryInfo.location(QtCore.QLibraryInfo.TranslationsPath))  # type: ignore[attr-defined]


def configure_high_dpi() -> None:
    """Configure High-DPI scaling consistently before creating QApplication."""
    if QT_BACKEND == "PyQt5":
        for attr_name in ("AA_EnableHighDpiScaling", "AA_UseHighDpiPixmaps"):
            attr = getattr(QtCore.Qt, attr_name, None)
            if attr is not None:
                QtWidgets.QApplication.setAttribute(attr, True)
    if hasattr(QtWidgets.QApplication, "setHighDpiScaleFactorRoundingPolicy"):
        policy = getattr(QtCore.Qt.HighDpiScaleFactorRoundingPolicy, "PassThrough", None)
        if policy is not None:
            QtWidgets.QApplication.setHighDpiScaleFactorRoundingPolicy(policy)


def make_shortcut(key_seq: str, parent: QtWidgets.QWidget, callback) -> QtGui.QShortcut:
    """Create and connect a QShortcut across PySide6 and PyQt5."""
    sc = QtGui.QShortcut(QtGui.QKeySequence(key_seq), parent)
    sc.activated.connect(callback)
    return sc


__all__ = [
    "QT_BACKEND",
    "QtCore",
    "QtGui",
    "QtWidgets",
    "QtNetwork",
    "QtSvg",
    "event_pos",
    "get_qt_translations_dir",
    "configure_high_dpi",
    "make_shortcut",
]
