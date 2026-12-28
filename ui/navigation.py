"""Боковая навигация NetWatch."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.constants import APP_TAGLINE, APP_VERSION
from ui.components.common import make_label, set_property
from ui.formatting import format_interval
from ui.styles import icons
from ui.styles.colors import qcolor
from ui.styles.tokens import LIGHT_TOKENS, ThemeTokens

if TYPE_CHECKING:
    from app.application import AppContext


class LogoMark(QWidget):
    def __init__(self, tokens: ThemeTokens = LIGHT_TOKENS, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self.setFixedSize(28, 28)

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent = qcolor(self._tokens.accent)
        outer = QRectF(3.0, 3.0, 22.0, 22.0)
        faint = QColor(accent)
        faint.setAlphaF(0.22)
        track_pen = QPen(faint, 2.0)
        track_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(track_pen)
        painter.drawEllipse(outer)
        arc_pen = QPen(accent, 2.4)
        arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(arc_pen)
        painter.drawArc(outer, 20 * 16, 150 * 16)
        inner = QRectF(8.5, 8.5, 11.0, 11.0)
        painter.drawArc(inner, 200 * 16, 205 * 16)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawEllipse(QRectF(11.3, 11.3, 5.4, 5.4))
        painter.end()


class _MonitorBadge(QFrame):
    clicked = Signal()

    def __init__(self, tokens: ThemeTokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._enabled = False
        self._busy = False
        self._interval = 30
        self.setObjectName("monitorBadge")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(52)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(11, 8, 9, 8)
        layout.setSpacing(9)
        self._dot = QLabel()
        self._dot.setFixedSize(8, 8)
        layout.addWidget(self._dot, 0, Qt.AlignmentFlag.AlignVCenter)
        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(1)
        self._title = make_label("Мониторинг", "value")
        self._title.setStyleSheet("font-size: 12px; font-weight: 600;")
        self._state = make_label("Выключен", "caption")
        self._state.setStyleSheet("font-size: 11px;")
        text_layout.addWidget(self._title)
        text_layout.addWidget(self._state)
        layout.addLayout(text_layout, 1)
        self._chevron = QLabel()
        self._chevron.setFixedSize(14, 14)
        layout.addWidget(self._chevron, 0, Qt.AlignmentFlag.AlignVCenter)
        self._refresh()

    def set_status(self, enabled: bool, busy: bool, interval: int) -> None:
        self._enabled = enabled
        self._busy = busy
        self._interval = interval
        self._refresh()

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._refresh()

    def _refresh(self) -> None:
        tokens = self._tokens
        if not self._enabled:
            dot_color = tokens.neutral
            state_text = "Выключен"
        elif self._busy:
            dot_color = tokens.accent
            state_text = "Проверка устройств…"
        else:
            dot_color = tokens.success
            state_text = f"Активен · {format_interval(self._interval)}"
        self._dot.setStyleSheet(f"background: {dot_color}; border-radius: 4px; border: none;")
        self._state.setText(state_text)
        self._state.setStyleSheet(f"color: {tokens.text_secondary}; font-size: 11px;")
        self._title.setStyleSheet(f"color: {tokens.text}; font-size: 12px; font-weight: 600;")
        self._chevron.setPixmap(icons.pixmap("chevron-right", tokens.text_tertiary, 14))
        self.setStyleSheet(
            f"QFrame#monitorBadge {{ background: {tokens.surface}; border: 1px solid {tokens.border}; "
            "border-radius: 10px; }"
        )

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class Sidebar(QFrame):
    navigate_requested = Signal(str)

    _SECTIONS: tuple[tuple[str, tuple[tuple[str, str, str], ...]], ...] = (
        ("ОБЗОР", (("dashboard", "Панель", "dashboard"),)),
        (
            "СЕТЬ",
            (
                ("devices", "Устройства", "devices"),
                ("topology", "Топология", "topology"),
                ("scanner", "Сканер", "scanner"),
                ("diagnostics", "Диагностика", "diagnostics"),
            ),
        ),
        ("АКТИВНОСТЬ", (("history", "История", "history"),)),
        ("НАСТРОЙКИ", (("settings", "Настройки", "settings"),)),
    )

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._context = context
        self._tokens = context.theme.tokens
        self._active_key = "dashboard"
        self._nav_buttons: dict[str, tuple[QPushButton, str]] = {}
        self.setProperty("role", "sidebar")
        self.setFixedWidth(232)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 18, 16, 16)
        layout.setSpacing(2)

        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(8, 0, 0, 6)
        brand_row.setSpacing(9)
        self.logo = LogoMark(self._tokens)
        brand_title = make_label("NetWatch", "brand")
        brand_row.addWidget(self.logo, 0, Qt.AlignmentFlag.AlignVCenter)
        brand_row.addWidget(brand_title, 1, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(brand_row)
        self._brand_subtitle = make_label(APP_TAGLINE, "caption")
        self._brand_subtitle.setWordWrap(True)
        self._brand_subtitle.setStyleSheet(
            f"color: {self._tokens.text_secondary}; font-size: 11px; padding-left: 8px;"
        )
        layout.addWidget(self._brand_subtitle)
        layout.addSpacing(18)

        for section_index, (section, items) in enumerate(self._SECTIONS):
            section_label = make_label(section, "sidebarSection")
            layout.addWidget(section_label)
            layout.addSpacing(2)
            for key, label, icon_name in items:
                button = QPushButton(label)
                button.setProperty("nav", True)
                button.setIconSize(QSize(18, 18))
                button.setFixedHeight(36)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setAutoDefault(False)
                button.clicked.connect(lambda _checked=False, item=key: self.navigate_requested.emit(item))
                layout.addWidget(button)
                self._nav_buttons[key] = (button, icon_name)
            if section_index < len(self._SECTIONS) - 1:
                layout.addSpacing(12)

        layout.addStretch(1)
        self.monitor_badge = _MonitorBadge(self._tokens)
        self.monitor_badge.clicked.connect(lambda: self.navigate_requested.emit("settings"))
        layout.addWidget(self.monitor_badge)
        layout.addSpacing(8)
        version = make_label(f"Версия {APP_VERSION}", "tertiary")
        version.setStyleSheet(f"color: {self._tokens.text_tertiary}; font-size: 11px; padding-left: 6px;")
        self._version_label = version
        layout.addWidget(version)

        context.theme.theme_changed.connect(self._apply_theme)
        context.monitoring.enabled_changed.connect(self._refresh_monitor)
        context.monitoring.busy_changed.connect(self._refresh_monitor)
        context.events.preferences_changed.connect(self._refresh_monitor)
        self.set_active("dashboard")
        self._refresh_monitor()

    def set_active(self, key: str) -> None:
        self._active_key = key
        tokens = self._tokens
        for item_key, (button, icon_name) in self._nav_buttons.items():
            active = item_key == key
            set_property(button, "active", active)
            color = tokens.sidebar_active_text if active else tokens.text_secondary
            button.setIcon(icons.icon(icon_name, color, 18))

    def _apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.logo.set_tokens(tokens)
        self._brand_subtitle.setStyleSheet(
            f"color: {tokens.text_secondary}; font-size: 11px; padding-left: 8px;"
        )
        self._version_label.setStyleSheet(
            f"color: {tokens.text_tertiary}; font-size: 11px; padding-left: 6px;"
        )
        self.monitor_badge.set_tokens(tokens)
        self.set_active(self._active_key)

    def _refresh_monitor(self, *_args: object) -> None:
        self.monitor_badge.set_status(
            self._context.monitoring.is_enabled,
            self._context.monitoring.is_busy,
            self._context.preferences.monitor_interval,
        )
