"""Dark theme (QSS) + application palette."""

from __future__ import annotations

DARK_QSS = """
/* ---- base ---- */
QMainWindow, QDialog, QWidget#page {
    background-color: #1e1f24;
    color: #e8eaed;
    font-size: 13px;
}
QWidget {
    color: #e8eaed;
    font-family: "Segoe UI", "Inter", system-ui, sans-serif;
    font-size: 13px;
}
QToolTip {
    background-color: #34363d;
    color: #e8eaed;
    border: 1px solid #44474d;
    padding: 4px 6px;
    font-size: 12px;
}

/* ---- toolbar ---- */
QToolBar {
    background-color: #26272e;
    border: none;
    spacing: 4px;
    padding: 5px 8px;
}
QToolButton {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 6px 11px;
    color: #e8eaed;
    font-weight: 600;
}
QToolButton:hover { background-color: #2f3138; border-color: #3c3f46; }
QToolButton:pressed { background-color: #16171b; }
QToolButton:disabled { color: #6b6e75; }

/* ---- table ---- */
QTableWidget {
    background-color: #17181c;
    alternate-background-color: #1b1c21;
    gridline-color: #26272e;
    border: none;
    selection-background-color: #2f5fa8;
    selection-color: #ffffff;
    outline: none;
}
QTableWidget::item {
    padding: 4px 6px;
    border: none;
}
QHeaderView::section {
    background-color: #26272e;
    color: #9aa0a6;
    border: none;
    border-right: 1px solid #17181c;
    border-bottom: 1px solid #17181c;
    padding: 7px 8px;
    font-weight: 600;
    font-size: 12px;
}
QHeaderView::section:hover { background-color: #2d2f36; }

/* ---- buttons ---- */
QPushButton {
    background-color: #2f7de1;
    color: #ffffff;
    border: none;
    border-radius: 6px;
    padding: 7px 18px;
    font-weight: 600;
}
QPushButton:hover { background-color: #3d8bf0; }
QPushButton:pressed { background-color: #2669c4; }
QPushButton:disabled { background-color: #33353c; color: #7c7f86; }
QPushButton#secondary {
    background-color: #34363d;
    color: #e8eaed;
    font-weight: 500;
}
QPushButton#secondary:hover { background-color: #3f424a; }
QPushButton#secondary:pressed { background-color: #2b2d33; }
QPushButton#danger {
    background-color: transparent;
    color: #ff7a70;
    border: 1px solid #6b3632;
    font-weight: 500;
}
QPushButton#danger:hover { background-color: #43241f; }

/* ---- inputs ---- */
QLineEdit, QSpinBox, QDoubleSpinBox, QTextEdit, QPlainTextEdit, QComboBox {
    background-color: #14151a;
    border: 1px solid #34363d;
    border-radius: 6px;
    padding: 6px 9px;
    selection-background-color: #2f5fa8;
    selection-color: #ffffff;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus {
    border-color: #2f7de1;
}
QLineEdit:disabled, QSpinBox:disabled { color: #7c7f86; background-color: #1a1b20; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox::down-arrow {
    image: none;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid #9aa0a6;
    margin-right: 8px;
}
QComboBox QAbstractItemView {
    background-color: #26272e;
    border: 1px solid #34363d;
    selection-background-color: #2f5fa8;
    selection-color: #ffffff;
    outline: none;
}

/* ---- checkbox / radio ---- */
QCheckBox, QRadioButton { spacing: 8px; background: transparent; }
QCheckBox::indicator, QRadioButton::indicator {
    width: 16px; height: 16px;
    border: 1px solid #44474d;
    background-color: #14151a;
}
QCheckBox::indicator { border-radius: 4px; }
QRadioButton::indicator { border-radius: 9px; }
QCheckBox::indicator:checked, QRadioButton::indicator:checked {
    background-color: #2f7de1;
    border-color: #2f7de1;
}
QCheckBox::indicator:hover, QRadioButton::indicator:hover { border-color: #2f7de1; }

/* ---- tabs ---- */
QTabWidget::pane {
    border: 1px solid #34363d;
    background-color: #1e1f24;
    top: -1px;
}
QTabBar::tab {
    background-color: #26272e;
    color: #9aa0a6;
    padding: 8px 18px;
    border: 1px solid #34363d;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    margin-right: 3px;
}
QTabBar::tab:selected {
    background-color: #1e1f24;
    color: #4da3ff;
    font-weight: 600;
}
QTabBar::tab:hover:!selected { color: #e8eaed; }

/* ---- menus ---- */
QMenuBar {
    background-color: #26272e;
    border-bottom: 1px solid #17181c;
    padding: 2px 6px;
}
QMenuBar::item { padding: 5px 10px; border-radius: 4px; background: transparent; }
QMenuBar::item:selected { background-color: #2f3138; }
QMenu {
    background-color: #26272e;
    border: 1px solid #34363d;
    border-radius: 8px;
    padding: 5px;
}
QMenu::item {
    padding: 7px 26px 7px 14px;
    border-radius: 4px;
    margin: 1px 2px;
}
QMenu::item:selected { background-color: #2f7de1; color: #ffffff; }
QMenu::item:disabled { color: #6b6e75; }
QMenu::separator { height: 1px; background-color: #34363d; margin: 5px 8px; }

/* ---- status bar ---- */
QStatusBar {
    background-color: #26272e;
    border-top: 1px solid #17181c;
    color: #9aa0a6;
}
QStatusBar::item { border: none; }

/* ---- progress ---- */
QProgressBar {
    background-color: #14151a;
    border: none;
    border-radius: 4px;
    text-align: center;
    color: #e8eaed;
    font-size: 11px;
    min-height: 15px;
    max-height: 15px;
}
QProgressBar::chunk {
    background-color: #2f7de1;
    border-radius: 4px;
}
QProgressBar[state="complete"]::chunk { background-color: #2ea86a; }
QProgressBar[state="error"]::chunk { background-color: #d4553f; }

/* ---- scrollbars ---- */
QScrollBar:vertical {
    background-color: #17181c;
    width: 12px;
    margin: 0;
    border: none;
}
QScrollBar::handle:vertical {
    background-color: #3a3d44;
    border-radius: 6px;
    min-height: 32px;
    margin: 2px;
}
QScrollBar::handle:vertical:hover { background-color: #4a4e56; }
QScrollBar:horizontal {
    background-color: #17181c;
    height: 12px;
    margin: 0;
    border: none;
}
QScrollBar::handle:horizontal {
    background-color: #3a3d44;
    border-radius: 6px;
    min-width: 32px;
    margin: 2px;
}
QScrollBar::handle:horizontal:hover { background-color: #4a4e56; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }

/* ---- misc ---- */
QSplitter::handle { background-color: #26272e; }
QLabel#title { font-size: 17px; font-weight: 700; color: #ffffff; }
QLabel#hint { color: #9aa0a6; font-size: 12px; }
QLabel#ok { color: #2ea86a; font-weight: 600; }
QLabel#bad { color: #ff7a70; font-weight: 600; }
QFrame#divider { background-color: #34363d; max-height: 1px; border: none; }
QMessageBox { background-color: #1e1f24; }
QMessageBox QLabel { color: #e8eaed; font-size: 13px; }
QScrollArea { border: none; background: transparent; }
QGroupBox {
    border: 1px solid #34363d;
    border-radius: 8px;
    margin-top: 14px;
    padding-top: 8px;
    font-weight: 600;
    color: #9aa0a6;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
}
"""
