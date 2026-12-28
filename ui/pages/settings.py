"""Настройки NetWatch: оформление, мониторинг, сеть, данные и сведения о приложении."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QSize, QStandardPaths, Qt, QThreadPool, QTimer
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QBoxLayout,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.constants import APP_NAME, APP_VERSION, MONITOR_INTERVAL_CHOICES
from database.repositories import DeviceRepository
from models.device import ScanMode
from services.export_service import ExportSummary, ExportWorker
from services.monitoring_service import MonitorCycleOutcome
from ui.components.banner import Banner
from ui.components.common import PageHeader, WrappingLabel, make_divider, make_label
from ui.components.controls import SegmentedControl, ToggleSwitch
from ui.formatting import database_size, format_interval, format_relative, format_size
from ui.navigation import LogoMark
from ui.styles import icons
from ui.styles.tokens import ThemeTokens

if TYPE_CHECKING:
    from app.application import AppContext

logger = logging.getLogger(__name__)

_STACK_BREAKPOINT = 1000


class _SettingRow(QWidget):
    def __init__(
        self,
        title: str,
        description: str = "",
        control: QWidget | None = None,
        *,
        title_role: str = "value",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(14)
        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(2)
        self.title_label = WrappingLabel(title, title_role)
        self.title_label.setStyleSheet("font-size: 13px; font-weight: 600;")
        text_layout.addWidget(self.title_label)
        if description:
            self.description_label = WrappingLabel(description, "caption")
            text_layout.addWidget(self.description_label)
        layout.addLayout(text_layout, 1)
        self.control = control
        if control is not None:
            layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)


class _SectionCard(QFrame):
    def __init__(self, title: str, subtitle: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "card")
        self.layout_box = QVBoxLayout(self)
        self.layout_box.setContentsMargins(18, 16, 18, 16)
        self.layout_box.setSpacing(6)
        header = QVBoxLayout()
        header.setSpacing(2)
        header.addWidget(make_label(title, "sectionTitle"))
        if subtitle:
            subtitle_label = WrappingLabel(subtitle, "caption")
            header.addWidget(subtitle_label)
        self.layout_box.addLayout(header)
        self.layout_box.addSpacing(4)

    def add_row(self, row: QWidget) -> None:
        self.layout_box.addWidget(row)

    def add_divider(self) -> None:
        self.layout_box.addSpacing(2)
        self.layout_box.addWidget(make_divider())
        self.layout_box.addSpacing(2)

    def add_widget(self, widget: QWidget) -> None:
        self.layout_box.addWidget(widget)

    def add_layout(self, layout: QHBoxLayout | QVBoxLayout) -> None:
        self.layout_box.addLayout(layout)


class SettingsPage(QWidget):
    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._context = context
        self._tokens = context.theme.tokens
        self._loaded = False
        self._syncing = False
        self._narrow = False
        self._last_cycle_text = ""
        self._export_worker: ExportWorker | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 24)
        root.setSpacing(12)

        self.header = PageHeader(
            "Настройки",
            "Оформление, мониторинг, параметры сети и локальное хранение данных.",
        )
        self.autosave_hint = make_label("Изменения сохраняются автоматически", "caption")
        self.header.add_action(self.autosave_hint)
        root.addWidget(self.header)

        self.banner = Banner("info", "", tokens=self._tokens)
        root.addWidget(self.banner)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        self._columns_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, content)
        self._columns_layout.setContentsMargins(0, 2, 10, 12)
        self._columns_layout.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(14)
        right = QVBoxLayout()
        right.setSpacing(14)
        self._columns_layout.addLayout(left, 1)
        self._columns_layout.addLayout(right, 1)
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        # ============================================================ Оформление
        appearance = _SectionCard("Оформление")
        self.theme_control = SegmentedControl([("light", "Светлая"), ("dark", "Тёмная")])
        self.theme_control.value_changed.connect(self._on_theme_changed)
        appearance.add_row(
            _SettingRow(
                "Тема интерфейса",
                "Светлое или тёмное оформление всех страниц.",
                self.theme_control,
            )
        )
        appearance.add_divider()
        self.reduce_motion_switch = ToggleSwitch()
        self.reduce_motion_switch.toggled.connect(self._on_reduce_motion_changed)
        appearance.add_row(
            _SettingRow(
                "Уменьшить анимации",
                "Отключить плавные переходы между страницами и анимацию переключателей.",
                self.reduce_motion_switch,
            )
        )
        left.addWidget(appearance)

        # ============================================================= Мониторинг
        monitoring = _SectionCard(
            "Мониторинг",
            "Периодическая проверка доступности и автоматическое обнаружение новых устройств.",
        )
        self.monitor_switch = ToggleSwitch()
        self.monitor_switch.toggled.connect(self._on_monitor_toggled)
        monitoring.add_row(
            _SettingRow(
                "Периодический мониторинг",
                "Выключен по умолчанию. При включении NetWatch начинает периодические проверки.",
                self.monitor_switch,
            )
        )
        monitoring.add_divider()
        self.interval_combo = QComboBox()
        for seconds in MONITOR_INTERVAL_CHOICES:
            self.interval_combo.addItem(format_interval(seconds), seconds)
        self.interval_combo.setMinimumWidth(138)
        self.interval_combo.currentIndexChanged.connect(self._on_interval_changed)
        monitoring.add_row(
            _SettingRow(
                "Интервал проверки",
                "Как часто проверять доступность уже известных устройств.",
                self.interval_combo,
            )
        )
        monitoring.add_divider()
        self.discover_switch = ToggleSwitch()
        self.discover_switch.toggled.connect(self._on_discover_changed)
        monitoring.add_row(
            _SettingRow(
                "Обнаруживать новые устройства",
                "Повторять быстрое сканирование последнего диапазона "
                "(до 256 адресов, не чаще раза в 30 секунд).",
                self.discover_switch,
            )
        )
        monitoring.add_divider()
        status_block = QWidget()
        status_layout = QVBoxLayout(status_block)
        status_layout.setContentsMargins(0, 4, 0, 2)
        status_layout.setSpacing(4)
        status_row = QHBoxLayout()
        status_row.setSpacing(7)
        self.monitor_dot = QLabel()
        self.monitor_dot.setFixedSize(8, 8)
        self.monitor_status_label = make_label("Мониторинг выключен", "value")
        self.monitor_status_label.setStyleSheet("font-size: 12px; font-weight: 600;")
        status_row.addWidget(self.monitor_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        status_row.addWidget(self.monitor_status_label, 1)
        status_layout.addLayout(status_row)
        self.monitor_detail_label = make_label("Проверки не выполняются.", "caption")
        self.monitor_detail_label.setWordWrap(True)
        status_layout.addWidget(self.monitor_detail_label)
        monitoring.add_widget(status_block)
        left.addWidget(monitoring)

        # ========================================================= Сеть и сканер
        network = _SectionCard("Сеть и сканирование")
        self.network_name_edit = QLineEdit()
        self.network_name_edit.setMaxLength(64)
        self.network_name_edit.setPlaceholderText("Локальная сеть")
        self.network_name_edit.setMinimumWidth(170)
        self.network_name_edit.editingFinished.connect(self._on_network_name_changed)
        network.add_row(
            _SettingRow(
                "Название сети",
                "Отображается в верхней карточке панели обзора.",
                self.network_name_edit,
            )
        )
        network.add_divider()
        self.scan_mode_combo = QComboBox()
        self.scan_mode_combo.addItem("Быстрое (ARP)", ScanMode.FAST.value)
        self.scan_mode_combo.addItem("Расширенное (ARP + ICMP + TCP)", ScanMode.EXTENDED.value)
        self.scan_mode_combo.setMinimumWidth(170)
        self.scan_mode_combo.currentIndexChanged.connect(self._on_default_mode_changed)
        network.add_row(
            _SettingRow(
                "Режим сканирования по умолчанию",
                "Предлагается при первом открытии сканера.",
                self.scan_mode_combo,
            )
        )
        limits_note = WrappingLabel(
            "Ограничения безопасности: до 1024 адресов за сканирование, не более 32 параллельных "
            "проверок, тайм-ауты на каждый сетевой запрос. Быстрый режим работает только в пределах "
            "локальной подсети.",
            "caption",
        )
        network.add_divider()
        network.add_widget(limits_note)
        left.addWidget(network)
        left.addStretch(1)

        # ======================================================= Данные и хранение
        data_card = _SectionCard(
            "Данные и хранение",
            "Всё хранится локально на этом компьютере и не передаётся сторонним серверам.",
        )
        self.db_path_label = WrappingLabel("—", "caption")
        self.db_path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.db_path_label.setStyleSheet(
            "font-family: 'Cascadia Mono', 'Consolas', monospace; font-size: 11px;"
        )
        self.db_size_label = make_label("—", "caption")
        data_card.add_widget(make_label("База данных", "fieldLabel"))
        data_card.add_widget(self.db_path_label)
        data_card.add_widget(self.db_size_label)
        data_card.add_divider()
        self.oui_info_label = WrappingLabel("—", "secondary")
        self.oui_info_label.setStyleSheet("font-size: 12px;")
        data_card.add_widget(make_label("База производителей MAC (IEEE OUI)", "fieldLabel"))
        data_card.add_widget(self.oui_info_label)
        data_card.add_divider()
        retention_block = QWidget()
        retention_layout = QVBoxLayout(retention_block)
        retention_layout.setContentsMargins(0, 0, 0, 0)
        retention_layout.setSpacing(5)
        retention_row = QHBoxLayout()
        retention_row.setSpacing(12)
        retention_text = QVBoxLayout()
        retention_text.setSpacing(2)
        retention_title = make_label("Срок хранения истории", "value")
        retention_title.setStyleSheet("font-size: 13px; font-weight: 600;")
        retention_caption = WrappingLabel(
            "Старые события, проверки, сеансы и результаты диагностики удаляются при запуске и "
            "изменении срока. Каталог устройств сохраняется.",
            "caption",
        )
        retention_text.addWidget(retention_title)
        retention_text.addWidget(retention_caption)
        retention_row.addLayout(retention_text, 1)
        self.retention_spin = QSpinBox()
        self.retention_spin.setRange(7, 365)
        self.retention_spin.setSuffix(" дн.")
        self.retention_spin.setFixedWidth(96)
        self.retention_spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.retention_spin.editingFinished.connect(self._on_retention_changed)
        retention_row.addWidget(self.retention_spin, 0, Qt.AlignmentFlag.AlignVCenter)
        retention_layout.addLayout(retention_row)
        data_card.add_widget(retention_block)
        data_card.add_divider()
        export_row = QHBoxLayout()
        export_row.setSpacing(8)
        export_text = QVBoxLayout()
        export_text.setSpacing(2)
        export_title = make_label("Экспорт каталога устройств", "value")
        export_title.setStyleSheet("font-size: 13px; font-weight: 600;")
        export_caption = WrappingLabel(
            "CSV (UTF-8 с BOM) или JSON. Экспортируются все устройства каталога.", "caption"
        )
        export_text.addWidget(export_title)
        export_text.addWidget(export_caption)
        export_row.addLayout(export_text, 1)
        self.export_csv_button = QPushButton("CSV")
        self.export_csv_button.setProperty("variant", "secondary")
        self.export_csv_button.setIconSize(QSize(15, 15))
        self.export_csv_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_csv_button.clicked.connect(lambda: self._start_export("csv"))
        self.export_json_button = QPushButton("JSON")
        self.export_json_button.setProperty("variant", "secondary")
        self.export_json_button.setIconSize(QSize(15, 15))
        self.export_json_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_json_button.clicked.connect(lambda: self._start_export("json"))
        export_row.addWidget(self.export_csv_button, 0, Qt.AlignmentFlag.AlignVCenter)
        export_row.addWidget(self.export_json_button, 0, Qt.AlignmentFlag.AlignVCenter)
        data_card.add_layout(export_row)
        right.addWidget(data_card)

        # ============================================================ О приложении
        about = _SectionCard("О приложении")
        brand_row = QHBoxLayout()
        brand_row.setSpacing(11)
        self.logo = LogoMark(self._tokens)
        self.logo.setFixedSize(32, 32)
        brand_text = QVBoxLayout()
        brand_text.setSpacing(0)
        brand_text.addWidget(make_label(APP_NAME, "brand"))
        version_label = make_label(f"Версия {APP_VERSION}", "caption")
        brand_text.addWidget(version_label)
        brand_row.addWidget(self.logo, 0, Qt.AlignmentFlag.AlignVCenter)
        brand_row.addLayout(brand_text, 1)
        about.layout_box.addLayout(brand_row)
        description = WrappingLabel(
            "Настольное приложение для обнаружения устройств, мониторинга доступности, "
            "визуализации топологии и диагностики локальных IPv4-сетей. Работает локально: "
            "сведения о сети не отправляются сторонним серверам.",
            "secondary",
        )
        about.add_widget(description)
        tech = WrappingLabel(
            "Python 3.12 · PySide6 · SQLAlchemy · SQLite · Scapy · PyQtGraph · Pydantic Settings",
            "caption",
        )
        about.add_widget(tech)
        about.add_divider()
        license_label = make_label("Лицензия MIT", "value")
        license_label.setStyleSheet("font-size: 12px; font-weight: 600;")
        about.add_widget(license_label)
        self.disclaimer = Banner(
            "info",
            "Используйте сканирование только в сетях, которыми владеете или на использование "
            "которых у вас есть разрешение.",
            tokens=self._tokens,
        )
        about.add_widget(self.disclaimer)
        right.addWidget(about)
        right.addStretch(1)

        self._banner_timer = QTimer(self)
        self._banner_timer.setSingleShot(True)
        self._banner_timer.timeout.connect(self.banner.hide)
        self._export_pool = QThreadPool(self)
        self._export_pool.setMaxThreadCount(1)

        context.monitoring.enabled_changed.connect(self._refresh_monitoring_status)
        context.monitoring.busy_changed.connect(self._refresh_monitoring_status)
        context.monitoring.cycle_finished.connect(self._on_monitor_cycle_finished)
        context.monitoring.failed.connect(self._on_monitor_failed)
        context.events.preferences_changed.connect(self._on_preferences_changed)
        context.theme.theme_changed.connect(self._apply_theme)
        self._sync_controls()
        self._apply_theme(self._tokens)

    # ------------------------------------------------------------------ theme
    def _apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.banner.set_tokens(tokens)
        self.disclaimer.set_tokens(tokens)
        self.logo.set_tokens(tokens)
        self.export_csv_button.setIcon(icons.icon("download", tokens.text, 15))
        self.export_json_button.setIcon(icons.icon("download", tokens.text, 15))
        self._refresh_monitoring_status()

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
            self._columns_layout.setDirection(QBoxLayout.Direction.TopToBottom)
            self._columns_layout.setStretch(0, 0)
            self._columns_layout.setStretch(1, 0)
        else:
            self._columns_layout.setDirection(QBoxLayout.Direction.LeftToRight)
            self._columns_layout.setStretch(0, 1)
            self._columns_layout.setStretch(1, 1)

    def on_show(self) -> None:
        self._loaded = True
        self._sync_controls()
        self._refresh_data_info()
        self._refresh_monitoring_status()

    def _on_preferences_changed(self, _preferences: object) -> None:
        self._sync_controls()
        self._refresh_monitoring_status()

    def _sync_controls(self) -> None:
        preferences = self._context.preferences
        self._syncing = True
        try:
            self.theme_control.set_value(preferences.theme)
            self.reduce_motion_switch.set_checked_silently(preferences.reduce_motion)
            self.reduce_motion_switch.set_reduce_motion(preferences.reduce_motion)
            self.monitor_switch.set_checked_silently(preferences.monitor_enabled)
            index = self.interval_combo.findData(preferences.monitor_interval)
            self.interval_combo.setCurrentIndex(index if index >= 0 else 0)
            self.discover_switch.set_checked_silently(preferences.monitor_discover_new)
            if self.network_name_edit.text().strip() != preferences.network_name:
                self.network_name_edit.setText(preferences.network_name)
            mode_index = self.scan_mode_combo.findData(preferences.default_scan_mode.value)
            self.scan_mode_combo.setCurrentIndex(mode_index if mode_index >= 0 else 0)
            self.retention_spin.setValue(preferences.history_retention_days)
            self.interval_combo.setEnabled(preferences.monitor_enabled)
            self.discover_switch.setEnabled(preferences.monitor_enabled)
        finally:
            self._syncing = False

    # -------------------------------------------------------------- preferences
    def _save(self, **changes: Any) -> None:
        try:
            self._context.save_preferences(**changes)
        except Exception:
            logger.exception("Не удалось сохранить настройки")
            self._show_banner(
                "danger",
                "Не удалось сохранить настройки. Проверьте введённые значения; подробности в журнале.",
            )
            self._sync_controls()
            return
        self._show_banner("success", "Настройки сохранены")

    def _on_theme_changed(self, value: str) -> None:
        if self._syncing or value == self._context.preferences.theme:
            return
        self._save(theme=value)

    def _on_reduce_motion_changed(self, checked: bool) -> None:
        if self._syncing or checked == self._context.preferences.reduce_motion:
            return
        self._save(reduce_motion=checked)

    def _on_monitor_toggled(self, checked: bool) -> None:
        if self._syncing or checked == self._context.preferences.monitor_enabled:
            return
        self._save(monitor_enabled=checked)

    def _on_interval_changed(self, _index: int) -> None:
        if self._syncing:
            return
        value = self.interval_combo.currentData()
        if value is None or int(value) == self._context.preferences.monitor_interval:
            return
        self._save(monitor_interval=int(value))

    def _on_discover_changed(self, checked: bool) -> None:
        if self._syncing or checked == self._context.preferences.monitor_discover_new:
            return
        self._save(monitor_discover_new=checked)

    def _on_network_name_changed(self) -> None:
        if self._syncing:
            return
        cleaned = " ".join(self.network_name_edit.text().split()) or "Локальная сеть"
        if self.network_name_edit.text() != cleaned:
            self.network_name_edit.setText(cleaned)
        if cleaned == self._context.preferences.network_name:
            return
        self._save(network_name=cleaned)

    def _on_default_mode_changed(self, _index: int) -> None:
        if self._syncing:
            return
        value = str(self.scan_mode_combo.currentData() or ScanMode.FAST.value)
        if value == self._context.preferences.default_scan_mode.value:
            return
        try:
            mode = ScanMode(value)
        except ValueError:
            return
        self._save(default_scan_mode=mode)

    def _on_retention_changed(self) -> None:
        if self._syncing:
            return
        value = int(self.retention_spin.value())
        if value == self._context.preferences.history_retention_days:
            return
        self._save(history_retention_days=value)

    # --------------------------------------------------------------- monitoring
    def _refresh_monitoring_status(self, *_args: object) -> None:
        tokens = self._tokens
        enabled = self._context.monitoring.is_enabled
        busy = self._context.monitoring.is_busy
        interval = self._context.preferences.monitor_interval
        if not enabled:
            dot_color = tokens.neutral
            status_text = "Мониторинг выключен"
            detail = "Проверки не выполняются. Включите переключатель, чтобы начать периодический мониторинг."
        elif busy:
            dot_color = tokens.accent
            status_text = "Выполняется цикл мониторинга…"
            detail = self._last_cycle_text or f"Интервал проверки: {format_interval(interval)}."
        else:
            dot_color = tokens.success
            status_text = f"Мониторинг активен · {format_interval(interval)}"
            detail = self._last_cycle_text or "Ожидание первого цикла проверки."
        self.monitor_dot.setStyleSheet(f"background: {dot_color}; border-radius: 4px; border: none;")
        self.monitor_status_label.setText(status_text)
        self.monitor_detail_label.setText(detail)

    def _on_monitor_cycle_finished(self, outcome: MonitorCycleOutcome) -> None:
        details = (
            f"Последний цикл: проверено {outcome.checked_count}, отвечают {outcome.online_count}, "
            f"не отвечают {outcome.unreachable_count + outcome.offline_count}, новых {outcome.new_count} · "
            f"{format_relative(outcome.finished_at)}."
        )
        if outcome.warnings:
            details += " " + " ".join(outcome.warnings)
        self._last_cycle_text = details
        self._refresh_monitoring_status()

    def _on_monitor_failed(self, message: str) -> None:
        self._last_cycle_text = f"Последний цикл завершился ошибкой: {message}"
        self._refresh_monitoring_status()

    # -------------------------------------------------------------------- data
    def _refresh_data_info(self) -> None:
        tokens = self._tokens
        path = self._context.config.database_path
        self.db_path_label.setText(str(path))
        self.db_path_label.setStyleSheet(
            "font-family: 'Cascadia Mono', 'Consolas', monospace; font-size: 11px; "
            f"color: {tokens.text_secondary};"
        )
        try:
            size = database_size(path)
            self.db_size_label.setText(f"Размер файлов базы данных: {format_size(size)}")
        except OSError:
            self.db_size_label.setText("Размер базы данных определить не удалось")
        self.db_size_label.setStyleSheet(f"color: {tokens.text_secondary}; font-size: 12px;")
        self.oui_info_label.setText(
            f"Загружено записей: {len(self._context.oui)}. Используется локальный файл oui.csv; "
            "приложение не обращается к внешним сервисам для определения производителей."
        )
        self.oui_info_label.setStyleSheet(f"color: {tokens.text_secondary}; font-size: 12px;")

    # ------------------------------------------------------------------ export
    def _start_export(self, fmt: str) -> None:
        if self._export_worker is not None:
            self._show_banner("warning", "Экспорт уже выполняется. Дождитесь его завершения.")
            return
        try:
            with self._context.db.session() as session:
                devices = DeviceRepository(session).list_all()
        except Exception:
            logger.exception("Не удалось прочитать устройства для экспорта")
            self._show_banner("danger", "Не удалось прочитать каталог устройств. Подробности в журнале.")
            return
        if not devices:
            self._show_banner("warning", "Нет устройств для экспорта")
            return
        documents = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        directory = Path(documents) if documents else Path.home()
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        default_path = str(directory / f"netwatch-devices-{stamp}.{fmt}")
        file_filter = "CSV (*.csv)" if fmt == "csv" else "JSON (*.json)"
        chosen, _ = QFileDialog.getSaveFileName(self, "Экспорт каталога устройств", default_path, file_filter)
        if not chosen:
            return
        target = Path(chosen)
        if target.suffix.lower() != f".{fmt}":
            target = target.with_name(f"{target.name}.{fmt}")
        worker = ExportWorker(self._context.export_service, devices, str(target), fmt)
        worker.signals.finished.connect(self._on_export_finished)
        worker.signals.failed.connect(self._on_export_failed)
        self._export_worker = worker
        self._set_export_enabled(False)
        self._show_banner("info", f"Экспорт {len(devices)} устройств в {fmt.upper()}…")
        self._export_pool.start(worker)

    def _set_export_enabled(self, enabled: bool) -> None:
        self.export_csv_button.setEnabled(enabled)
        self.export_json_button.setEnabled(enabled)

    def _on_export_finished(self, summary: ExportSummary) -> None:
        self._export_worker = None
        self._set_export_enabled(True)
        self._refresh_data_info()
        self._show_banner(
            "success",
            f"Экспортировано устройств: {summary.count}. Файл сохранён: {summary.path}",
        )

    def _on_export_failed(self, message: str) -> None:
        self._export_worker = None
        self._set_export_enabled(True)
        self._show_banner("danger", message)

    def shutdown_export(self, timeout_ms: int = 3000) -> bool:
        return bool(self._export_pool.waitForDone(timeout_ms))

    def _show_banner(self, kind: str, text: str) -> None:
        self._banner_timer.stop()
        self.banner.set_message(kind, text, visible=True)
        if kind in ("success", "info"):
            self._banner_timer.start(6000)
