"""Главная панель NetWatch: состояние сети, показатели, график и последние события."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.constants import EVENT_TYPE_LABELS, EVENT_TYPE_TO_GROUP
from database.models import Device, DeviceEvent, ScanSession
from database.repositories import (
    DeviceRepository,
    DeviceStats,
    EventRepository,
    ScanSessionRepository,
)
from models.network import NetworkInterfaceInfo
from ui.components.charts import ActiveDevicesChart
from ui.components.common import (
    IconTile,
    InfoRow,
    PageHeader,
    SectionHeader,
    make_card,
    make_label,
)
from ui.components.device_card import DeviceListItem
from ui.components.metric_card import MetricCard
from ui.components.state_view import StateView
from ui.formatting import format_datetime, format_relative
from ui.styles import icons
from ui.styles.tokens import ThemeTokens

if TYPE_CHECKING:
    from app.application import AppContext
    from app.config import AppPreferences

logger = logging.getLogger(__name__)


def _clear_layout(layout: QVBoxLayout | QHBoxLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            continue
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()


class _EventRow(QWidget):
    def __init__(
        self,
        event: DeviceEvent,
        device_name: str | None,
        tokens: ThemeTokens,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 1, 0, 1)
        layout.setSpacing(9)
        group = EVENT_TYPE_TO_GROUP.get(event.event_type, "user")
        if event.event_type == "device_online":
            dot_color = tokens.success
        elif event.event_type == "device_offline":
            dot_color = tokens.danger
        elif event.event_type == "device_unreachable":
            dot_color = tokens.warning
        elif group == "appearance":
            dot_color = tokens.accent
        else:
            dot_color = tokens.neutral

        dot_holder = QWidget()
        dot_holder.setFixedWidth(8)
        dot_layout = QVBoxLayout(dot_holder)
        dot_layout.setContentsMargins(1, 6, 0, 0)
        dot = QLabel()
        dot.setFixedSize(7, 7)
        dot.setStyleSheet(f"background: {dot_color}; border-radius: 3px; border: none;")
        dot_layout.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)
        dot_layout.addStretch(1)
        layout.addWidget(dot_holder, 0, Qt.AlignmentFlag.AlignTop)

        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(1)
        title = make_label(EVENT_TYPE_LABELS.get(event.event_type, event.event_type), "value")
        title.setStyleSheet("font-size: 12px; font-weight: 600;")
        detail_text = event.description
        if device_name and device_name not in detail_text:
            detail_text = f"{device_name} · {detail_text}"
        detail = make_label(detail_text, "caption")
        detail.setWordWrap(True)
        text_layout.addWidget(title)
        text_layout.addWidget(detail)
        layout.addLayout(text_layout, 1)

        time_label = make_label(format_relative(event.timestamp), "tertiary")
        time_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        time_label.setToolTip(format_datetime(event.timestamp, seconds=True))
        layout.addWidget(time_label, 0, Qt.AlignmentFlag.AlignTop)


class DashboardPage(QWidget):
    navigate = Signal(str, object)

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._context = context
        self._tokens = context.theme.tokens
        self._loaded = False
        self._narrow = False
        self._last_preferences: AppPreferences = context.preferences
        self._recent_devices: list[DeviceListItem] = []
        self._device_names: dict[int, str] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.header = PageHeader(
            "Обзор сети",
            "Состояние подключения, обнаруженные устройства и последние события",
        )
        self.refresh_button = QPushButton("Обновить")
        self.refresh_button.setProperty("variant", "secondary")
        self.refresh_button.setIconSize(QSize(15, 15))
        self.refresh_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_button.clicked.connect(lambda: self.refresh(force_network=True))
        self.scan_button = QPushButton("Сканировать сеть")
        self.scan_button.setProperty("variant", "primary")
        self.scan_button.setIconSize(QSize(15, 15))
        self.scan_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scan_button.clicked.connect(lambda: self.navigate.emit("scanner", None))
        self.header.add_action(self.refresh_button)
        self.header.add_action(self.scan_button)
        self.header.setContentsMargins(0, 0, 0, 0)
        header_wrap = QWidget()
        header_layout = QVBoxLayout(header_wrap)
        header_layout.setContentsMargins(28, 22, 28, 0)
        header_layout.addWidget(self.header)
        root.addWidget(header_wrap)

        self.stack = QStackedWidget()
        self.loading_view = StateView()
        self.loading_view.set_state(
            "loading", "Загрузка данных сети…", "Читаем локальный каталог устройств и историю."
        )
        self.error_view = StateView()
        self.error_view.action_clicked.connect(lambda: self.refresh(force_network=True))
        self.stack.addWidget(self.loading_view)
        self.stack.addWidget(self.error_view)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setWidget(self._build_content())
        self.stack.addWidget(self.scroll_area)
        root.addWidget(self.stack, 1)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(40)
        self._refresh_timer.timeout.connect(self.refresh)

        context.events.devices_changed.connect(self._schedule_refresh)
        context.events.history_changed.connect(self._schedule_refresh)
        context.events.preferences_changed.connect(self._on_preferences_changed)
        context.theme.theme_changed.connect(self._apply_theme)

        self._apply_theme(self._tokens)

    # ------------------------------------------------------------------ build
    def _build_content(self) -> QWidget:
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(28, 12, 28, 20)
        layout.setSpacing(14)

        self.summary_card = make_card()
        summary_layout = QHBoxLayout(self.summary_card)
        summary_layout.setContentsMargins(18, 14, 18, 14)
        summary_layout.setSpacing(14)
        self.summary_tile = IconTile("wifi", icon_size=21, tile_size=42)
        summary_layout.addWidget(self.summary_tile, 0, Qt.AlignmentFlag.AlignVCenter)
        summary_text = QVBoxLayout()
        summary_text.setContentsMargins(0, 0, 0, 0)
        summary_text.setSpacing(3)
        self.summary_title = make_label("", "sectionTitle")
        self.summary_title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.summary_status_row = QHBoxLayout()
        self.summary_status_row.setContentsMargins(0, 0, 0, 0)
        self.summary_status_row.setSpacing(7)
        self.summary_dot = QLabel()
        self.summary_dot.setFixedSize(7, 7)
        self.summary_status = make_label("", "secondary")
        self.summary_status_row.addWidget(self.summary_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.summary_status_row.addWidget(self.summary_status, 1)
        summary_text.addWidget(self.summary_title)
        summary_text.addLayout(self.summary_status_row)
        summary_layout.addLayout(summary_text, 1)

        last_scan_layout = QVBoxLayout()
        last_scan_layout.setContentsMargins(0, 0, 0, 0)
        last_scan_layout.setSpacing(3)
        last_scan_caption = make_label("ПОСЛЕДНЕЕ СКАНИРОВАНИЕ", "sidebarSection")
        last_scan_caption.setStyleSheet("padding-left: 0px;")
        self.last_scan_value = make_label("—", "value")
        self.last_scan_detail = make_label("", "caption")
        self.last_scan_value.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.last_scan_detail.setAlignment(Qt.AlignmentFlag.AlignRight)
        last_scan_layout.addWidget(last_scan_caption, 0, Qt.AlignmentFlag.AlignRight)
        last_scan_layout.addWidget(self.last_scan_value, 0, Qt.AlignmentFlag.AlignRight)
        last_scan_layout.addWidget(self.last_scan_detail, 0, Qt.AlignmentFlag.AlignRight)
        summary_layout.addLayout(last_scan_layout)
        layout.addWidget(self.summary_card)

        metrics_layout = QHBoxLayout()
        metrics_layout.setSpacing(14)
        self.card_total = MetricCard("Устройства", "devices", tone="accent", tokens=self._tokens)
        self.card_active = MetricCard("Активные", "wifi", tone="success", tokens=self._tokens)
        self.card_new = MetricCard("Новые", "plus", tone="accent", tokens=self._tokens)
        self.card_unavailable = MetricCard("Недоступные", "alert", tone="danger", tokens=self._tokens)
        for card in (self.card_total, self.card_active, self.card_new, self.card_unavailable):
            metrics_layout.addWidget(card, 1)
        layout.addLayout(metrics_layout)

        self.empty_card = make_card()
        empty_layout = QVBoxLayout(self.empty_card)
        empty_layout.setContentsMargins(8, 8, 8, 8)
        self.empty_view = StateView()
        self.empty_view.action_clicked.connect(self._on_empty_action)
        empty_layout.addWidget(self.empty_view)
        layout.addWidget(self.empty_card)

        self.analytics = QWidget()
        analytics_layout = QVBoxLayout(self.analytics)
        analytics_layout.setContentsMargins(0, 0, 0, 0)
        analytics_layout.setSpacing(16)

        self._middle_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._middle_layout.setSpacing(14)
        chart_card = make_card()
        chart_card.setFixedHeight(322)
        chart_layout = QVBoxLayout(chart_card)
        chart_layout.setContentsMargins(18, 14, 18, 10)
        chart_layout.setSpacing(4)
        chart_header = QHBoxLayout()
        chart_title_box = QVBoxLayout()
        chart_title_box.setSpacing(1)
        chart_title_box.addWidget(make_label("Активные устройства", "cardTitle"))
        chart_title_box.addWidget(make_label("Динамика по завершённым сканированиям", "caption"))
        chart_header.addLayout(chart_title_box, 1)
        chart_layout.addLayout(chart_header)
        self.chart = ActiveDevicesChart(self._tokens)
        chart_layout.addWidget(self.chart, 1)
        self._middle_layout.addWidget(chart_card, 5)

        network_card = make_card()
        network_layout = QVBoxLayout(network_card)
        network_layout.setContentsMargins(18, 14, 18, 12)
        network_layout.setSpacing(2)
        network_layout.addWidget(make_label("Сетевое подключение", "cardTitle"))
        network_layout.addSpacing(8)
        self.network_rows = {
            "ip": InfoRow("IP-адрес"),
            "mask": InfoRow("Маска"),
            "gateway": InfoRow("Шлюз"),
            "dns": InfoRow("DNS-серверы"),
            "interface": InfoRow("Интерфейс"),
            "status": InfoRow("Состояние"),
        }
        for row in self.network_rows.values():
            network_layout.addWidget(row)
        network_layout.addStretch(1)
        self._middle_layout.addWidget(network_card, 3)
        analytics_layout.addLayout(self._middle_layout)

        self._bottom_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._bottom_layout.setSpacing(14)

        devices_card = make_card()
        devices_layout = QVBoxLayout(devices_card)
        devices_layout.setContentsMargins(18, 14, 14, 12)
        devices_layout.setSpacing(4)
        devices_header = SectionHeader("Последние устройства")
        all_devices_button = QPushButton("Все устройства")
        all_devices_button.setProperty("variant", "ghost")
        all_devices_button.setCursor(Qt.CursorShape.PointingHandCursor)
        all_devices_button.clicked.connect(lambda: self.navigate.emit("devices", None))
        devices_header.add_action(all_devices_button)
        devices_layout.addWidget(devices_header)
        self._all_devices_button = all_devices_button
        self.recent_devices_layout = QVBoxLayout()
        self.recent_devices_layout.setContentsMargins(0, 0, 0, 0)
        self.recent_devices_layout.setSpacing(0)
        devices_layout.addLayout(self.recent_devices_layout)
        devices_layout.addStretch(1)
        self._bottom_layout.addWidget(devices_card, 1)

        events_card = make_card()
        events_layout = QVBoxLayout(events_card)
        events_layout.setContentsMargins(18, 14, 18, 12)
        events_layout.setSpacing(4)
        events_header = SectionHeader("Последние события")
        all_events_button = QPushButton("Вся история")
        all_events_button.setProperty("variant", "ghost")
        all_events_button.setCursor(Qt.CursorShape.PointingHandCursor)
        all_events_button.clicked.connect(lambda: self.navigate.emit("history", None))
        events_header.add_action(all_events_button)
        events_layout.addWidget(events_header)
        self._all_events_button = all_events_button
        self.events_layout = QVBoxLayout()
        self.events_layout.setContentsMargins(0, 2, 0, 0)
        self.events_layout.setSpacing(9)
        events_layout.addLayout(self.events_layout)
        events_layout.addStretch(1)
        self._bottom_layout.addWidget(events_card, 1)
        analytics_layout.addLayout(self._bottom_layout)
        layout.addWidget(self.analytics)
        layout.addStretch(1)
        return content

    # --------------------------------------------------------------- lifecycle
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._apply_responsive_layout(event.size().width())

    def _apply_responsive_layout(self, width: int) -> None:
        narrow = width < 940
        if narrow == self._narrow:
            return
        self._narrow = narrow
        if narrow:
            for layout in (self._middle_layout, self._bottom_layout):
                layout.setDirection(QBoxLayout.Direction.TopToBottom)
                layout.setStretch(0, 0)
                layout.setStretch(1, 0)
        else:
            self._middle_layout.setDirection(QBoxLayout.Direction.LeftToRight)
            self._middle_layout.setStretch(0, 5)
            self._middle_layout.setStretch(1, 3)
            self._bottom_layout.setDirection(QBoxLayout.Direction.LeftToRight)
            self._bottom_layout.setStretch(0, 1)
            self._bottom_layout.setStretch(1, 1)

    def on_show(self) -> None:
        if not self._loaded:
            self.stack.setCurrentWidget(self.loading_view)
            QTimer.singleShot(0, self._first_load)
        else:
            self.refresh()

    def _first_load(self) -> None:
        if not self._loaded:
            self.refresh()
            self._loaded = True

    def _schedule_refresh(self, *_args: object) -> None:
        if self._loaded:
            self._refresh_timer.start()

    def _on_preferences_changed(self, preferences: AppPreferences) -> None:
        self._last_preferences = preferences

    def _on_empty_action(self) -> None:
        self.navigate.emit("scanner", None)

    # ------------------------------------------------------------------- data
    def refresh(self, *, force_network: bool = False) -> None:
        try:
            self._refresh_timer.stop()
            interfaces = self._context.network_manager.list_interfaces(force=force_network)
            primary = next((item for item in interfaces if item.is_up), None)
            with self._context.db.session() as session:
                device_repo = DeviceRepository(session)
                stats = device_repo.stats()
                devices = device_repo.list_all()
                recent_devices = sorted(
                    devices,
                    key=lambda device: (device.last_seen, device.id),
                    reverse=True,
                )[:4]
                events = EventRepository(session).recent(6)
                chart_sessions = ScanSessionRepository(session).chart_points(10)
                latest_scan = ScanSessionRepository(session).latest_completed()
                self._device_names = {device.id: device.display_name for device in devices}
                self._render(
                    stats=stats,
                    recent_devices=recent_devices,
                    events=events,
                    chart_sessions=chart_sessions,
                    latest_scan=latest_scan,
                    primary=primary,
                )
            self.stack.setCurrentWidget(self.scroll_area)
        except Exception:
            logger.exception("Dashboard refresh failed")
            self.error_view.set_state(
                "error",
                "Не удалось загрузить данные панели",
                "Проверьте доступ к локальной базе данных. Технические подробности сохранены в журнале.",
                action_text="Повторить",
            )
            self.stack.setCurrentWidget(self.error_view)

    def _render(
        self,
        *,
        stats: DeviceStats,
        recent_devices: list[Device],
        events: list[DeviceEvent],
        chart_sessions: list[ScanSession],
        latest_scan: ScanSession | None,
        primary: NetworkInterfaceInfo | None,
    ) -> None:
        tokens = self._tokens
        total = stats.total
        self.card_total.set_value(total, "В каталоге сети")
        self.card_active.set_value(stats.online, "Отвечают на проверки")
        self.card_new.set_value(stats.new, "После последнего сканирования")
        self.card_unavailable.set_value(stats.unavailable, "Не отвечают на проверки")

        preferences = self._context.preferences
        self.summary_title.setText(preferences.network_name)
        if primary is not None:
            self.summary_tile.set_icon("wifi", tokens.accent, tokens.accent_soft)
            self.summary_status.setText(
                f"Подключено · {primary.name} · {primary.ipv4}/{primary.prefix_length}"
            )
            self.summary_dot.setStyleSheet(f"background: {tokens.success}; border-radius: 3px; border: none;")
            self.network_rows["ip"].set_value(primary.ipv4)
            self.network_rows["mask"].set_value(f"{primary.netmask}  (/{primary.prefix_length})")
            self.network_rows["gateway"].set_value(primary.gateway or "Не определён")
            self.network_rows["dns"].set_value(", ".join(primary.dns_servers) or "Не определены")
            interface_text = primary.name
            if primary.speed_mbps:
                interface_text += f" · {primary.speed_mbps} Мбит/с"
            self.network_rows["interface"].set_value(interface_text)
            self.network_rows["status"].set_value("Активен")
        else:
            self.summary_tile.set_icon("alert", tokens.warning, tokens.warning_soft)
            self.summary_status.setText(
                "Активный сетевой интерфейс IPv4 не найден — подключитесь к сети и обновите данные"
            )
            self.summary_dot.setStyleSheet(f"background: {tokens.warning}; border-radius: 3px; border: none;")
            for key in ("ip", "mask", "gateway", "dns", "interface", "status"):
                self.network_rows[key].set_value("—" if key != "status" else "Нет подключения")

        if latest_scan is not None and latest_scan.finished_at is not None:
            self.last_scan_value.setText(format_relative(latest_scan.finished_at))
            self.last_scan_value.setToolTip(format_datetime(latest_scan.finished_at, seconds=True))
            self.last_scan_detail.setText(
                f"{latest_scan.network_range} · найдено {latest_scan.discovered_count}"
            )
        else:
            self.last_scan_value.setText("Ещё не выполнялось")
            self.last_scan_value.setToolTip("")
            self.last_scan_detail.setText("Запустите первое сканирование")

        points = [
            (item.finished_at, item.online_count or item.discovered_count)
            for item in chart_sessions
            if isinstance(item.finished_at, datetime)
        ]
        self.chart.set_data(points)

        self.empty_card.setVisible(total == 0)
        self.analytics.setVisible(total > 0)
        if total == 0:
            if latest_scan is None:
                self.empty_view.set_state(
                    "empty",
                    "Сеть ещё не исследована",
                    "NetWatch ещё не сканировал вашу сеть. Настройте диапазон и запустите первое "
                    "сканирование — обнаруженные устройства, график и события появятся здесь.",
                    action_text="Настроить сканирование",
                    icon_name="scanner",
                )
            else:
                self.empty_view.set_state(
                    "empty",
                    "В сети не найдено ни одного устройства",
                    f"Сканирование диапазона {latest_scan.network_range} завершено без обнаруженных "
                    "устройств. Проверьте выбранный интерфейс, диапазон и доступность сети.",
                    action_text="Сканировать снова",
                    icon_name="scanner",
                )

        _clear_layout(self.recent_devices_layout)
        self._recent_devices = []
        for device in recent_devices:
            item = DeviceListItem(self._tokens)
            item.set_device(device)
            item.clicked.connect(lambda device_id: self.navigate.emit("devices", device_id))
            self.recent_devices_layout.addWidget(item)
            self._recent_devices.append(item)
        if not recent_devices:
            self.recent_devices_layout.addWidget(make_label("Устройства ещё не обнаружены", "caption"))

        _clear_layout(self.events_layout)
        for event in events:
            self.events_layout.addWidget(
                _EventRow(event, self._device_names.get(event.device_id or -1), tokens)
            )
        if not events:
            self.events_layout.addWidget(make_label("Событий пока нет", "caption"))

    # ------------------------------------------------------------------ theme
    def _apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        for button in (
            self.refresh_button,
            self.scan_button,
            self._all_devices_button,
            self._all_events_button,
        ):
            self._decorate_button(button)
        self.loading_view.set_tokens(tokens)
        self.error_view.set_tokens(tokens)
        self.empty_view.set_tokens(tokens)
        self.chart.set_tokens(tokens)
        for card in (self.card_total, self.card_active, self.card_new, self.card_unavailable):
            card.set_tokens(tokens)
        for item in self._recent_devices:
            item.set_tokens(tokens)
        for button in (self._all_devices_button, self._all_events_button):
            button.setIcon(icons.icon("arrow-right", tokens.accent, 14))
            button.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
            button.setIconSize(QSize(14, 14))
        if self._loaded:
            self._schedule_refresh()

    def _decorate_button(self, button: QPushButton) -> None:
        tokens = self._tokens
        if button is self.refresh_button:
            button.setIcon(icons.icon("refresh", tokens.text, 15))
        elif button is self.scan_button:
            button.setIcon(icons.icon("scanner", "#FFFFFF", 15))
