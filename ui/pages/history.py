"""История сети: события, сканирования и диагностика с фильтрами и очисткой."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.constants import (
    DIAGNOSTIC_CHECK_LABELS,
    DIAGNOSTIC_STATUS_LABELS,
    EVENT_GROUPS,
    EVENT_TYPE_LABELS,
    SCAN_MODE_LABELS,
    SCAN_STATUS_LABELS,
)
from database.models import Device, DeviceEvent, DiagnosticRun, ScanSession
from database.repositories import (
    DeviceRepository,
    DiagnosticRepository,
    EventRepository,
    ScanSessionRepository,
)
from services.history_service import PERIODS
from ui.components.banner import Banner
from ui.components.common import PageHeader, make_card, make_divider
from ui.components.controls import SegmentedControl
from ui.components.dialogs import confirm
from ui.components.state_view import StateView
from ui.formatting import (
    escape_tooltip,
    format_datetime,
    format_duration_ms,
    format_short_datetime,
)
from ui.styles import icons
from ui.styles.colors import qcolor
from ui.styles.tokens import ThemeTokens

if TYPE_CHECKING:
    from app.application import AppContext

logger = logging.getLogger(__name__)

_TAB_LABELS = (("events", "События"), ("scans", "Сканирования"), ("diagnostics", "Диагностика"))
_SCAN_STATUS_FILTERS = ("completed", "cancelled", "failed", "interrupted")
_DIAG_STATUS_FILTERS = ("success", "warning", "failed")


class HistoryPage(QWidget):
    navigate = Signal(str, object)

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._context = context
        self._tokens = context.theme.tokens
        self._loaded = False
        self._loading = False
        self._tab = "events"
        self._devices: list[Device] = []
        self._row_device_ids: list[int | None] = []
        self._no_results = False
        self._empty_action = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 24)
        root.setSpacing(12)

        self.header = PageHeader(
            "История сети",
            "События устройств, сеансы сканирования и результаты диагностики. Старые записи "
            "автоматически удаляются по сроку хранения из настроек.",
        )
        self.refresh_button = QPushButton()
        self.refresh_button.setProperty("variant", "secondary")
        self.refresh_button.setToolTip("Обновить историю")
        self.refresh_button.setFixedSize(34, 34)
        self.refresh_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_button.clicked.connect(self._reload_with_loading)
        self.clear_button = QPushButton("Очистить историю")
        self.clear_button.setProperty("variant", "danger")
        self.clear_button.setIconSize(QSize(15, 15))
        self.clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_button.clicked.connect(self._on_clear_clicked)
        self.header.add_action(self.refresh_button)
        self.header.add_action(self.clear_button)
        root.addWidget(self.header)

        self.banner = Banner("info", "", tokens=self._tokens)
        root.addWidget(self.banner)

        self.segmented = SegmentedControl(_TAB_LABELS)
        self.segmented.value_changed.connect(self._on_tab_changed)
        root.addWidget(self.segmented, 0, Qt.AlignmentFlag.AlignLeft)

        self.card = make_card()
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        toolbar = QWidget()
        toolbar_layout = QHBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(14, 10, 14, 10)
        toolbar_layout.setSpacing(8)

        self.period_combo = QComboBox()
        for key, label in PERIODS.items():
            self.period_combo.addItem(label, key)
        self.period_combo.setMinimumWidth(150)
        self.period_combo.setAccessibleName("Период")
        self.period_combo.currentIndexChanged.connect(self._on_filter_changed)
        toolbar_layout.addWidget(self.period_combo)

        self.device_combo = QComboBox()
        self.device_combo.addItem("Все устройства", None)
        self.device_combo.setMinimumWidth(170)
        self.device_combo.setAccessibleName("Устройство")
        self.device_combo.currentIndexChanged.connect(self._on_filter_changed)
        toolbar_layout.addWidget(self.device_combo)

        self.event_type_combo = QComboBox()
        self.event_type_combo.addItem("Все типы событий", None)
        for key, label in EVENT_GROUPS.items():
            self.event_type_combo.addItem(label, key)
        self.event_type_combo.setMinimumWidth(190)
        self.event_type_combo.setAccessibleName("Тип события")
        self.event_type_combo.currentIndexChanged.connect(self._on_filter_changed)
        toolbar_layout.addWidget(self.event_type_combo)

        self.status_combo = QComboBox()
        self.status_combo.setMinimumWidth(150)
        self.status_combo.setAccessibleName("Статус")
        self.status_combo.currentIndexChanged.connect(self._on_filter_changed)
        toolbar_layout.addWidget(self.status_combo)
        toolbar_layout.addStretch(1)

        self.reset_filters_button = QPushButton()
        self.reset_filters_button.setProperty("variant", "secondary")
        self.reset_filters_button.setToolTip("Сбросить фильтры")
        self.reset_filters_button.setFixedSize(34, 34)
        self.reset_filters_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_filters_button.clicked.connect(self._reset_filters)
        toolbar_layout.addWidget(self.reset_filters_button)
        card_layout.addWidget(toolbar)
        card_layout.addWidget(make_divider())

        self.stack = QStackedWidget()
        self.table = QTableWidget(0, 4)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.horizontalHeader().setMinimumSectionSize(60)
        self.table.cellDoubleClicked.connect(self._on_row_double_clicked)
        self.state_view = StateView()
        self.state_view.action_clicked.connect(self._on_state_action)
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.state_view)
        card_layout.addWidget(self.stack, 1)
        root.addWidget(self.card, 1)

        self._load_timer = QTimer(self)
        self._load_timer.setSingleShot(True)
        self._load_timer.setInterval(20)
        self._load_timer.timeout.connect(self._load_data)
        self._banner_timer = QTimer(self)
        self._banner_timer.setSingleShot(True)
        self._banner_timer.timeout.connect(self.banner.hide)

        context.events.history_changed.connect(self._on_history_changed)
        context.theme.theme_changed.connect(self._apply_theme)
        self._configure_filters_for_tab()
        self._apply_theme(self._tokens)

    # ------------------------------------------------------------------ theme
    def _apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.refresh_button.setIcon(icons.icon("refresh", tokens.text, 15))
        self.refresh_button.setIconSize(QSize(15, 15))
        self.clear_button.setIcon(icons.icon("trash", tokens.danger, 15))
        self.reset_filters_button.setIcon(icons.icon("rotate-ccw", tokens.text_secondary, 15))
        self.reset_filters_button.setIconSize(QSize(15, 15))
        self.banner.set_tokens(tokens)
        self.state_view.set_tokens(tokens)
        self.table.viewport().update()
        if self._loaded and not self._loading:
            self._reload_with_loading()

    # --------------------------------------------------------------- lifecycle
    def on_show(self) -> None:
        if not self._loaded:
            self._loaded = True
            self._reload_with_loading()
        elif not self._loading:
            self._reload_with_loading()

    def _on_history_changed(self) -> None:
        if self._loaded and not self._loading:
            self._begin_loading()
            self._load_timer.start()

    def _reload_with_loading(self) -> None:
        self._begin_loading()
        self._load_timer.start()

    def _begin_loading(self) -> None:
        self._loading = True
        self.state_view.set_state("loading", "Загрузка истории…", "Читаем локальную базу данных.")
        self.stack.setCurrentWidget(self.state_view)

    # ------------------------------------------------------------------ filters
    def _configure_filters_for_tab(self) -> None:
        events_tab = self._tab == "events"
        self.device_combo.setVisible(events_tab)
        self.event_type_combo.setVisible(events_tab)
        self.status_combo.setVisible(not events_tab)
        self.status_combo.blockSignals(True)
        self.status_combo.clear()
        if self._tab == "scans":
            self.status_combo.addItem("Все статусы", None)
            for status in _SCAN_STATUS_FILTERS:
                self.status_combo.addItem(SCAN_STATUS_LABELS.get(status, status), status)
        elif self._tab == "diagnostics":
            self.status_combo.addItem("Все статусы", None)
            for status in _DIAG_STATUS_FILTERS:
                self.status_combo.addItem(DIAGNOSTIC_STATUS_LABELS.get(status, status), status)
        else:
            self.status_combo.addItem("Все статусы", None)
        self.status_combo.blockSignals(False)
        self._update_reset_button()

    def _on_tab_changed(self, value: str) -> None:
        if value not in {"events", "scans", "diagnostics"} or value == self._tab:
            return
        self._tab = value
        self._configure_filters_for_tab()
        if self._loaded:
            self._reload_with_loading()

    def _on_filter_changed(self, *_args: object) -> None:
        self._update_reset_button()
        if self._loaded:
            self._reload_with_loading()

    def _filters_active(self) -> bool:
        if (self.period_combo.currentData() or "all") != "all":
            return True
        if self._tab == "events":
            return (self.device_combo.currentData() is not None) or (
                self.event_type_combo.currentData() is not None
            )
        return self.status_combo.currentData() is not None

    def _update_reset_button(self) -> None:
        self.reset_filters_button.setEnabled(self._filters_active())

    def _reset_filters(self) -> None:
        for combo in (self.period_combo, self.device_combo, self.event_type_combo, self.status_combo):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self._update_reset_button()
        if self._loaded:
            self._reload_with_loading()

    def _update_device_combo(self, devices: list[Device]) -> None:
        current = self.device_combo.currentData()
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        self.device_combo.addItem("Все устройства", None)
        ordered = sorted(
            devices,
            key=lambda device: (
                device.custom_name or device.hostname or device.vendor or device.ip_address
            ).casefold(),
        )
        for device in ordered:
            label = f"{device.display_name} · {device.ip_address}"
            self.device_combo.addItem(label, device.id)
        index = self.device_combo.findData(current)
        self.device_combo.setCurrentIndex(index if index >= 0 else 0)
        self.device_combo.blockSignals(False)

    # --------------------------------------------------------------------- data
    def _load_data(self) -> None:
        self._loading = True
        try:
            period = str(self.period_combo.currentData() or "all")
            devices_list: list[Device]
            with self._context.db.session() as session:
                device_repo = DeviceRepository(session)
                devices_list = device_repo.list_all()
                event_count = EventRepository(session).count()
                scan_count = ScanSessionRepository(session).count()
                diag_count = DiagnosticRepository(session).count()
            self._devices = devices_list
            self._update_device_combo(devices_list)
            if self._tab == "events":
                has_rows = bool(self._load_events(period))
            elif self._tab == "scans":
                has_rows = bool(self._load_scans(period))
            else:
                has_rows = bool(self._load_diagnostics(period))
            self.clear_button.setEnabled(event_count + scan_count + diag_count > 0)
            if not has_rows:
                self._show_empty()
            else:
                self._no_results = False
                self.stack.setCurrentWidget(self.table)
            self._loading = False
        except Exception:
            logger.exception("History load failed")
            self._loading = False
            self._no_results = False
            self.state_view.set_state(
                "error",
                "Не удалось загрузить историю",
                "Проверьте доступ к локальной базе данных. Технические подробности сохранены в журнале.",
                action_text="Повторить",
                icon_name="alert",
            )
            self.stack.setCurrentWidget(self.state_view)

    def _show_empty(self) -> None:
        if self._filters_active():
            self._no_results = True
            self._empty_action = "reset"
            self.state_view.set_state(
                "empty",
                "Ничего не найдено",
                "За выбранный период и параметры фильтров записей нет. "
                "Измените условия или сбросьте фильтры.",
                action_text="Сбросить фильтры",
                icon_name="search",
            )
        else:
            self._no_results = False
            if self._tab == "events":
                self._empty_action = "scanner"
                self.state_view.set_state(
                    "empty",
                    "Событий пока нет",
                    "Здесь появятся обнаруженные устройства, изменения доступности, IP-адресов и "
                    "пользовательские правки.",
                    action_text="Перейти к сканеру",
                    icon_name="history",
                )
            elif self._tab == "scans":
                self._empty_action = "scanner"
                self.state_view.set_state(
                    "empty",
                    "Сканирований пока нет",
                    "Завершённые и остановленные сеансы сканирования будут сохраняться здесь.",
                    action_text="Перейти к сканеру",
                    icon_name="scanner",
                )
            else:
                self._empty_action = "diagnostics"
                self.state_view.set_state(
                    "empty",
                    "Диагностика ещё не выполнялась",
                    "Результаты проверок шлюза, DNS, доменных имён и TCP-подключений появятся здесь.",
                    action_text="Перейти к диагностике",
                    icon_name="diagnostics",
                )
        self.stack.setCurrentWidget(self.state_view)

    def _load_events(self, period: str) -> list[DeviceEvent]:
        device_id = self.device_combo.currentData()
        group = self.event_type_combo.currentData()
        events = self._context.history.query_events(
            period=period,
            device_id=int(device_id) if device_id is not None else None,
            group=str(group) if group else None,
        )
        names = {device.id: device.display_name for device in self._devices}
        headers = ["Время", "Событие", "Устройство", "Описание"]
        self._configure_table(headers, stretch_column=3, widths={0: 150, 1: 200, 2: 204})
        self._row_device_ids = [event.device_id for event in events]
        self.table.setRowCount(len(events))
        tokens = self._tokens
        for row, event in enumerate(events):
            device_name = names.get(event.device_id, "—") if event.device_id is not None else "—"
            cells = [
                (
                    format_short_datetime(event.timestamp),
                    tokens.text_secondary,
                    format_datetime(event.timestamp, seconds=True),
                ),
                (EVENT_TYPE_LABELS.get(event.event_type, event.event_type), tokens.text, None),
                (device_name, tokens.text, device_name),
                (event.description, tokens.text_secondary, event.description),
            ]
            self._set_row(row, cells)
        return list(events)

    def _load_scans(self, period: str) -> list[ScanSession]:
        status = self.status_combo.currentData()
        sessions = self._context.history.query_scans(period=period, status=str(status) if status else None)
        headers = [
            "Начало",
            "Диапазон",
            "Интерфейс",
            "Режим",
            "Проверено",
            "Найдено",
            "Длительность",
            "Статус",
        ]
        self._configure_table(
            headers,
            stretch_column=2,
            widths={0: 142, 1: 126, 3: 224, 4: 88, 5: 82, 6: 92, 7: 108},
        )
        self._row_device_ids = [None] * len(sessions)
        self.table.setRowCount(len(sessions))
        tokens = self._tokens
        status_colors = {
            "completed": tokens.success,
            "cancelled": tokens.warning,
            "failed": tokens.danger,
            "interrupted": tokens.warning,
            "running": tokens.accent,
        }
        for row, session in enumerate(sessions):
            started = format_short_datetime(session.started_at)
            tooltip_time = format_datetime(session.started_at, seconds=True)
            if session.finished_at is not None:
                tooltip_time += f" — {format_datetime(session.finished_at, seconds=True)}"
            mode_label = SCAN_MODE_LABELS.get(session.scan_mode, session.scan_mode)
            cells = [
                (started, tokens.text_secondary, tooltip_time),
                (session.network_range, tokens.text, None),
                (session.interface_name, tokens.text, session.interface_name),
                (mode_label, tokens.text_secondary, mode_label),
                (f"{session.checked_count} / {session.total_count}", tokens.text, None),
                (str(session.discovered_count), tokens.text, None),
                (format_duration_ms(session.duration_ms), tokens.text_secondary, None),
                (
                    SCAN_STATUS_LABELS.get(session.status, session.status),
                    status_colors.get(session.status, tokens.text),
                    session.error_message or None,
                ),
            ]
            self._set_row(row, cells)
        return list(sessions)

    def _load_diagnostics(self, period: str) -> list[DiagnosticRun]:
        status = self.status_combo.currentData()
        runs = self._context.history.query_diagnostics(period=period, status=str(status) if status else None)
        headers = ["Время", "Проверка", "Цель", "Результат", "Длительность", "Описание"]
        self._configure_table(headers, stretch_column=5, widths={0: 148, 1: 212, 2: 176, 3: 128, 4: 92})
        self._row_device_ids = [None] * len(runs)
        self.table.setRowCount(len(runs))
        tokens = self._tokens
        status_colors = {
            "success": tokens.success,
            "warning": tokens.warning,
            "failed": tokens.danger,
        }
        mono = QFont("Cascadia Mono")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPixelSize(12)
        for row, run in enumerate(runs):
            tooltip = run.explanation
            if run.possible_cause:
                tooltip += f"\nВозможная причина: {run.possible_cause}"
            cells = [
                (
                    format_short_datetime(run.created_at),
                    tokens.text_secondary,
                    format_datetime(run.created_at, seconds=True),
                ),
                (DIAGNOSTIC_CHECK_LABELS.get(run.check_type, run.check_type), tokens.text, None),
                (run.target, tokens.text, None),
                (
                    DIAGNOSTIC_STATUS_LABELS.get(run.status, run.status),
                    status_colors.get(run.status, tokens.text),
                    None,
                ),
                (format_duration_ms(run.duration_ms), tokens.text_secondary, None),
                (run.summary, tokens.text_secondary, tooltip),
            ]
            self._set_row(row, cells)
            target_item = self.table.item(row, 2)
            if target_item is not None:
                target_item.setFont(mono)
        return list(runs)

    def _configure_table(
        self,
        headers: list[str],
        *,
        stretch_column: int,
        widths: dict[int, int],
    ) -> None:
        self.table.clearContents()
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        header = self.table.horizontalHeader()
        for column in range(len(headers)):
            if column == stretch_column:
                header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
            else:
                header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
                self.table.setColumnWidth(column, widths.get(column, 120))

    def _set_row(self, row: int, cells: list[tuple[str, str, str | None]]) -> None:
        for column, (text, color, tooltip) in enumerate(cells):
            item = QTableWidgetItem(text)
            item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
            item.setForeground(QBrush(qcolor(color)))
            if tooltip:
                item.setToolTip(escape_tooltip(tooltip))
            self.table.setItem(row, column, item)

    # ------------------------------------------------------------------ actions
    def _on_row_double_clicked(self, row: int, _column: int) -> None:
        if self._tab == "events" and 0 <= row < len(self._row_device_ids):
            device_id = self._row_device_ids[row]
            if device_id is not None:
                self.navigate.emit("devices", device_id)

    def _on_state_action(self) -> None:
        if self._empty_action == "reset":
            self._reset_filters()
        elif self._empty_action == "scanner":
            self.navigate.emit("scanner", None)
        elif self._empty_action == "diagnostics":
            self.navigate.emit("diagnostics", None)
        else:
            self._reload_with_loading()

    def _on_clear_clicked(self) -> None:
        accepted = confirm(
            self,
            "Очистить историю?",
            "Будут удалены все события, проверки доступности, сеансы сканирования и результаты "
            "диагностики. Каталог устройств и пользовательские данные сохранятся. "
            "Это действие нельзя отменить.",
            confirm_text="Очистить историю",
            danger=True,
            tokens=self._tokens,
        )
        if not accepted:
            return
        try:
            counts = self._context.history.clear_all()
        except Exception:
            logger.exception("Не удалось очистить историю")
            self._show_banner(
                "danger",
                "Не удалось очистить историю. Технические подробности сохранены в журнале.",
            )
            return
        total = sum(counts.values())
        self._show_banner("success", f"История очищена. Удалено записей: {total}.")
        self._reload_with_loading()

    def _show_banner(self, kind: str, text: str) -> None:
        self._banner_timer.stop()
        self.banner.set_message(kind, text, visible=True)
        if kind in ("success", "info"):
            self._banner_timer.start(7000)
