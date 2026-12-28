"""Небольшие переиспользуемые элементы интерфейса."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ui.styles import icons


def set_property(widget: QWidget, name: str, value: object) -> None:
    if widget.property(name) == value:
        return
    widget.setProperty(name, value)
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def make_label(text: str = "", role: str = "") -> QLabel:
    label = QLabel(text)
    # Имена, hostname и заметки могут прийти из сети: QLabel не должен трактовать их как HTML.
    label.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        label.setProperty("role", role)
    return label


class WrappingLabel(QLabel):
    """QLabel с переносом слов и пересчётом высоты под текущую ширину.

    Внутри QScrollArea обычный QLabel с wordWrap иногда получает заниженную высоту
    (особенно при изменении ширины окна и масштаба DPI), из-за чего строки наезжают
    друг на друга. Здесь минимальная высота явно пересчитывается через heightForWidth
    при изменении текста, ширины и показе виджета.
    """

    def __init__(self, text: str = "", role: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        if role:
            self.setProperty("role", role)
        self.setWordWrap(True)
        self.setMinimumWidth(24)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self._required_height = 0
        self._syncing = False
        super().setText(text)
        self._sync_height()

    def setText(self, text: str) -> None:
        super().setText(text)
        self._sync_height()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._sync_height()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._sync_height()

    def _sync_height(self) -> None:
        if self._syncing:
            return
        width = self.width()
        if width <= 0:
            return
        self._syncing = True
        try:
            self.ensurePolished()
            previous = self.minimumHeight()
            # QLabel.heightForWidth учитывает текущий minimumHeight, поэтому перед пересчётом
            # его нужно сбросить — иначе завышенная высота «застревает» навсегда.
            if previous > 0:
                self.setMinimumHeight(0)
            required = self.heightForWidth(width)
            if required <= 0:
                required = self.sizeHint().height()
            required = max(required, 14)
            self._required_height = required
            self.setMinimumHeight(required)
        finally:
            self._syncing = False


def make_card(parent: QWidget | None = None) -> QFrame:
    card = QFrame(parent)
    card.setProperty("role", "card")
    return card


def make_divider() -> QFrame:
    line = QFrame()
    line.setProperty("role", "divider")
    line.setFixedHeight(1)
    line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return line


class IconTile(QLabel):
    def __init__(
        self,
        name: str,
        *,
        color: str = "#007AFF",
        background: str = "rgba(0, 122, 255, 0.10)",
        icon_size: int = 18,
        tile_size: int = 36,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tile_size = tile_size
        self._icon_size = icon_size
        self.setFixedSize(tile_size, tile_size)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set_icon(name, color, background)

    def set_icon(self, name: str, color: str, background: str) -> None:
        self.setPixmap(icons.pixmap(name, color, self._icon_size))
        radius = max(8, int(self._tile_size * 0.3))
        self.setStyleSheet(f"background: {background}; border-radius: {radius}px; border: none;")


class PageHeader(QWidget):
    def __init__(self, title: str, subtitle: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(4)
        self.title_label = make_label(title, "pageTitle")
        self.subtitle_label = WrappingLabel(subtitle, "pageSubtitle")
        self.subtitle_label.setVisible(bool(subtitle))
        text_layout.addWidget(self.title_label)
        text_layout.addWidget(self.subtitle_label)
        layout.addLayout(text_layout, 1)

        self._actions = QHBoxLayout()
        self._actions.setContentsMargins(0, 0, 0, 0)
        self._actions.setSpacing(8)
        self._actions.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(self._actions)

    def add_action(self, widget: QWidget) -> None:
        self._actions.addWidget(widget)

    def set_subtitle(self, text: str) -> None:
        self.subtitle_label.setText(text)
        self.subtitle_label.setVisible(bool(text))


class InfoRow(QWidget):
    def __init__(
        self,
        label: str,
        value: str = "—",
        *,
        selectable: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(12)
        self.name_label = make_label(label, "fieldLabel")
        self.name_label.setFixedWidth(112)
        self.name_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.value_label = WrappingLabel(value, "value")
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        if selectable:
            self.value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.name_label)
        layout.addWidget(self.value_label, 1)

    def set_value(self, value: str) -> None:
        self.value_label.setText(value)


class SectionHeader(QWidget):
    def __init__(
        self,
        title: str,
        subtitle: str = "",
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(2)
        self.title_label = make_label(title, "sectionTitle")
        self.subtitle_label = make_label(subtitle, "caption")
        self.subtitle_label.setVisible(bool(subtitle))
        text_layout.addWidget(self.title_label)
        text_layout.addWidget(self.subtitle_label)
        layout.addLayout(text_layout, 1)
        self.actions_layout = QHBoxLayout()
        self.actions_layout.setSpacing(6)
        self.actions_layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(self.actions_layout)

    def add_action(self, widget: QWidget) -> None:
        self.actions_layout.addWidget(widget)
