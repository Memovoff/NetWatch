"""Карточка ключевого показателя для Dashboard."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from ui.components.common import IconTile, make_label
from ui.styles.tokens import LIGHT_TOKENS, ThemeTokens

_TONE_KINDS = {
    "accent": "accent",
    "success": "success",
    "warning": "warning",
    "danger": "danger",
    "neutral": "neutral",
}


class MetricCard(QFrame):
    def __init__(
        self,
        title: str,
        icon_name: str,
        *,
        tone: str = "accent",
        tokens: ThemeTokens = LIGHT_TOKENS,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("role", "card")
        self._tokens = tokens
        self._icon_name = icon_name
        self._tone = tone
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumHeight(106)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(3)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        self.title_label = make_label(title, "metricLabel")
        self.icon_tile = IconTile(icon_name, icon_size=17, tile_size=34)
        top.addWidget(self.title_label, 1, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.icon_tile, 0, Qt.AlignmentFlag.AlignRight)
        layout.addLayout(top)
        layout.addSpacing(4)
        self.value_label = make_label("0", "metricValue")
        layout.addWidget(self.value_label)
        self.caption_label = make_label("", "caption")
        self.caption_label.setWordWrap(True)
        layout.addWidget(self.caption_label)
        self.set_tokens(tokens)

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        color, soft = {
            "accent": (tokens.accent, tokens.accent_soft),
            "success": (tokens.success, tokens.success_soft),
            "warning": (tokens.warning, tokens.warning_soft),
            "danger": (tokens.danger, tokens.danger_soft),
            "neutral": (tokens.neutral, tokens.neutral_soft),
        }[_TONE_KINDS.get(self._tone, "accent")]
        self.icon_tile.set_icon(self._icon_name, color, soft)

    def set_value(self, value: int | str, caption: str = "") -> None:
        self.value_label.setText(str(value))
        self.caption_label.setText(caption)
        self.caption_label.setVisible(bool(caption))
