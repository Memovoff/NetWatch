"""Страница сканирования сети: параметры, подтверждение, прогресс и результаты."""

from __future__ import annotations

import ipaddress
import logging
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QResizeEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QBoxLayout,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.constants import TYPE_LABELS
from core.validators import normalize_mac
from models.device import ScanMode, ScanStatus
from models.network import NetworkInterfaceInfo, RangeSpec, RangeTooLargeError, RangeValidationError
from models.scan_result import DiscoveredDevice, ScanProgress, ScanRequest
from services.scanning_service import ScanBusyError, ScanOutcome
from ui.components.banner import Banner
from ui.components.common import (
    InfoRow,
    PageHeader,
    WrappingLabel,
    make_card,
    make_divider,
    make_label,
    set_property,
)
from ui.components.controls import SegmentedControl
from ui.components.dialogs import ScanConfirmDialog
from ui.components.state_view import StateView
from ui.formatting import escape_tooltip, format_duration_ms, format_host_count, format_ms
from ui.styles import icons
from ui.styles.tokens import ThemeTokens

if TYPE_CHECKING:
    from app.application import AppContext

logger = logging.getLogger(__name__)

_METHOD_LABELS = {"arp": "ARP", "icmp": "ICMP", "tcp": "TCP"}
_STACK_BREAKPOINT = 900


class ScannerPage(QWidget):
    navigate = Signal(str, object)

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._context = context
        self._tokens = context.theme.tokens
        self._loaded = False
        self._scanning = False
        self._interfaces: list[NetworkInterfaceInfo] = []
        self._current_interface: NetworkInterfaceInfo | None = None
        self._mode = ScanMode(context.preferences.default_scan_mode)
        self._range_spec: RangeSpec | None = None
        self._range_error: str | None = None
        self._scan_request: ScanRequest | None = None
        self._live_hosts: dict[str, DiscoveredDevice] = {}
        self._outcome: ScanOutcome | None = None
        self._last_progress: ScanProgress | None = None

        self._narrow = False
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.page_scroll = QScrollArea()
        self.page_scroll.setWidgetResizable(True)
        self.page_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.page_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page_content = QWidget()
        body = QVBoxLayout(page_content)
        body.setContentsMargins(28, 22, 28, 24)
        body.setSpacing(12)
        self.page_scroll.setWidget(page_content)
        root.addWidget(self.page_scroll)

        self.header = PageHeader(
            "Сканер сети",
            "Обнаружение устройств в выбранном IPv4-диапазоне. Сканируйте только сети, "
            "которыми владеете или на использование которых у вас есть разрешение.",
        )
        self.detect_button = QPushButton("Определить сеть")
        self.detect_button.setProperty("variant", "secondary")
        self.detect_button.setIconSize(QSize(15, 15))
        self.detect_button.setMinimumHeight(36)
        self.detect_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.detect_button.clicked.connect(self._on_detect_clicked)
        self.header.add_action(self.detect_button)
        body.addWidget(self.header)

        self.page_banner = Banner("info", "", tokens=self._tokens)
        body.addWidget(self.page_banner)

        self.setup_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.setup_row.setSpacing(14)

        # --- Параметры подключения
        self.connection_card = make_card()
        self.connection_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        connection_layout = QVBoxLayout(self.connection_card)
        connection_layout.setContentsMargins(18, 16, 18, 16)
        connection_layout.setSpacing(8)
        connection_header = QHBoxLayout()
        connection_header.addWidget(make_label("Подключение", "cardTitle"), 1)
        self.arp_badge = make_label("", "caption")
        connection_header.addWidget(self.arp_badge)
        connection_layout.addLayout(connection_header)

        interface_caption = make_label("Сетевой интерфейс", "fieldLabel")
        connection_layout.addWidget(interface_caption)
        self.interface_combo = QComboBox()
        self.interface_combo.setMinimumHeight(36)
        self.interface_combo.currentIndexChanged.connect(self._on_interface_changed)
        connection_layout.addWidget(self.interface_combo)
        connection_layout.addSpacing(2)

        self.connection_rows: dict[str, InfoRow] = {
            "ip": InfoRow("IP компьютера"),
            "mask": InfoRow("Маска подсети"),
            "gateway": InfoRow("Шлюз"),
            "dns": InfoRow("DNS-серверы"),
            "state": InfoRow("Состояние"),
        }
        for row in self.connection_rows.values():
            connection_layout.addWidget(row)
        connection_layout.addStretch(1)
        self.setup_row.addWidget(self.connection_card, 1)

        # --- Параметры сканирования
        self.setup_card = make_card()
        self.setup_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        setup_layout = QVBoxLayout(self.setup_card)
        setup_layout.setContentsMargins(18, 16, 18, 16)
        setup_layout.setSpacing(8)
        setup_layout.addWidget(make_label("Параметры сканирования", "cardTitle"))
        mode_caption = make_label("Режим", "fieldLabel")
        setup_layout.addWidget(mode_caption)
        self.mode_control = SegmentedControl(
            [
                (ScanMode.FAST.value, "Быстрое (ARP)"),
                (ScanMode.EXTENDED.value, "Расширенное (ICMP + TCP)"),
            ]
        )
        self.mode_control.set_value(self._mode.value)
        self.mode_control.value_changed.connect(self._on_mode_changed)
        self.mode_control.setToolTip(
            "Быстрое: ARP-запросы в локальной подсети. Расширенное: дополнительные ICMP- и "
            "ограниченные TCP-проверки для обнаружения устройств, не отвечающих на ARP."
        )
        setup_layout.addWidget(self.mode_control, 0, Qt.AlignmentFlag.AlignLeft)

        range_header = QHBoxLayout()
        range_header.setSpacing(6)
        range_header.addWidget(make_label("Диапазон сканирования", "fieldLabel"), 1)
        self.auto_range_button = QPushButton("Диапазон сети")
        self.auto_range_button.setProperty("variant", "ghost")
        self.auto_range_button.setMinimumHeight(32)
        self.auto_range_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.auto_range_button.setToolTip("Подставить подсеть выбранного интерфейса")
        self.auto_range_button.clicked.connect(self._use_network_range)
        range_header.addWidget(self.auto_range_button)
        setup_layout.addLayout(range_header)
        self.range_edit = QLineEdit()
        self.range_edit.setMinimumHeight(36)
        self.range_edit.setPlaceholderText("Например, 192.168.1.0/24 или 192.168.1.10-192.168.1.50")
        self.range_edit.setClearButtonEnabled(False)
        self.range_edit.textChanged.connect(self._validate_range)
        setup_layout.addWidget(self.range_edit)
        self.range_hint = WrappingLabel("", "caption")
        setup_layout.addWidget(self.range_hint)
        self.range_warning = WrappingLabel("", "caption")
        setup_layout.addWidget(self.range_warning)
        setup_layout.addStretch(1)

        start_row = QHBoxLayout()
        start_row.setSpacing(8)
        limit_note = WrappingLabel(
            f"Ограничение: до {self._context.config.scan_max_hosts} адресов за одно сканирование.",
            "tertiary",
        )
        start_row.addWidget(limit_note, 1)
        self.start_button = QPushButton("Начать сканирование")
        self.start_button.setProperty("variant", "primary")
        self.start_button.setIconSize(QSize(15, 15))
        self.start_button.setMinimumHeight(36)
        self.start_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_button.clicked.connect(self._on_start_clicked)
        start_row.addWidget(self.start_button, 0, Qt.AlignmentFlag.AlignVCenter)
        setup_layout.addSpacing(2)
        setup_layout.addLayout(start_row)
        self.setup_row.addWidget(self.setup_card, 1)
        body.addLayout(self.setup_row)

        # --- Прогресс и итог
        self.progress_card = make_card()
        progress_layout = QVBoxLayout(self.progress_card)
        progress_layout.setContentsMargins(18, 14, 18, 14)
        progress_layout.setSpacing(8)
        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        self.phase_label = make_label("Подготовка", "cardTitle")
        top_row.addWidget(self.phase_label, 1)
        self.elapsed_label = make_label("", "caption")
        top_row.addWidget(self.elapsed_label)
        self.stop_button = QPushButton("Остановить")
        self.stop_button.setProperty("variant", "danger")
        self.stop_button.setIconSize(QSize(14, 14))
        self.stop_button.setMinimumHeight(34)
        self.stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_button.clicked.connect(self._on_stop_clicked)
        top_row.addWidget(self.stop_button)
        progress_layout.addLayout(top_row)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        progress_layout.addWidget(self.progress_bar)
        stats_row = QHBoxLayout()
        stats_row.setSpacing(16)
        self.checked_label = make_label("Проверено: 0", "caption")
        self.found_label = make_label("Найдено: 0", "caption")
        self.current_label = make_label("", "caption")
        self.current_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        stats_row.addWidget(self.checked_label)
        stats_row.addWidget(self.found_label)
        stats_row.addStretch(1)
        stats_row.addWidget(self.current_label, 1)
        progress_layout.addLayout(stats_row)
        self.scan_warning_banner = Banner("warning", "", tokens=self._tokens)
        progress_layout.addWidget(self.scan_warning_banner)
        self.progress_card.setVisible(False)
        body.addWidget(self.progress_card)

        # --- Результаты
        self.results_card = make_card()
        results_layout = QVBoxLayout(self.results_card)
        results_layout.setContentsMargins(0, 0, 0, 0)
        results_layout.setSpacing(0)
        results_header = QWidget()
        results_header_layout = QHBoxLayout(results_header)
        results_header_layout.setContentsMargins(16, 11, 16, 11)
        results_header_layout.setSpacing(8)
        results_header_layout.addWidget(make_label("Результаты сканирования", "cardTitle"), 1)
        self.results_count_label = make_label("Сканирование ещё не выполнялось", "caption")
        results_header_layout.addWidget(self.results_count_label)
        results_layout.addWidget(results_header)
        results_layout.addWidget(make_divider())
        self.results_stack = QStackedWidget()
        self.results_table = QTableWidget(0, 7)
        self.results_table.setHorizontalHeaderLabels(
            ["Устройство", "IP-адрес", "MAC-адрес", "Производитель", "Категория", "Ответ", "Метод"]
        )
        self.results_table.verticalHeader().setVisible(False)
        self.results_table.verticalHeader().setDefaultSectionSize(40)
        self.results_table.setShowGrid(False)
        self.results_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.results_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.results_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.results_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.results_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.results_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        results_header_view = self.results_table.horizontalHeader()
        results_header_view.setHighlightSections(False)
        results_header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        results_header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        results_header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        results_header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        results_header_view.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        results_header_view.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        results_header_view.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        self.results_table.setColumnWidth(1, 123)
        self.results_table.setColumnWidth(2, 153)
        self.results_table.setColumnWidth(3, 188)
        self.results_table.setColumnWidth(4, 112)
        self.results_table.setColumnWidth(5, 86)
        self.results_table.setColumnWidth(6, 96)
        self.results_state = StateView()
        self.results_state.action_clicked.connect(self._on_results_state_action)
        self.results_stack.addWidget(self.results_table)
        self.results_stack.addWidget(self.results_state)
        self.results_stack.setMinimumHeight(220)
        results_layout.addWidget(self.results_stack, 1)
        self.results_card.setMinimumHeight(280)
        body.addWidget(self.results_card, 1)

        self._scan_request = None
        self._banner_timer = QTimer(self)
        self._banner_timer.setSingleShot(True)
        self._banner_timer.timeout.connect(self.page_banner.hide)

        context.scanning.running_changed.connect(self._on_running_changed)
        context.scanning.progress.connect(self._on_progress)
        context.scanning.host_found.connect(self._on_host_found)
        context.scanning.finished.connect(self._on_finished)
        context.scanning.failed.connect(self._on_failed)
        context.theme.theme_changed.connect(self._apply_theme)
        self._apply_theme(self._tokens)

    # ------------------------------------------------------------------ theme
    def _apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.start_button.setIcon(icons.icon("play", "#FFFFFF", 14))
        self.stop_button.setIcon(icons.icon("stop", tokens.danger, 13))
        self.detect_button.setIcon(icons.icon("refresh", tokens.text, 15))
        self.page_banner.set_tokens(tokens)
        self.scan_warning_banner.set_tokens(tokens)
        self.results_state.set_tokens(tokens)
        self._render_arp_status()
        self._style_range_messages()
        self._refresh_results_table()

    def _render_arp_status(self) -> None:
        tokens = self._tokens
        if self._context.scanner.arp_available:
            self.arp_badge.setText("ARP доступен")
            self.arp_badge.setStyleSheet(f"color: {tokens.success}; font-size: 12px; font-weight: 600;")
        else:
            self.arp_badge.setText("ARP недоступен · ICMP-режим")
            self.arp_badge.setStyleSheet(f"color: {tokens.warning}; font-size: 12px; font-weight: 600;")

    # --------------------------------------------------------------- lifecycle
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._apply_responsive_layout(event.size().width())

    def _apply_responsive_layout(self, width: int) -> None:
        narrow = width < _STACK_BREAKPOINT
        if narrow == self._narrow:
            return
        self._narrow = narrow
        if narrow:
            self.setup_row.setDirection(QBoxLayout.Direction.TopToBottom)
            self.setup_row.setStretch(0, 0)
            self.setup_row.setStretch(1, 0)
        else:
            self.setup_row.setDirection(QBoxLayout.Direction.LeftToRight)
            self.setup_row.setStretch(0, 1)
            self.setup_row.setStretch(1, 1)

    def on_show(self) -> None:
        if self._scanning:
            return
        if not self._loaded:
            self._reload_interfaces(force=False, announce=False)
            self._loaded = True
            self._show_initial_state()
        else:
            previous = self._current_interface.name if self._current_interface else None
            interfaces = self._context.network_manager.list_interfaces(force=False)
            if not interfaces or previous not in {item.name for item in interfaces}:
                self._reload_interfaces(force=False, announce=False)

    def _show_initial_state(self) -> None:
        if self._outcome is not None:
            return
        self.results_state.set_state(
            "empty",
            "Результаты появятся здесь",
            "Проверьте диапазон и запустите сканирование. Найденные устройства будут "
            "показаны в таблице по мере обнаружения.",
            icon_name="scanner",
        )
        self.results_stack.setCurrentWidget(self.results_state)

    # --------------------------------------------------------------- interfaces
    def _on_detect_clicked(self) -> None:
        self._reload_interfaces(force=True, announce=True)

    def _reload_interfaces(self, *, force: bool, announce: bool) -> None:
        if self._scanning:
            return
        previous = self._current_interface.name if self._current_interface is not None else None
        try:
            interfaces = self._context.network_manager.list_interfaces(force=force)
        except Exception:
            logger.exception("Не удалось получить список сетевых интерфейсов")
            interfaces = []
        self._interfaces = interfaces
        selected: NetworkInterfaceInfo | None = None
        if previous:
            selected = next((item for item in interfaces if item.name == previous), None)
        if selected is None and interfaces:
            selected = next((item for item in interfaces if item.is_up), interfaces[0])
        self._current_interface = selected
        self.interface_combo.blockSignals(True)
        self.interface_combo.clear()
        for interface in interfaces:
            label = f"{interface.name} · {interface.ipv4}/{interface.prefix_length}"
            if not interface.is_up:
                label += " · не активен"
            elif interface.is_virtual:
                label += " · виртуальный"
            self.interface_combo.addItem(label, interface.name)
            self.interface_combo.setItemData(
                self.interface_combo.count() - 1,
                interface.description,
                Qt.ItemDataRole.ToolTipRole,
            )
        if selected is not None:
            index = self.interface_combo.findData(selected.name)
            self.interface_combo.setCurrentIndex(max(index, 0))
        self.interface_combo.blockSignals(False)
        self._update_connection_rows()
        if selected is not None:
            self.range_edit.blockSignals(True)
            self.range_edit.setText(selected.cidr)
            self.range_edit.blockSignals(False)
        else:
            self.range_edit.blockSignals(True)
            self.range_edit.setText("")
            self.range_edit.blockSignals(False)
        self._validate_range()
        self._style_range_messages()
        if interfaces:
            self.arp_badge.setVisible(True)
        if announce:
            if interfaces:
                self._show_page_banner("success", "Параметры сети обновлены")
            else:
                self._show_page_banner(
                    "warning",
                    "Активный сетевой интерфейс IPv4 не найден. Подключитесь к сети и повторите определение.",
                )
        elif not interfaces:
            self._show_page_banner(
                "warning",
                "Активный сетевой интерфейс IPv4 не найден. Подключитесь к сети и нажмите «Определить сеть».",
            )

    def _on_interface_changed(self, index: int) -> None:
        if index < 0 or self._scanning:
            return
        name = self.interface_combo.itemData(index)
        interface = next((item for item in self._interfaces if item.name == name), None)
        if interface is None:
            return
        self._current_interface = interface
        self._update_connection_rows()
        self.range_edit.blockSignals(True)
        self.range_edit.setText(interface.cidr)
        self.range_edit.blockSignals(False)
        self._validate_range()
        self._style_range_messages()

    def _update_connection_rows(self) -> None:
        interface = self._current_interface
        if interface is None:
            for _key, row in self.connection_rows.items():
                row.set_value("—")
            return
        self.connection_rows["ip"].set_value(interface.ipv4)
        self.connection_rows["mask"].set_value(f"{interface.netmask}  (/{interface.prefix_length})")
        self.connection_rows["gateway"].set_value(interface.gateway or "Не определён")
        self.connection_rows["dns"].set_value(", ".join(interface.dns_servers) or "Не определены")
        self.connection_rows["state"].set_value("Активен" if interface.is_up else "Не активен")

    def _use_network_range(self) -> None:
        if self._current_interface is None or self._scanning:
            return
        self.range_edit.setText(self._current_interface.cidr)
        self.range_edit.setFocus()

    def _on_mode_changed(self, value: str) -> None:
        try:
            self._mode = ScanMode(value)
        except ValueError:
            self._mode = ScanMode.EXTENDED
        self._validate_range()
        self._style_range_messages()

    # --------------------------------------------------------------- validation
    def _validate_range(self, *_args: object) -> None:
        interface = self._current_interface
        text = self.range_edit.text().strip()
        spec: RangeSpec | None = None
        error: str | None = None
        if interface is None:
            error = "Не найден активный сетевой интерфейс IPv4."
        elif not interface.is_up:
            error = "Выбранный сетевой интерфейс не активен."
        else:
            try:
                spec = self._context.network_manager.parse_range(text, interface=interface, mode=self._mode)
            except RangeTooLargeError as exc:
                error = (
                    f"Диапазон содержит {format_host_count(exc.requested)} — это больше допустимого "
                    f"предела в {exc.limit}. Укажите подсеть меньшего размера."
                )
            except RangeValidationError as exc:
                error = str(exc)
        self._range_spec = spec
        self._range_error = error
        set_property(self.range_edit, "error", bool(error))
        if error is not None:
            self.range_hint.setText(error)
            self.range_warning.setText("")
        elif spec is not None:
            self.range_hint.setText(f"{format_host_count(spec.total)} · {spec.text}")
            self.range_warning.setText("\n".join(spec.warnings))
        self._style_range_messages()
        self._update_controls_enabled()

    def _style_range_messages(self) -> None:
        tokens = self._tokens
        if self._range_error:
            self.range_hint.setStyleSheet(f"color: {tokens.danger}; font-size: 12px;")
        else:
            self.range_hint.setStyleSheet(f"color: {tokens.text_secondary}; font-size: 12px;")
        self.range_warning.setStyleSheet(f"color: {tokens.warning}; font-size: 12px;")
        self.range_warning.setVisible(bool(self.range_warning.text()))

    def _update_controls_enabled(self) -> None:
        scanning = self._scanning
        for widget in (self.interface_combo, self.auto_range_button, self.range_edit):
            widget.setEnabled(not scanning and bool(self._interfaces))
        self.detect_button.setEnabled(not scanning)
        self.mode_control.set_options_enabled(not scanning and self._current_interface is not None)
        if self._current_interface is None:
            self.auto_range_button.setEnabled(False)
        self.start_button.setEnabled(
            not scanning
            and self._current_interface is not None
            and self._range_spec is not None
            and self._range_error is None
        )
        self.start_button.setText("Сканирование выполняется…" if scanning else "Начать сканирование")
        self.stop_button.setVisible(scanning)
        self.stop_button.setEnabled(scanning)
        self.progress_card.setVisible(scanning or self._outcome is not None)

    def _on_results_state_action(self) -> None:
        if self._scanning or self._range_spec is None:
            return
        self._on_start_clicked()

    def _show_page_banner(self, kind: str, text: str) -> None:
        self._banner_timer.stop()
        self.page_banner.set_message(kind, text, visible=True)
        if kind in ("success", "info"):
            self._banner_timer.start(6000)

    # -------------------------------------------------------------------- scan
    def _collect_warnings(self, request: ScanRequest) -> list[str]:
        warnings: list[str] = []
        if self._range_spec is not None:
            warnings.extend(self._range_spec.warnings)
        if not self._context.scanner.arp_available:
            if request.mode == ScanMode.FAST:
                warnings.append(
                    "Npcap не обнаружен: вместо ARP-запросов будет выполнено ICMP-обнаружение "
                    "и точечная проверка кандидатов из системной ARP-таблицы (устройства, "
                    "не отвечающие на ICMP, тоже могут быть найдены)."
                )
            else:
                warnings.append(
                    "Npcap не обнаружен: ARP-опрос будет пропущен, обнаружение выполняется "
                    "через ICMP, ограниченные TCP-проверки и системную ARP-таблицу."
                )
        return warnings

    def _on_start_clicked(self) -> None:
        if self._scanning or self._current_interface is None or self._range_spec is None:
            return
        try:
            request = self._context.network_manager.build_scan_request(
                self._current_interface,
                self.range_edit.text(),
                self._mode,
            )
        except RangeValidationError as exc:
            self._range_error = str(exc)
            self._style_range_messages()
            self._update_controls_enabled()
            return
        dialog = ScanConfirmDialog(
            self,
            request,
            self._collect_warnings(request),
            tokens=self._tokens,
        )
        if dialog.exec() != ScanConfirmDialog.DialogCode.Accepted:
            return
        self._launch_scan(request)

    def _launch_scan(self, request: ScanRequest) -> None:
        self._scan_request = request
        self._live_hosts = {}
        self._outcome = None
        self._last_progress = None
        try:
            self._context.scanning.start(request)
        except ScanBusyError as exc:
            self._scan_request = None
            self._show_page_banner("warning", str(exc))
        except RangeValidationError as exc:
            self._scan_request = None
            self._show_page_banner("danger", str(exc))
        except Exception:
            self._scan_request = None
            logger.exception("Не удалось запустить сканирование")
            self._show_page_banner(
                "danger",
                "Не удалось запустить сканирование. Технические подробности сохранены в журнале.",
            )

    def _on_stop_clicked(self) -> None:
        if self._context.scanning.cancel():
            self.phase_label.setText("Остановка сканирования…")
            self.elapsed_label.setText("Завершаем текущие проверки…")
            self.stop_button.setEnabled(False)

    # ------------------------------------------------------------ scan signals
    def _on_running_changed(self, running: bool) -> None:
        self._scanning = running
        if running:
            self._banner_timer.stop()
            self.page_banner.hide()
            self.phase_label.setText("Подготовка")
            self.elapsed_label.setText("")
            self.progress_bar.setValue(0)
            self.checked_label.setText("Проверено: 0")
            self.found_label.setText("Найдено: 0")
            self.current_label.setText("")
            self.scan_warning_banner.setVisible(False)
            self.results_count_label.setText("Сканирование выполняется…")
            self.results_state.set_state(
                "loading",
                "Поиск устройств…",
                f"Проверяется диапазон {self._scan_request.range_text if self._scan_request else ''}.",
            )
            self.results_stack.setCurrentWidget(self.results_state)
        self._update_controls_enabled()

    def _on_progress(self, progress: ScanProgress) -> None:
        self._last_progress = progress
        self.phase_label.setText(progress.phase_label)
        self.elapsed_label.setText(f"Прошло {format_duration_ms(int(progress.elapsed_seconds * 1000))}")
        self.progress_bar.setValue(max(0, min(100, progress.percent)))
        self.checked_label.setText(f"Проверено: {progress.checked} из {progress.total}")
        self.found_label.setText(f"Найдено: {progress.discovered}")
        if progress.current_target:
            self.current_label.setText(f"Текущий диапазон: {progress.current_target}")
        if not self._live_hosts and self._scanning:
            self.results_state.set_state(
                "loading",
                "Поиск устройств…",
                f"{progress.phase_label}: {progress.current_target}",
            )
            self.results_stack.setCurrentWidget(self.results_state)

    def _on_host_found(self, device: DiscoveredDevice) -> None:
        self._live_hosts[device.host.ip_address] = device
        self.results_count_label.setText(f"Найдено: {len(self._live_hosts)}")
        self._refresh_results_table()
        self.results_stack.setCurrentWidget(self.results_table)

    def _on_finished(self, outcome: ScanOutcome) -> None:
        self._outcome = outcome
        self._scanning = False
        self._live_hosts = {device.host.ip_address: device for device in outcome.discovered}
        self.phase_label.setText(
            "Сканирование завершено"
            if outcome.status == ScanStatus.COMPLETED.value
            else "Сканирование остановлено"
        )
        self.elapsed_label.setText(f"Длительность: {format_duration_ms(outcome.duration_ms)}")
        self.checked_label.setText(f"Проверено: {outcome.checked_count} из {outcome.total_count}")
        self.found_label.setText(f"Найдено: {outcome.discovered_count}")
        self.current_label.setText(f"Новых устройств: {outcome.new_count}")
        if outcome.status == ScanStatus.COMPLETED.value:
            self.progress_bar.setValue(100)
        if outcome.warnings:
            self.scan_warning_banner.set_message("warning", "\n\n".join(outcome.warnings), visible=True)
        else:
            self.scan_warning_banner.setVisible(False)
        self._refresh_results_table()
        self.results_count_label.setText(
            f"Найдено: {outcome.discovered_count}  ·  новых: {outcome.new_count}"
        )
        if outcome.discovered_count == 0:
            if outcome.status == ScanStatus.CANCELLED.value:
                self.results_state.set_state(
                    "empty",
                    "Сканирование остановлено",
                    "Сканирование было остановлено до обнаружения устройств.",
                    action_text="Начать сканирование",
                    icon_name="scanner",
                )
            else:
                self.results_state.set_state(
                    "empty",
                    "Устройства не найдены",
                    f"В диапазоне {outcome.network_range} не обнаружено ни одного устройства. "
                    "Проверьте выбранный интерфейс и диапазон; для других подсетей используйте "
                    "расширенное сканирование.",
                    action_text="Сканировать снова",
                    icon_name="search",
                )
            self.results_stack.setCurrentWidget(self.results_state)
        else:
            self.results_stack.setCurrentWidget(self.results_table)
        self._update_controls_enabled()

    def _on_failed(self, message: str) -> None:
        self._scanning = False
        self._outcome = None
        self._live_hosts = {}
        self._scan_request = None
        self.progress_card.setVisible(False)
        self.results_count_label.setText("Сканирование не выполнено")
        self.results_state.set_state(
            "error", "Не удалось выполнить сканирование", message, action_text="Повторить", icon_name="alert"
        )
        self.results_stack.setCurrentWidget(self.results_state)
        self._show_page_banner("danger", message)
        self._update_controls_enabled()

    # ----------------------------------------------------------------- results
    def _refresh_results_table(self) -> None:
        devices = sorted(
            self._live_hosts.values(),
            key=lambda item: int(ipaddress.IPv4Address(item.host.ip_address)),
        )
        table = self.results_table
        table.setUpdatesEnabled(False)
        table.setRowCount(len(devices))
        mono = QFont("Cascadia Mono")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPixelSize(12)
        for row, device in enumerate(devices):
            host = device.host
            base_name = host.hostname or device.vendor or host.ip_address
            markers: list[str] = []
            if device.is_gateway:
                markers.append("Шлюз")
            if device.is_local:
                markers.append("Это устройство")
            name = f"{' · '.join(markers)} · {base_name}" if markers else base_name
            try:
                mac = normalize_mac(host.mac_address) if host.mac_address else None
            except ValueError:
                mac = None
            method = _METHOD_LABELS.get(host.discovery_method, host.discovery_method.upper())
            if host.discovery_method == "tcp" and host.open_ports:
                method += " · " + ", ".join(str(port) for port in host.open_ports)
            values = [
                (name, None),
                (host.ip_address, mono),
                (mac or "—", mono),
                (device.vendor or "Не определён", None),
                (TYPE_LABELS.get(device.device_type.value, device.device_type.value), None),
                (format_ms(host.response_time_ms), None),
                (method, None),
            ]
            for column, (text, font) in enumerate(values):
                item = table.item(row, column)
                if item is None:
                    item = QTableWidgetItem()
                    item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
                    table.setItem(row, column, item)
                item.setText(text)
                item.setToolTip(escape_tooltip(text))
                if font is not None:
                    item.setFont(font)
        table.setUpdatesEnabled(True)
        table.viewport().update()
