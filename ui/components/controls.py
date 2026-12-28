"""Составные элементы управления: переключатель и сегментированный выбор."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import (
    QEasingCurve,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from ui.styles.colors import qcolor
from ui.styles.tokens import LIGHT_TOKENS, ThemeTokens


class ToggleSwitch(QAbstractButton):
    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(42, 24)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._tokens = LIGHT_TOKENS
        self._offset = 1.0 if checked else 0.0
        self._reduce_motion = False
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(150)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._on_animation_value)
        self.toggled.connect(self._animate_toggle)

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def set_reduce_motion(self, enabled: bool) -> None:
        self._reduce_motion = enabled

    def set_checked_silently(self, checked: bool) -> None:
        self.blockSignals(True)
        self.setChecked(checked)
        self.blockSignals(False)
        self._animation.stop()
        self._offset = 1.0 if checked else 0.0
        self.update()

    def _animate_toggle(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        if self._reduce_motion:
            self._offset = target
            self.update()
            return
        self._animation.stop()
        self._animation.setStartValue(self._offset)
        self._animation.setEndValue(target)
        self._animation.start()

    def _on_animation_value(self, value: object) -> None:
        self._offset = float(value)  # type: ignore[arg-type]
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(42, 24)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        tokens = self._tokens
        track = QRectF(1.0, 3.0, self.width() - 2.0, self.height() - 6.0)
        radius = track.height() / 2.0
        track_color = qcolor(tokens.accent) if self.isChecked() else qcolor(tokens.border_strong)
        if not self.isEnabled():
            track_color.setAlphaF(0.45)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_color)
        painter.drawRoundedRect(track, radius, radius)
        knob_radius = radius - 2.0
        left = track.left() + 2.0 + knob_radius
        right = track.right() - 2.0 - knob_radius
        center = QPointF(left + (right - left) * self._offset, track.center().y())
        painter.setBrush(QColor(255, 255, 255))
        painter.drawEllipse(center, knob_radius, knob_radius)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            focus_color = qcolor(tokens.accent, 0.45)
            painter.setPen(focus_color)
            painter.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0), 11, 11)
        painter.end()


class SegmentedControl(QFrame):
    value_changed = Signal(str)

    def __init__(
        self,
        options: Sequence[tuple[str, str]],
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("role", "segmented")
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for value, label in options:
            button = QPushButton(label)
            button.setCheckable(True)
            button.setProperty("variant", "segment")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, item=value: self._on_clicked(item))
            self._group.addButton(button)
            self._buttons[value] = button
            layout.addWidget(button)
        if options:
            self._buttons[options[0][0]].setChecked(True)
        self._value = options[0][0] if options else ""

    def _on_clicked(self, value: str) -> None:
        if value != self._value:
            self._value = value
            self.value_changed.emit(value)

    def value(self) -> str:
        return self._value

    def set_value(self, value: str, *, emit: bool = False) -> None:
        if value not in self._buttons:
            return
        if value == self._value and self._buttons[value].isChecked():
            return
        self._value = value
        self._buttons[value].setChecked(True)
        if emit:
            self.value_changed.emit(value)

    def set_options_enabled(self, enabled: bool) -> None:
        for button in self._buttons.values():
            button.setEnabled(enabled)
