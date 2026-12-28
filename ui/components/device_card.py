"""Компактная строка устройства для списков на Dashboard."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QEnterEvent, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from app.constants import TYPE_LABELS
from database.models import Device
from ui.components.common import IconTile, make_label
from ui.components.status_indicator import StatusPill
from ui.formatting import escape_tooltip
from ui.styles.colors import qcolor
from ui.styles.tokens import LIGHT_TOKENS, ThemeTokens

TYPE_ICONS: dict[str, str] = {
    "router": "router",
    "computer": "computer",
    "smartphone": "smartphone",
    "printer": "printer",
    "smart_tv": "smart_tv",
    "iot": "iot",
    "unknown": "unknown",
}


def icon_for_type(device_type: str) -> str:
    return TYPE_ICONS.get(device_type, "unknown")


class DeviceListItem(QWidget):
    clicked = Signal(int)

    def __init__(self, tokens: ThemeTokens = LIGHT_TOKENS, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._device_id: int | None = None
        self._hovered = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(56)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(11)

        self.icon_tile = IconTile("unknown", icon_size=17, tile_size=36)
        layout.addWidget(self.icon_tile, 0, Qt.AlignmentFlag.AlignVCenter)

        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(1)
        self.name_label = make_label("", "value")
        self.name_label.setStyleSheet("font-size: 13px; font-weight: 600;")
        self.meta_label = make_label("", "caption")
        text_layout.addWidget(self.name_label)
        text_layout.addWidget(self.meta_label)
        layout.addLayout(text_layout, 1)

        self.status_pill = StatusPill("unknown")
        layout.addWidget(self.status_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        self.set_tokens(tokens)

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.status_pill.set_tokens(tokens)
        self.icon_tile.set_icon("unknown", tokens.accent, tokens.accent_soft)
        self.update()

    def set_device(self, device: Device) -> None:
        self._device_id = device.id
        name = device.custom_name or device.hostname or device.vendor or device.ip_address
        self.name_label.setText(name)
        self.name_label.setToolTip(escape_tooltip(name))
        vendor = device.vendor or TYPE_LABELS.get(device.device_type, "Тип не определён")
        self.meta_label.setText(f"{device.ip_address}  ·  {vendor}")
        self.status_pill.set_status(device.status)
        self.icon_tile.set_icon(
            icon_for_type(device.device_type), self._tokens.accent, self._tokens.accent_soft
        )

    def enterEvent(self, event: QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: object) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
            and self._device_id is not None
        ):
            self.clicked.emit(self._device_id)
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(qcolor(self._tokens.surface_secondary))
            painter.drawRoundedRect(self.rect().adjusted(0, 1, -1, -1), 9, 9)
        painter.end()
