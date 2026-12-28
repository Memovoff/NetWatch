"""Поле поиска с ведущей иконкой и кнопкой очистки."""

from __future__ import annotations

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QLineEdit, QWidget

from ui.styles import icons
from ui.styles.tokens import LIGHT_TOKENS, ThemeTokens


class SearchField(QLineEdit):
    def __init__(self, placeholder: str = "Поиск", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setClearButtonEnabled(False)
        self.setMinimumWidth(240)
        self._tokens = LIGHT_TOKENS
        self._search_action = QAction(self)
        self._search_action.setEnabled(False)
        self.addAction(self._search_action, QLineEdit.ActionPosition.LeadingPosition)
        self._clear_action = QAction(self)
        self._clear_action.setToolTip("Очистить")
        self._clear_action.triggered.connect(self.clear)
        self.addAction(self._clear_action, QLineEdit.ActionPosition.TrailingPosition)
        self.textChanged.connect(self._update_clear_visibility)
        self.apply_tokens(self._tokens)

    def apply_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._search_action.setIcon(icons.icon("search", tokens.text_secondary, 16))
        self._clear_action.setIcon(icons.icon("x", tokens.text_secondary, 14))
        self._update_clear_visibility(self.text())

    def _update_clear_visibility(self, text: str) -> None:
        self._clear_action.setVisible(bool(text))
