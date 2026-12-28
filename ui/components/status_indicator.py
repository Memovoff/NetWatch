"""Индикатор статуса в виде компактной пилюли с цветной точкой."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPaintEvent
from PySide6.QtWidgets import QSizePolicy, QWidget

from app.constants import STATUS_LABELS
from ui.styles.colors import qcolor
from ui.styles.tokens import LIGHT_TOKENS, ThemeTokens


def status_color(status: str, tokens: ThemeTokens) -> QColor:
    if status == "online":
        return qcolor(tokens.success)
    if status == "unreachable":
        return qcolor(tokens.warning)
    if status == "offline":
        return qcolor(tokens.danger)
    return qcolor(tokens.neutral)


class StatusPill(QWidget):
    def __init__(self, status: str = "unknown", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._status = status
        self._tokens = LIGHT_TOKENS
        self._label = STATUS_LABELS.get(status, status)
        self._font = self.font()
        self._font.setPixelSize(12)
        self._font.setWeight(self._font.Weight.Medium)
        self.setFont(self._font)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_status(self, status: str) -> None:
        self._status = status
        self._label = STATUS_LABELS.get(status, status)
        self.updateGeometry()
        self.update()

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def sizeHint(self) -> QSize:
        metrics = QFontMetrics(self._font)
        width = metrics.horizontalAdvance(self._label) + 30
        return QSize(width, 24)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(0, 0, -1, -1)
        tokens = self._tokens
        background: QColor
        foreground: QColor
        dot: QColor
        if self._status == "online":
            background = qcolor(tokens.success_soft)
            foreground = qcolor(tokens.text)
            dot = qcolor(tokens.success)
        elif self._status == "unreachable":
            background = qcolor(tokens.warning_soft)
            foreground = qcolor(tokens.text)
            dot = qcolor(tokens.warning)
        elif self._status == "offline":
            background = qcolor(tokens.danger_soft)
            foreground = qcolor(tokens.text)
            dot = qcolor(tokens.danger)
        else:
            background = qcolor(tokens.neutral_soft)
            foreground = qcolor(tokens.text_secondary)
            dot = qcolor(tokens.neutral)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(background)
        painter.drawRoundedRect(rect, 12, 12)
        painter.setBrush(dot)
        painter.drawEllipse(9, rect.center().y() - 3, 6, 6)
        painter.setPen(foreground)
        painter.setFont(self._font)
        text_rect = rect.adjusted(21, 0, -8, 0)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._label)
        painter.end()
