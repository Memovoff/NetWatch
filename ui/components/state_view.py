"""Состояния загрузки, пустого списка и ошибки; индикатор загрузки."""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QHideEvent, QPainter, QPaintEvent, QPen, QShowEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ui.components.common import IconTile, make_label
from ui.styles.colors import qcolor
from ui.styles.tokens import LIGHT_TOKENS, ThemeTokens


class Spinner(QWidget):
    def __init__(self, diameter: int = 36, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._diameter = diameter
        self._angle = 0.0
        self._tokens = LIGHT_TOKENS
        self._reduce_motion = False
        self.setFixedSize(diameter, diameter)
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._advance)

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def set_reduce_motion(self, enabled: bool) -> None:
        self._reduce_motion = enabled
        if enabled:
            self._timer.stop()
        elif self.isVisible():
            self._timer.start()
        self.update()

    def start(self) -> None:
        if not self._reduce_motion:
            self._timer.start()
        self.update()

    def stop(self) -> None:
        self._timer.stop()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._reduce_motion:
            self._timer.start()

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self._timer.stop()

    def _advance(self) -> None:
        self._angle = (self._angle + 16.0) % 360.0
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        margin = 4.0
        rect = QRectF(margin, margin, self.width() - 2 * margin, self.height() - 2 * margin)
        track_pen = QPen(qcolor(self._tokens.border), 3.0)
        track_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(track_pen)
        painter.drawArc(rect, 0, 360 * 16)
        accent_pen = QPen(qcolor(self._tokens.accent), 3.0)
        accent_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(accent_pen)
        painter.translate(self.rect().center())
        painter.rotate(self._angle)
        painter.translate(-self.rect().center())
        painter.drawArc(rect, 90 * 16, -250 * 16)
        painter.end()


class StateView(QWidget):
    action_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = LIGHT_TOKENS
        self._kind = "empty"
        self._icon_name = "info"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(8)
        layout.addStretch(1)

        visual_layout = QHBoxLayout()
        visual_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.spinner = Spinner(38)
        self.spinner.setVisible(False)
        self.icon_tile = IconTile(
            "info",
            color=LIGHT_TOKENS.text_secondary,
            background=LIGHT_TOKENS.neutral_soft,
            icon_size=24,
            tile_size=56,
        )
        visual_layout.addWidget(self.spinner)
        visual_layout.addWidget(self.icon_tile)
        layout.addLayout(visual_layout)
        layout.addSpacing(4)

        self.title_label = make_label("", "sectionTitle")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setWordWrap(False)
        self.description_label = make_label("", "secondary")
        self.description_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.description_label.setWordWrap(True)
        # Фиксированная ширина позволяет точно рассчитать высоту перенесённого текста:
        # QLabel с wordWrap в QVBoxLayout иначе может получить заниженную высоту.
        self._description_width = 380
        self.description_label.setFixedWidth(self._description_width)
        self.description_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.description_label, 0, Qt.AlignmentFlag.AlignHCenter)

        self.action_button = QPushButton("")
        self.action_button.setProperty("variant", "primary")
        self.action_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.action_button.clicked.connect(self.action_clicked.emit)
        self.action_button.setVisible(False)
        layout.addSpacing(6)
        layout.addWidget(self.action_button, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(1)

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.spinner.set_tokens(tokens)
        self._apply_visual_style()

    def set_reduce_motion(self, enabled: bool) -> None:
        self.spinner.set_reduce_motion(enabled)

    def set_state(
        self,
        kind: str,
        title: str,
        description: str = "",
        *,
        action_text: str = "",
        icon_name: str | None = None,
    ) -> None:
        self._kind = kind
        if icon_name:
            self._icon_name = icon_name
        elif kind == "error":
            self._icon_name = "alert"
        elif kind == "empty":
            self._icon_name = "info"
        self.title_label.setText(title)
        self.description_label.setText(description)
        if description:
            self.description_label.ensurePolished()
            required_height = self.description_label.heightForWidth(self._description_width)
            self.description_label.setFixedHeight(max(required_height, 18) + 4)
        self.description_label.setVisible(bool(description))
        self.action_button.setText(action_text)
        self.action_button.setVisible(bool(action_text))
        loading = kind == "loading"
        self.spinner.setVisible(loading)
        self.icon_tile.setVisible(not loading)
        if loading:
            self.spinner.start()
        else:
            self.spinner.stop()
            self._apply_visual_style()

    def _apply_visual_style(self) -> None:
        tokens = self._tokens
        if self._kind == "error":
            self.icon_tile.set_icon(self._icon_name, tokens.danger, tokens.danger_soft)
        else:
            self.icon_tile.set_icon(self._icon_name, tokens.accent, tokens.accent_soft)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._kind == "loading" and self.spinner.isVisible():
            self.spinner.start()

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self.spinner.stop()

    def sizeHint(self) -> QSize:
        return QSize(460, 300)
