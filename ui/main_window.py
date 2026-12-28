"""Главное окно NetWatch: боковая навигация и переключение страниц."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QMainWindow,
    QStackedWidget,
    QWidget,
)

from app.application import AppContext
from app.constants import APP_NAME
from ui.components.dialogs import confirm
from ui.navigation import Sidebar
from ui.pages.dashboard import DashboardPage
from ui.pages.devices import DevicesPage
from ui.pages.diagnostics import DiagnosticsPage
from ui.pages.history import HistoryPage
from ui.pages.scanner import ScannerPage
from ui.pages.settings import SettingsPage
from ui.pages.topology import TopologyPage
from ui.styles import icons
from ui.styles.tokens import ThemeTokens


class MainWindow(QMainWindow):
    def __init__(self, context: AppContext) -> None:
        super().__init__()
        self._context = context
        self._tokens = context.theme.tokens
        self._current_key = "dashboard"
        self._animation: QPropertyAnimation | None = None
        self._animated_page: QWidget | None = None

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(1200, 800)
        self.resize(1400, 900)
        self._apply_window_icon(self._tokens)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.sidebar = Sidebar(context)
        self.sidebar.navigate_requested.connect(lambda key: self.navigate_to(key))
        layout.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self.pages: dict[str, QWidget] = {
            "dashboard": DashboardPage(context),
            "devices": DevicesPage(context),
            "topology": TopologyPage(context),
            "scanner": ScannerPage(context),
            "diagnostics": DiagnosticsPage(context),
            "history": HistoryPage(context),
            "settings": SettingsPage(context),
        }
        for _key, page in self.pages.items():
            self.stack.addWidget(page)
            navigate_signal = getattr(page, "navigate", None)
            if navigate_signal is not None:
                navigate_signal.connect(self.navigate_to)

        context.theme.theme_changed.connect(self._on_theme_changed)
        self.sidebar.set_active("dashboard")
        self.stack.setCurrentWidget(self.pages["dashboard"])
        QTimer.singleShot(0, self._show_initial_page)

    def _show_initial_page(self) -> None:
        page = self.pages.get(self._current_key)
        if page is not None and hasattr(page, "on_show"):
            page.on_show()

    def _apply_window_icon(self, tokens: ThemeTokens) -> None:
        self.setWindowIcon(icons.icon("topology", tokens.accent, 64))

    def navigate_to(self, key: str, payload: object = None) -> None:
        page = self.pages.get(key)
        if page is None:
            return
        if key == "devices" and isinstance(payload, int) and hasattr(page, "select_device"):
            page.select_device(payload)
        if key == self._current_key:
            if key == "devices" and isinstance(payload, int) and hasattr(page, "select_device"):
                page.select_device(payload)
            return
        self._finish_animation()
        self._current_key = key
        self.sidebar.set_active(key)
        self.stack.setCurrentWidget(page)
        if hasattr(page, "on_show"):
            page.on_show()
        if key != "topology":
            # QGraphicsOpacityEffect конфликтует с QGraphicsView при снятии эффекта.
            self._animate_in(page)

    def _animate_in(self, page: QWidget) -> None:
        duration = self._context.theme.duration(160)
        if duration <= 0:
            return
        effect = QGraphicsOpacityEffect(page)
        effect.setOpacity(0.0)
        page.setGraphicsEffect(effect)
        animation = QPropertyAnimation(effect, b"opacity", self)
        animation.setDuration(duration)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.finished.connect(self._finish_animation)
        self._animation = animation
        self._animated_page = page
        animation.start()

    def _finish_animation(self) -> None:
        if self._animation is not None:
            animation = self._animation
            self._animation = None
            animation.stop()
            animation.deleteLater()
        if self._animated_page is not None:
            page = self._animated_page
            self._animated_page = None
            page.setGraphicsEffect(None)  # type: ignore[arg-type]

    def _on_theme_changed(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._apply_window_icon(tokens)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._context.scanning.is_running:
            accepted = confirm(
                self,
                "Идёт сканирование",
                "Сканирование ещё выполняется. Остановить его и закрыть NetWatch? "
                "Уже обнаруженные устройства будут сохранены.",
                confirm_text="Остановить и закрыть",
                cancel_text="Продолжить сканирование",
                danger=True,
                tokens=self._tokens,
            )
            if not accepted:
                event.ignore()
                return
            self._context.scanning.cancel()
        self._finish_animation()
        self._context.stop_workers()
        devices_page = self.pages.get("devices")
        if isinstance(devices_page, DevicesPage):
            devices_page.shutdown_export()
        settings_page = self.pages.get("settings")
        if isinstance(settings_page, SettingsPage):
            settings_page.shutdown_export()
        super().closeEvent(event)
