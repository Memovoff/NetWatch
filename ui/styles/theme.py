"""Темизация Qt: таблица стилей из дизайн-токенов и менеджер темы."""

from __future__ import annotations

from string import Template

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from ui.styles import icons
from ui.styles.tokens import DARK_TOKENS, LIGHT_TOKENS, ThemeTokens, tokens_for

_QSS_TEMPLATE = Template(
    """
* { outline: none; }

QWidget {
    color: $text;
    font-family: "Segoe UI Variable Text", "Segoe UI", "Inter", "Arial";
    font-size: 13px;
}

QMainWindow, QDialog { background: $bg; }

QToolTip {
    background: $tooltip_bg;
    color: $tooltip_text;
    border: 1px solid $tooltip_border;
    border-radius: 6px;
    padding: 6px 9px;
    font-size: 12px;
}

QFrame[role="sidebar"] {
    background: $sidebar;
    border: none;
    border-right: 1px solid $border;
}

QFrame[role="card"] {
    background: $surface;
    border: 1px solid $border;
    border-radius: 14px;
}

QFrame[role="subcard"] {
    background: $surface_secondary;
    border: 1px solid $border;
    border-radius: 10px;
}

QFrame[role="divider"] {
    background: $border;
    border: none;
    max-height: 1px;
    min-height: 1px;
}

QFrame[role="segmented"] {
    background: $surface_secondary;
    border: 1px solid $border;
    border-radius: 10px;
}

QFrame[role="fieldRow"] {
    background: transparent;
    border: none;
    border-bottom: 1px solid $border;
}

QLabel { background: transparent; }

QLabel[role="pageTitle"] {
    font-family: "Segoe UI Variable Display", "Segoe UI Variable Text", "Segoe UI", "Arial";
    font-size: 28px;
    font-weight: 700;
    color: $text;
}

QLabel[role="pageSubtitle"] {
    font-size: 13px;
    color: $text_secondary;
}

QLabel[role="sectionTitle"] {
    font-family: "Segoe UI Variable Display", "Segoe UI Variable Text", "Segoe UI", "Arial";
    font-size: 16px;
    font-weight: 600;
    color: $text;
}

QLabel[role="cardTitle"] {
    font-size: 14px;
    font-weight: 600;
    color: $text;
}

QLabel[role="metricValue"] {
    font-family: "Segoe UI Variable Display", "Segoe UI Variable Text", "Segoe UI", "Arial";
    font-size: 32px;
    font-weight: 700;
    color: $text;
}

QLabel[role="metricLabel"] {
    font-size: 12px;
    font-weight: 500;
    color: $text_secondary;
}

QLabel[role="secondary"] { color: $text_secondary; font-size: 13px; }
QLabel[role="caption"] { color: $text_secondary; font-size: 12px; }
QLabel[role="tertiary"] { color: $text_tertiary; font-size: 12px; }
QLabel[role="fieldLabel"] { color: $text_secondary; font-size: 12px; }
QLabel[role="value"] { color: $text; font-size: 13px; font-weight: 500; }
QLabel[role="mono"] {
    font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
    font-size: 12px;
    color: $text;
}
QLabel[role="brand"] {
    font-family: "Segoe UI Variable Display", "Segoe UI Variable Text", "Segoe UI", "Arial";
    font-size: 18px;
    font-weight: 700;
    color: $text;
}
QLabel[role="sidebarSection"] {
    font-size: 10px;
    font-weight: 700;
    color: $text_tertiary;
    letter-spacing: 1.4px;
    padding-left: 10px;
}
QLabel[role="navSub"] { color: $text_secondary; font-size: 12px; }
QLabel[role="formError"] { color: $danger; font-size: 12px; }
QLabel[role="formHint"] { color: $text_secondary; font-size: 12px; }

QPushButton {
    background: $surface;
    border: 1px solid $border_strong;
    border-radius: 8px;
    padding: 7px 14px;
    min-height: 20px;
    color: $text;
    font-weight: 500;
}
QPushButton:hover { background: $row_hover; }
QPushButton:pressed { background: $surface_secondary; }
QPushButton:disabled {
    color: $text_tertiary;
    background: $surface_secondary;
    border-color: $border;
}
QPushButton:focus { border: 1px solid $accent; }

QPushButton[variant="primary"] {
    background: $accent;
    border: 1px solid $accent;
    color: $on_accent;
    font-weight: 600;
}
QPushButton[variant="primary"]:hover { background: $accent_hover; border-color: $accent_hover; }
QPushButton[variant="primary"]:pressed { background: $accent_pressed; border-color: $accent_pressed; }
QPushButton[variant="primary"]:disabled {
    background: $accent_disabled;
    border-color: $accent_disabled;
    color: $on_accent_disabled;
}

QPushButton[variant="secondary"] { background: $surface; }
QPushButton[variant="secondary"]:hover { background: $row_hover; }

QPushButton[variant="ghost"] {
    background: transparent;
    border: 1px solid transparent;
    color: $accent;
    padding: 6px 8px;
}
QPushButton[variant="ghost"]:hover { background: $accent_soft; }
QPushButton[variant="ghost"]:pressed { background: $accent_border; }
QPushButton[variant="ghost"]:disabled { background: transparent; color: $text_tertiary; }
QPushButton[variant="ghost"]:focus { border: 1px solid $accent_border; }

QPushButton[variant="danger"] {
    background: transparent;
    border: 1px solid $danger;
    color: $danger;
}
QPushButton[variant="danger"]:hover { background: $danger_soft; }
QPushButton[variant="danger"]:pressed { background: $danger_soft; }
QPushButton[variant="danger"]:disabled {
    color: $text_tertiary;
    border-color: $border;
    background: transparent;
}

QPushButton[variant="dangerSolid"] {
    background: $danger;
    border: 1px solid $danger;
    color: $on_accent;
    font-weight: 600;
}
QPushButton[variant="dangerSolid"]:hover { background: $danger_hover; border-color: $danger_hover; }
QPushButton[variant="dangerSolid"]:disabled {
    background: $accent_disabled;
    border-color: $accent_disabled;
    color: $on_accent_disabled;
}

QPushButton[variant="icon"] {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 6px;
    min-height: 0;
}
QPushButton[variant="icon"]:hover { background: $surface_secondary; }
QPushButton[variant="icon"]:pressed { background: $border; }

QPushButton[variant="segment"] {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 6px 13px;
    color: $text_secondary;
    font-weight: 500;
    min-height: 20px;
}
QPushButton[variant="segment"]:hover { color: $text; background: $surface_hover; }
QPushButton[variant="segment"]:checked {
    background: $surface;
    border: 1px solid $border;
    color: $text;
    font-weight: 600;
}
QPushButton[variant="segment"]:disabled { color: $text_tertiary; }

QPushButton[nav="true"] {
    background: transparent;
    border: none;
    border-radius: 8px;
    padding: 8px 10px;
    text-align: left;
    color: $text;
    font-size: 13px;
    font-weight: 500;
    min-height: 20px;
}
QPushButton[nav="true"]:hover { background: $sidebar_hover; }
QPushButton[nav="true"][active="true"] {
    background: $sidebar_active;
    color: $sidebar_active_text;
    font-weight: 600;
}

QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QComboBox {
    background: $input_bg;
    border: 1px solid $input_border;
    border-radius: 8px;
    padding: 7px 10px;
    color: $text;
    selection-background-color: $accent;
    selection-color: $on_accent;
    min-height: 20px;
}
QLineEdit:hover, QTextEdit:hover, QPlainTextEdit:hover, QSpinBox:hover, QComboBox:hover {
    border-color: $border_strong;
}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QComboBox:focus {
    border: 1px solid $accent;
}
QLineEdit:disabled, QTextEdit:disabled, QPlainTextEdit:disabled, QSpinBox:disabled, QComboBox:disabled {
    background: $surface_secondary;
    color: $text_tertiary;
    border-color: $border;
}
QLineEdit[error="true"] { border: 1px solid $danger; }

QComboBox { padding-right: 28px; }
QComboBox::drop-down {
    border: none;
    width: 28px;
    subcontrol-origin: padding;
    subcontrol-position: center right;
}
QComboBox::down-arrow { image: url("$chevron_icon"); width: 12px; height: 12px; }
QComboBox::down-arrow:disabled { image: url("$chevron_disabled"); }
QComboBox QAbstractItemView {
    background: $surface;
    border: 1px solid $border;
    border-radius: 8px;
    padding: 4px;
    outline: none;
    color: $text;
    selection-background-color: $accent_soft;
    selection-color: $text;
}
QComboBox QAbstractItemView::item { padding: 6px 8px; min-height: 22px; border-radius: 6px; }

QSpinBox::up-button, QSpinBox::down-button { width: 0px; height: 0px; border: none; }

QCheckBox { spacing: 8px; color: $text; }
QCheckBox::indicator {
    width: 17px;
    height: 17px;
    border-radius: 5px;
    border: 1px solid $border_strong;
    background: $input_bg;
}
QCheckBox::indicator:hover { border-color: $accent; }
QCheckBox::indicator:checked {
    background: $accent;
    border-color: $accent;
    image: url("$check_icon");
}
QCheckBox::indicator:disabled { background: $surface_secondary; border-color: $border; }

QRadioButton { spacing: 8px; color: $text; }
QRadioButton::indicator { width: 16px; height: 16px; }

QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }

QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px 1px 2px 1px;
}
QScrollBar::handle:vertical {
    background: $scrollbar;
    border-radius: 4px;
    min-height: 28px;
    margin: 0 2px;
}
QScrollBar::handle:vertical:hover { background: $scrollbar_hover; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
    background: transparent;
    border: none;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal {
    background: transparent;
    height: 10px;
    margin: 1px 2px 1px 2px;
}
QScrollBar::handle:horizontal {
    background: $scrollbar;
    border-radius: 4px;
    min-width: 28px;
    margin: 2px 0;
}
QScrollBar::handle:horizontal:hover { background: $scrollbar_hover; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
    background: transparent;
    border: none;
}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }

QTableView, QTableWidget {
    background: $surface;
    alternate-background-color: $surface;
    border: none;
    gridline-color: transparent;
    selection-background-color: $row_selected;
    selection-color: $text;
    outline: none;
    font-size: 13px;
}
QTableView::item, QTableWidget::item {
    border: none;
    border-bottom: 1px solid $border;
    padding: 0px 8px;
}
QTableView::item:selected, QTableWidget::item:selected {
    background: $row_selected;
    color: $text;
}
QHeaderView { background: transparent; border: none; }
QHeaderView::section {
    background: $header_bg;
    color: $text_secondary;
    border: none;
    border-bottom: 1px solid $border;
    padding: 9px 8px;
    font-size: 11px;
    font-weight: 600;
}
QHeaderView::section:first { border-top-left-radius: 0px; }
QHeaderView::section:last { border-top-right-radius: 0px; }
QTableCornerButton::section { background: $header_bg; border: none; border-bottom: 1px solid $border; }

QProgressBar {
    background: $surface_secondary;
    border: none;
    border-radius: 4px;
    min-height: 8px;
    max-height: 8px;
    text-align: center;
    color: transparent;
}
QProgressBar::chunk { background: $accent; border-radius: 4px; }

QMenu {
    background: $surface;
    border: 1px solid $border;
    border-radius: 10px;
    padding: 6px;
}
QMenu::item {
    padding: 7px 28px 7px 12px;
    border-radius: 6px;
    color: $text;
}
QMenu::item:selected { background: $accent_soft; color: $accent; }
QMenu::item:disabled { color: $text_tertiary; }
QMenu::separator { height: 1px; background: $border; margin: 5px 6px; }

QSplitter::handle { background: transparent; }

QListWidget {
    background: $surface;
    border: none;
    outline: none;
}
QListWidget::item { border-radius: 8px; padding: 8px; color: $text; }
QListWidget::item:selected { background: $accent_soft; color: $text; }
QListWidget::item:hover { background: $row_hover; }
"""
)


def build_stylesheet(tokens: ThemeTokens) -> str:
    values: dict[str, object] = tokens.as_dict()
    values["check_icon"] = icons.ensure_png_asset("check", "#ffffff", 12, filled=False, stroke_width=3.0)
    values["chevron_icon"] = icons.ensure_png_asset(
        "chevron-down", tokens.text_secondary, 12, stroke_width=2.2
    )
    values["chevron_disabled"] = icons.ensure_png_asset(
        "chevron-down", tokens.text_tertiary, 12, stroke_width=2.2
    )
    return _QSS_TEMPLATE.substitute(values)


class ThemeManager(QObject):
    theme_changed = Signal(object)

    def __init__(self, application: QApplication) -> None:
        super().__init__()
        self._application = application
        self._tokens: ThemeTokens = LIGHT_TOKENS
        self.reduce_motion = False

    @property
    def tokens(self) -> ThemeTokens:
        return self._tokens

    def apply_theme(self, name: str, *, force: bool = False) -> ThemeTokens:
        tokens = tokens_for(name)
        if not force and tokens.name == self._tokens.name and self._application.styleSheet():
            return tokens
        self._tokens = tokens
        self._application.setStyleSheet(build_stylesheet(tokens))
        self.theme_changed.emit(tokens)
        return tokens

    def set_reduce_motion(self, enabled: bool) -> None:
        self.reduce_motion = bool(enabled)

    def duration(self, milliseconds: int) -> int:
        return 0 if self.reduce_motion else milliseconds


__all__ = ["DARK_TOKENS", "LIGHT_TOKENS", "ThemeManager", "build_stylesheet"]
