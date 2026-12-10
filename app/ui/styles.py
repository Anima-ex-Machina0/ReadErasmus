"""Modern Qt stylesheets for ReadErasmus (Dark & Light chrome)."""

from __future__ import annotations


def get_app_stylesheet(dark_mode: bool = True) -> str:
    if dark_mode:
        bg_main = "#121418"
        bg_sidebar = "#171A20"
        bg_surface = "#1E222A"
        bg_surface_hover = "#262B35"
        bg_input = "#191C23"
        border = "#2A303C"
        text_primary = "#EBEEF2"
        text_secondary = "#9AA3B2"
        accent = "#E59A2B"
        accent_hover = "#F0AD42"
        accent_soft = "rgba(229, 154, 43, 0.16)"
        tab_active = "#1E222A"
        tab_inactive = "#14171C"
    else:
        bg_main = "#F5F5F7"
        bg_sidebar = "#ECEEF2"
        bg_surface = "#FFFFFF"
        bg_surface_hover = "#F2F4F8"
        bg_input = "#FFFFFF"
        border = "#DCE0E8"
        text_primary = "#1C1F26"
        text_secondary = "#646D7E"
        accent = "#C87A14"
        accent_hover = "#D98A1F"
        accent_soft = "rgba(200, 122, 20, 0.12)"
        tab_active = "#FFFFFF"
        tab_inactive = "#E4E7EE"

    return f"""
    QMainWindow, QDialog {{
        background-color: {bg_main};
        color: {text_primary};
        font-family: "Segoe UI", Arial, sans-serif;
        font-size: 13px;
    }}
    QWidget {{
        color: {text_primary};
        font-family: "Segoe UI", Arial, sans-serif;
    }}
    /* Top Multi-Book TabBar */
    QTabWidget#MainTabs::pane {{
        border: none;
        background: {bg_main};
    }}
    QTabWidget#MainTabs > QTabBar {{
        background: {bg_sidebar};
        border-bottom: 1px solid {border};
    }}
    QTabWidget#MainTabs > QTabBar::tab {{
        background: {tab_inactive};
        color: {text_secondary};
        padding: 8px 12px;
        margin-right: 2px;
        margin-top: 4px;
        border-top-left-radius: 8px;
        border-top-right-radius: 8px;
        min-width: 72px;
        max-width: 240px;
        font-weight: 500;
    }}
    QTabWidget#MainTabs > QTabBar::tab:selected {{
        background: {tab_active};
        color: {text_primary};
        border-top: 2px solid {accent};
        font-weight: 600;
    }}
    QTabWidget#MainTabs > QTabBar::tab:hover:!selected {{
        background: {bg_surface_hover};
        color: {text_primary};
    }}

    /* Compact Side-Panel Tabs (TOC / Quotes / Search) */
    QTabWidget#SideTabs::pane {{
        border: none;
        background: transparent;
    }}
    QTabWidget#SideTabs > QTabBar::tab {{
        background: transparent;
        color: {text_secondary};
        padding: 7px 10px;
        margin-right: 2px;
        border-bottom: 2px solid transparent;
        font-size: 12px;
        font-weight: 500;
    }}
    QTabWidget#SideTabs > QTabBar::tab:selected {{
        color: {accent};
        border-bottom: 2px solid {accent};
        font-weight: 600;
    }}
    QTabWidget#SideTabs > QTabBar::tab:hover:!selected {{
        color: {text_primary};
    }}

    /* Transparent ScrollAreas */
    QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {{
        background: transparent;
        border: none;
    }}

    /* Sidebar Navigation */
    QWidget#LibrarySidebar {{
        background-color: {bg_sidebar};
        border-right: 1px solid {border};
    }}
    QPushButton.nav-btn {{
        text-align: left;
        padding: 9px 14px;
        border: none;
        border-radius: 8px;
        background: transparent;
        color: {text_secondary};
        font-size: 13px;
        font-weight: 500;
    }}
    QPushButton.nav-btn:hover {{
        background: {bg_surface_hover};
        color: {text_primary};
    }}
    QPushButton.nav-btn[active="true"] {{
        background: {accent_soft};
        color: {accent};
        font-weight: 600;
    }}

    /* Inputs & Combos */
    QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox {{
        background-color: {bg_input};
        color: {text_primary};
        border: 1px solid {border};
        border-radius: 8px;
        padding: 6px 10px;
        selection-background-color: {accent};
    }}
    QLineEdit:focus, QTextEdit:focus, QComboBox:focus {{
        border: 1px solid {accent};
    }}
    QComboBox::drop-down {{
        border: none;
        width: 22px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {bg_surface};
        color: {text_primary};
        border: 1px solid {border};
        selection-background-color: {accent_soft};
        selection-color: {accent};
    }}

    /* Buttons */
    QPushButton {{
        background-color: {bg_surface};
        color: {text_primary};
        border: 1px solid {border};
        border-radius: 8px;
        padding: 7px 14px;
        font-weight: 500;
    }}
    QPushButton:hover {{
        background-color: {bg_surface_hover};
        border-color: {accent};
    }}
    QPushButton:pressed {{
        background-color: {accent_soft};
    }}
    QPushButton#PrimaryBtn {{
        background-color: {accent};
        color: #111317;
        border: none;
        font-weight: 600;
    }}
    QPushButton#PrimaryBtn:hover {{
        background-color: {accent_hover};
    }}
    QToolButton {{
        background: transparent;
        border: 1px solid transparent;
        border-radius: 7px;
        padding: 5px 8px;
        color: {text_primary};
    }}
    QToolButton:hover {{
        background: {bg_surface_hover};
        border-color: {border};
    }}
    QToolButton:checked {{
        background: {accent_soft};
        color: {accent};
        border-color: {accent};
    }}

    /* Book Cards */
    QFrame#BookCard {{
        background-color: {bg_surface};
        border: 1px solid {border};
        border-radius: 11px;
    }}
    QFrame#BookCard:hover {{
        background-color: {bg_surface_hover};
        border: 1px solid {accent};
    }}

    /* Reader Top/Bottom Bars & Drawers */
    QFrame#ReaderTopBar, QFrame#ReaderBottomBar {{
        background-color: {bg_sidebar};
        border-bottom: 1px solid {border};
    }}
    QFrame#ReaderBottomBar {{
        border-bottom: none;
        border-top: 1px solid {border};
    }}
    QFrame#ReaderSidePanel {{
        background-color: {bg_sidebar};
        border-right: 1px solid {border};
    }}
    QFrame#SettingsPopover {{
        background-color: {bg_surface};
        border: 1px solid {border};
        border-radius: 12px;
    }}

    /* Sliders */
    QSlider::groove:horizontal {{
        height: 4px;
        background: {border};
        border-radius: 2px;
    }}
    QSlider::sub-page:horizontal {{
        background: {accent};
        border-radius: 2px;
    }}
    QSlider::handle:horizontal {{
        background: {accent};
        border: 2px solid {bg_surface};
        width: 14px;
        height: 14px;
        margin: -6px 0;
        border-radius: 8px;
    }}

    /* Progress Bar */
    QProgressBar {{
        background: {border};
        border: none;
        border-radius: 3px;
        height: 4px;
        text-align: center;
    }}
    QProgressBar::chunk {{
        background: {accent};
        border-radius: 3px;
    }}

    /* Trees & Lists */
    QListWidget, QTreeWidget {{
        background: transparent;
        border: none;
        outline: none;
    }}
    QListWidget::item, QTreeWidget::item {{
        padding: 6px 8px;
        border-radius: 6px;
    }}
    QListWidget::item:hover, QTreeWidget::item:hover {{
        background: {bg_surface_hover};
    }}
    QListWidget::item:selected, QTreeWidget::item:selected {{
        background: {accent_soft};
        color: {accent};
    }}

    /* Menus */
    QMenu {{
        background-color: {bg_surface};
        border: 1px solid {border};
        border-radius: 8px;
        padding: 4px;
    }}
    QMenu::item {{
        padding: 7px 22px 7px 14px;
        border-radius: 5px;
    }}
    QMenu::item:selected {{
        background-color: {accent_soft};
        color: {accent};
    }}

    /* Scrollbars */
    QScrollBar:vertical {{
        background: transparent;
        width: 10px;
        margin: 0px;
    }}
    QScrollBar::handle:vertical {{
        background: {border};
        min-height: 30px;
        border-radius: 5px;
        margin: 2px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {text_secondary};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
        height: 0px;
        width: 0px;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 10px;
    }}
    QScrollBar::handle:horizontal {{
        background: {border};
        min-width: 30px;
        border-radius: 5px;
        margin: 2px;
    }}
    """
