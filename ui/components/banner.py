"""Информационные баннеры: сведения, предупреждения, ошибки, успех."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QWidget

from ui.components.common import IconTile
from ui.styles.colors import qcolor
from ui.styles.tokens import LIGHT_TOKENS, ThemeTokens


class Banner(QWidget):
    def __init__(
        self,
        kind: str = "info",
        text: str = "",
        *,
        tokens: ThemeTokens = LIGHT_TOKENS,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._kind = kind
        self._background = QColor(0, 0, 0, 0)
        self._border = QColor(0, 0, 0, 0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(11, 9, 12, 9)
        layout.setSpacing(9)
        self._icon = IconTile("info", icon_size=15, tile_size=26)
        self._icon.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._label = QLabel("")
        self._label.setTextFormat(Qt.TextFormat.PlainText)
        self._label.setWordWrap(True)
        self._label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self._label, 1, Qt.AlignmentFlag.AlignVCenter)
        self._apply_style()
        self.set_message(kind, text)

    def _palette(self) -> tuple[QColor, QColor, QColor, str]:
        tokens = self._tokens
        if self._kind == "warning":
            return (
                qcolor(tokens.warning),
                qcolor(tokens.warning_soft),
                qcolor(tokens.warning, 0.32),
                "alert",
            )
        if self._kind == "danger":
            return (
                qcolor(tokens.danger),
                qcolor(tokens.danger_soft),
                qcolor(tokens.danger, 0.32),
                "alert",
            )
        if self._kind == "success":
            return (
                qcolor(tokens.success),
                qcolor(tokens.success_soft),
                qcolor(tokens.success, 0.32),
                "check",
            )
        return (
            qcolor(tokens.accent),
            qcolor(tokens.accent_soft),
            qcolor(tokens.accent, 0.28),
            "info",
        )

    def _apply_style(self) -> None:
        foreground, background, border, icon_name = self._palette()
        self._background = background
        self._border = border
        self._icon.set_icon(
            icon_name,
            foreground.name(),
            f"rgba({foreground.red()}, {foreground.green()}, {foreground.blue()}, 0.14)",
        )
        self._label.setStyleSheet(f"color: {self._tokens.text}; font-size: 12px; background: transparent;")
        self.update()

    def set_message(self, kind: str, text: str, *, visible: bool | None = None) -> None:
        self._kind = kind
        self._label.setText(text)
        self._apply_style()
        self.setVisible(bool(text) if visible is None else visible)

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._apply_style()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        painter.setPen(self._border)
        painter.setBrush(self._background)
        painter.drawRoundedRect(rect, 10, 10)
        painter.end()
