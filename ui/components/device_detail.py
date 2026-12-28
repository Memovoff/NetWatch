"""Правая панель подробной информации об устройстве."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.constants import TYPE_LABELS
from core.validators import normalize_tags
from database.models import Device
from database.repositories import DeviceHistoryEntry, DeviceRepository
from models.device import DeviceType
from services.diagnostics_service import (
    DeviceDiagnosticsOutcome,
    DiagnosticsBusyError,
)
from ui.components.common import (
    IconTile,
    InfoRow,
    WrappingLabel,
    make_divider,
    make_label,
)
from ui.components.device_card import icon_for_type
from ui.components.state_view import Spinner
from ui.components.status_indicator import StatusPill
from ui.formatting import format_datetime, format_ms, format_relative, format_short_datetime
from ui.styles import icons
from ui.styles.tokens import ThemeTokens

if TYPE_CHECKING:
    from app.application import AppContext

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
            continue
        child = item.layout()
        if isinstance(child, (QVBoxLayout, QHBoxLayout)):
            _clear_layout(child)


class DeviceDetailPanel(QFrame):
    closed = Signal()
    notify = Signal(str, str)

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._context = context
        self._tokens = context.theme.tokens
        self._device: Device | None = None
        self._editing = False
        self._diag_results: dict[int, DeviceDiagnosticsOutcome] = {}
        self._diag_errors: dict[int, str] = {}
        self._diag_pending_id: int | None = None
        self.setProperty("role", "card")
        self.setMinimumWidth(320)
        self.setMaximumWidth(392)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QWidget()
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(18, 16, 12, 12)
        header_layout.setSpacing(10)
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(11)
        self.icon_tile = IconTile("unknown", icon_size=20, tile_size=42)
        top_row.addWidget(self.icon_tile, 0, Qt.AlignmentFlag.AlignTop)
        title_layout = QVBoxLayout()
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(2)
        self.name_label = WrappingLabel("", "sectionTitle")
        self.name_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.subtitle_label = WrappingLabel("", "caption")
        title_layout.addWidget(self.name_label)
        title_layout.addWidget(self.subtitle_label)
        top_row.addLayout(title_layout, 1)
        self.close_button = QPushButton()
        self.close_button.setProperty("variant", "icon")
        self.close_button.setToolTip("Закрыть панель")
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.setFixedSize(30, 30)
        self.close_button.clicked.connect(self.closed.emit)
        top_row.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignTop)
        header_layout.addLayout(top_row)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(6)
        self.status_pill = StatusPill("unknown")
        status_row.addWidget(self.status_pill)
        self.role_chips_layout = QHBoxLayout()
        self.role_chips_layout.setContentsMargins(0, 0, 0, 0)
        self.role_chips_layout.setSpacing(6)
        status_row.addLayout(self.role_chips_layout, 1)
        header_layout.addLayout(status_row)
        self.flags_container = QWidget()
        self.flags_layout = QHBoxLayout(self.flags_container)
        self.flags_layout.setContentsMargins(0, 0, 0, 0)
        self.flags_layout.setSpacing(6)
        self.flags_container.setVisible(False)
        header_layout.addWidget(self.flags_container)
        root.addWidget(header)
        root.addWidget(make_divider())

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(18, 14, 18, 18)
        content_layout.setSpacing(12)
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        self.action_row = QWidget()
        action_layout = QHBoxLayout(self.action_row)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(8)
        self.edit_button = QPushButton("Изменить")
        self.edit_button.setProperty("variant", "secondary")
        self.edit_button.setIconSize(QSize(15, 15))
        self.edit_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edit_button.clicked.connect(lambda: self._set_edit_mode(True))
        self.diag_button = QPushButton("Проверить")
        self.diag_button.setProperty("variant", "primary")
        self.diag_button.setIconSize(QSize(15, 15))
        self.diag_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.diag_button.clicked.connect(self._on_diag_clicked)
        action_layout.addWidget(self.edit_button, 1)
        action_layout.addWidget(self.diag_button, 1)
        content_layout.addWidget(self.action_row)

        # --- режим просмотра
        self.view_box = QWidget()
        view_layout = QVBoxLayout(self.view_box)
        view_layout.setContentsMargins(0, 0, 0, 0)
        view_layout.setSpacing(0)
        self.rows: dict[str, InfoRow] = {
            "ip": InfoRow("IP-адрес"),
            "mac": InfoRow("MAC-адрес"),
            "vendor": InfoRow("Производитель"),
            "hostname": InfoRow("Hostname"),
            "category": InfoRow("Категория"),
            "first_seen": InfoRow("Первое обнаружение"),
            "last_seen": InfoRow("Последнее обнаружение"),
            "detections": InfoRow("Обнаружений"),
            "response": InfoRow("Время ответа"),
            "method": InfoRow("Метод проверки"),
            "tags": InfoRow("Метки"),
            "notes": InfoRow("Заметка"),
        }
        for row in self.rows.values():
            row.name_label.setFixedWidth(128)
            view_layout.addWidget(row)
        self.category_hint = WrappingLabel("", "caption")
        view_layout.addSpacing(4)
        view_layout.addWidget(self.category_hint)
        content_layout.addWidget(self.view_box)

        # --- режим редактирования
        self.edit_box = QWidget()
        edit_layout = QVBoxLayout(self.edit_box)
        edit_layout.setContentsMargins(0, 0, 0, 0)
        edit_layout.setSpacing(6)
        edit_layout.addWidget(self._field_label("Пользовательское имя"))
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Например, «Роутер в гостиной»")
        self.name_edit.setMaxLength(100)
        edit_layout.addWidget(self.name_edit)
        edit_layout.addSpacing(4)
        edit_layout.addWidget(self._field_label("Категория"))
        self.category_combo = QComboBox()
        for device_type in DeviceType:
            self.category_combo.addItem(TYPE_LABELS[device_type.value], device_type.value)
        edit_layout.addWidget(self.category_combo)
        edit_layout.addSpacing(4)
        edit_layout.addWidget(self._field_label("Метки (через запятую)"))
        self.tags_edit = QLineEdit()
        self.tags_edit.setPlaceholderText("например, работа, доверенное")
        self.tags_edit.setMaxLength(240)
        edit_layout.addWidget(self.tags_edit)
        edit_layout.addSpacing(4)
        edit_layout.addWidget(self._field_label("Заметка"))
        self.notes_edit = QTextEdit()
        self.notes_edit.setPlaceholderText("Произвольная заметка об устройстве")
        self.notes_edit.setFixedHeight(84)
        edit_layout.addWidget(self.notes_edit)
        checks = QHBoxLayout()
        checks.setSpacing(16)
        self.favorite_check = QCheckBox("Избранное")
        self.trusted_check = QCheckBox("Доверенное")
        checks.addWidget(self.favorite_check)
        checks.addWidget(self.trusted_check)
        checks.addStretch(1)
        edit_layout.addSpacing(4)
        edit_layout.addLayout(checks)
        edit_buttons = QHBoxLayout()
        edit_buttons.setSpacing(8)
        self.cancel_edit_button = QPushButton("Отмена")
        self.cancel_edit_button.setProperty("variant", "secondary")
        self.cancel_edit_button.clicked.connect(lambda: self._set_edit_mode(False))
        self.save_button = QPushButton("Сохранить")
        self.save_button.setProperty("variant", "primary")
        self.save_button.clicked.connect(self._save)
        edit_buttons.addWidget(self.cancel_edit_button, 1)
        edit_buttons.addWidget(self.save_button, 1)
        edit_layout.addSpacing(6)
        edit_layout.addLayout(edit_buttons)
        self.edit_box.setVisible(False)
        content_layout.addWidget(self.edit_box)

        content_layout.addWidget(make_divider())
        content_layout.addWidget(make_label("Диагностика устройства", "cardTitle"))
        hint = WrappingLabel(
            "ICMP-проверка, обратное разрешение имени и TCP-подключения к ограниченному "
            "набору общеизвестных портов.",
            "caption",
        )
        content_layout.addWidget(hint)
        self.diag_layout = QVBoxLayout()
        self.diag_layout.setContentsMargins(0, 2, 0, 0)
        self.diag_layout.setSpacing(5)
        content_layout.addLayout(self.diag_layout)

        content_layout.addWidget(make_divider())
        content_layout.addWidget(make_label("История устройства", "cardTitle"))
        self.history_layout = QVBoxLayout()
        self.history_layout.setContentsMargins(0, 2, 0, 0)
        self.history_layout.setSpacing(9)
        content_layout.addLayout(self.history_layout)
        content_layout.addStretch(1)

        context.diagnostics.device_finished.connect(self._on_diag_finished)
        context.diagnostics.device_failed.connect(self._on_diag_failed)
        context.diagnostics.busy_changed.connect(self._on_diag_busy)
        context.theme.theme_changed.connect(self._apply_theme)
        self._apply_icons()

    @staticmethod
    def _field_label(text: str) -> QLabel:
        return make_label(text, "fieldLabel")

    # ------------------------------------------------------------------ theme
    def _apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._apply_icons()
        self.status_pill.set_tokens(tokens)
        if self._device is not None:
            self._populate(preserve_edit=True)
        self._render_diag()
        self._render_history()

    def _apply_icons(self) -> None:
        tokens = self._tokens
        self.close_button.setIcon(icons.icon("x", tokens.text_secondary, 16))
        self.edit_button.setIcon(icons.icon("edit", tokens.text, 15))
        self.diag_button.setIcon(icons.icon("diagnostics", "#FFFFFF", 15))

    # ------------------------------------------------------------------ device
    @property
    def device_id(self) -> int | None:
        return self._device.id if self._device is not None else None

    def set_device(self, device: Device) -> None:
        different = self._device is None or self._device.id != device.id
        if different:
            self._set_edit_mode(False)
        self._device = device
        self._populate(preserve_edit=not different and self._editing)

    def clear(self) -> None:
        self._device = None
        self._set_edit_mode(False)

    def reset_edit_mode(self) -> None:
        self._set_edit_mode(False)

    def _populate(self, *, preserve_edit: bool = False) -> None:
        device = self._device
        if device is None:
            return
        tokens = self._tokens
        type_label = TYPE_LABELS.get(device.device_type, device.device_type)
        self.name_label.setText(device.custom_name or device.hostname or device.vendor or device.ip_address)
        self.subtitle_label.setText(f"{device.ip_address}  ·  {type_label}")
        self.icon_tile.set_icon(icon_for_type(device.device_type), tokens.accent, tokens.accent_soft)
        self.status_pill.set_status(device.status)
        self._render_chips(device)

        self.rows["ip"].set_value(device.ip_address)
        self.rows["mac"].set_value(device.mac_address or "Не определён")
        self.rows["vendor"].set_value(device.vendor or "Не определён")
        self.rows["hostname"].set_value(device.hostname or "Не определён")
        if device.type_source == "user":
            category_text = f"{type_label} · указано пользователем"
        elif device.device_type == DeviceType.UNKNOWN.value:
            category_text = f"{type_label} · недостаточно данных"
        else:
            category_text = f"{type_label} · предположительно"
        self.rows["category"].set_value(category_text)
        self.rows["first_seen"].set_value(format_datetime(device.first_seen))
        self.rows["last_seen"].set_value(
            f"{format_datetime(device.last_seen)} ({format_relative(device.last_seen)})"
        )
        self.rows["detections"].set_value(str(device.detections))
        self.rows["response"].set_value(format_ms(device.response_time_ms))
        self.rows["method"].set_value((device.check_method or "—").upper())
        self.rows["tags"].set_value(", ".join(device.tags) if device.tags else "—")
        self.rows["notes"].set_value(device.notes or "—")
        if device.type_source != "user":
            self.category_hint.setText(
                "Категория определена автоматически по доступным признакам (производитель, имя, "
                "порты, роль в сети) и может быть неточной. Её можно изменить вручную."
            )
        else:
            self.category_hint.setText("Категория указана пользователем и сохраняется при сканированиях.")
        if not preserve_edit and not self._editing:
            self._fill_edit_fields(device)
        self._render_diag()
        self._render_history()
        self._update_diag_button()

    def _render_chips(self, device: Device) -> None:
        _clear_layout(self.role_chips_layout)
        _clear_layout(self.flags_layout)
        tokens = self._tokens
        if device.is_gateway:
            self.role_chips_layout.addWidget(self._chip("Шлюз", tokens.accent, tokens.accent_soft))
        if device.is_local:
            self.role_chips_layout.addWidget(
                self._chip("Это устройство", tokens.neutral, tokens.neutral_soft)
            )
        self.role_chips_layout.addStretch(1)
        if device.is_favorite:
            self.flags_layout.addWidget(self._chip("Избранное", tokens.warning, tokens.warning_soft))
        if device.is_trusted:
            self.flags_layout.addWidget(self._chip("Доверенное", tokens.success, tokens.success_soft))
        self.flags_layout.addStretch(1)
        self.flags_container.setVisible(bool(device.is_favorite or device.is_trusted))

    @staticmethod
    def _chip(text: str, color: str, background: str) -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setStyleSheet(
            f"color: {color}; background: {background}; border-radius: 9px; padding: 3px 8px; "
            "font-size: 11px; font-weight: 600;"
        )
        return label

    def _fill_edit_fields(self, device: Device) -> None:
        self.name_edit.setText(device.custom_name or "")
        index = self.category_combo.findData(device.device_type)
        self.category_combo.setCurrentIndex(index if index >= 0 else 0)
        self.tags_edit.setText(", ".join(device.tags))
        self.notes_edit.setPlainText(device.notes or "")
        self.favorite_check.setChecked(bool(device.is_favorite))
        self.trusted_check.setChecked(bool(device.is_trusted))

    def _set_edit_mode(self, editing: bool) -> None:
        self._editing = editing
        self.action_row.setVisible(not editing)
        self.view_box.setVisible(not editing)
        self.edit_box.setVisible(editing)
        if editing and self._device is not None:
            self._fill_edit_fields(self._device)
            self.name_edit.setFocus()

    def _save(self) -> None:
        device = self._device
        if device is None:
            return
        device_type = self.category_combo.currentData() or DeviceType.UNKNOWN.value
        try:
            with self._context.db.session() as session:
                _, event = DeviceRepository(session).update_user_fields(
                    device.id,
                    custom_name=self.name_edit.text(),
                    device_type=str(device_type),
                    notes=self.notes_edit.toPlainText(),
                    tags=normalize_tags(self.tags_edit.text()),
                    is_favorite=self.favorite_check.isChecked(),
                    is_trusted=self.trusted_check.isChecked(),
                )
        except ValueError as exc:
            self.notify.emit("warning", str(exc))
            return
        except Exception:
            logger.exception("Не удалось сохранить пользовательские данные устройства")
            self.notify.emit(
                "danger",
                "Не удалось сохранить изменения. Технические подробности сохранены в журнале.",
            )
            return
        self._set_edit_mode(False)
        self._context.events.publish_device_events([event])
        self.notify.emit("success", "Изменения сохранены")

    # ------------------------------------------------------------- diagnostics
    def _update_diag_button(self) -> None:
        busy = self._context.diagnostics.is_busy
        has_device = self._device is not None
        self.diag_button.setEnabled(has_device and not busy)
        self.diag_button.setText(
            "Проверка…"
            if self._diag_pending_id is not None and self._diag_pending_id == self.device_id
            else "Проверить"
        )

    def _on_diag_clicked(self) -> None:
        device = self._device
        if device is None:
            return
        try:
            self._context.diagnostics.diagnose_device(device.id, device.ip_address)
        except DiagnosticsBusyError as exc:
            self.notify.emit("warning", str(exc))
            return
        except ValueError:
            self.notify.emit("warning", "Некорректный IP-адрес устройства")
            return
        self._diag_pending_id = device.id
        self._diag_errors.pop(device.id, None)
        self._render_diag()
        self._update_diag_button()

    def _on_diag_finished(self, outcome: DeviceDiagnosticsOutcome) -> None:
        self._diag_results[outcome.device_id] = outcome
        self._diag_errors.pop(outcome.device_id, None)
        if self._diag_pending_id == outcome.device_id:
            self._diag_pending_id = None
        if self._device is not None and self._device.id == outcome.device_id:
            self._render_diag()
        self._update_diag_button()

    def _on_diag_failed(self, device_id: int, message: str) -> None:
        self._diag_errors[device_id] = message
        if self._diag_pending_id == device_id:
            self._diag_pending_id = None
        if self._device is not None and self._device.id == device_id:
            self._render_diag()
        self._update_diag_button()

    def _on_diag_busy(self, _busy: bool) -> None:
        self._update_diag_button()

    def _render_diag(self) -> None:
        _clear_layout(self.diag_layout)
        device = self._device
        if device is None:
            return
        tokens = self._tokens
        if self._diag_pending_id == device.id:
            # Спиннер создаётся внутри очищаемой области: переиспользуемый виджет здесь
            # удалялся бы вместе с layout и при следующей отрисовке был бы уже недействителен.
            pending_row = QWidget()
            row = QHBoxLayout(pending_row)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            spinner = Spinner(18, pending_row)
            spinner.set_tokens(tokens)
            spinner.start()
            row.addWidget(spinner)
            row.addWidget(make_label("Выполняется проверка устройства…", "secondary"), 1)
            self.diag_layout.addWidget(pending_row)
            return
        error = self._diag_errors.get(device.id)
        if error:
            label = WrappingLabel(error, "secondary")
            label.setStyleSheet(f"color: {tokens.danger}; font-size: 12px;")
            self.diag_layout.addWidget(label)
            return
        outcome = self._diag_results.get(device.id)
        if outcome is None:
            hint = WrappingLabel(
                "Нажмите «Проверить», чтобы выполнить проверку доступности, определить "
                "открытые сервисы из ограниченного списка портов и обратное имя.",
                "caption",
            )
            self.diag_layout.addWidget(hint)
            return
        ping_text = (
            f"ICMP: узел доступен · {format_ms(outcome.ping.response_time_ms)}"
            if outcome.ping.reachable
            else "ICMP: узел не ответил на запрос"
        )
        ping_label = WrappingLabel(ping_text)
        ping_color = tokens.success if outcome.ping.reachable else tokens.warning
        ping_label.setStyleSheet(f"color: {ping_color}; font-size: 12px; font-weight: 600;")
        self.diag_layout.addWidget(ping_label)
        if outcome.tcp_intercepted:
            proxy_label = WrappingLabel(
                "TCP-проверки недоступны: трафик перехватывается прокси/VPN", "caption"
            )
            proxy_label.setStyleSheet(f"color: {tokens.warning}; font-size: 12px; font-weight: 600;")
            self.diag_layout.addWidget(proxy_label)
        else:
            if outcome.tcp_reachable:
                tcp_text = "TCP: узел отвечает на подключения"
            else:
                tcp_text = "TCP: узел не ответил ни на один из проверенных портов"
            tcp_label = WrappingLabel(tcp_text)
            tcp_color = tokens.success if outcome.tcp_reachable else tokens.warning
            tcp_label.setStyleSheet(f"color: {tcp_color}; font-size: 12px; font-weight: 600;")
            self.diag_layout.addWidget(tcp_label)
        if outcome.reverse_hostname:
            self.diag_layout.addWidget(WrappingLabel(f"Обратное имя: {outcome.reverse_hostname}", "caption"))
        if not outcome.tcp_intercepted:
            if outcome.open_services:
                self.diag_layout.addWidget(make_label("Открытые сервисы", "fieldLabel"))
                for service in outcome.open_services:
                    self.diag_layout.addWidget(
                        WrappingLabel(f"TCP/{service.port}  ·  {service.name}", "secondary")
                    )
            else:
                no_services = WrappingLabel(
                    "Открытых сервисов из ограниченного списка не найдено.", "caption"
                )
                self.diag_layout.addWidget(no_services)
        self.diag_layout.addWidget(make_label(f"Проверено {format_relative(outcome.checked_at)}", "tertiary"))

    # ------------------------------------------------------------------ history
    def _render_history(self) -> None:
        _clear_layout(self.history_layout)
        device = self._device
        if device is None:
            return
        entries: list[DeviceHistoryEntry]
        try:
            with self._context.db.session() as session:
                entries = DeviceRepository(session).history_entries(device.id, limit=7)
        except Exception:
            logger.exception("Не удалось загрузить историю устройства")
            self.history_layout.addWidget(make_label("История временно недоступна", "caption"))
            return
        if not entries:
            self.history_layout.addWidget(make_label("Событий и проверок пока нет", "caption"))
            return
        for entry in entries:
            block = QVBoxLayout()
            block.setSpacing(1)
            title = WrappingLabel(entry.title, "value")
            title.setStyleSheet("font-size: 12px; font-weight: 600;")
            desc = WrappingLabel(entry.description, "caption")
            time_label = make_label(
                f"{format_relative(entry.timestamp)} · {format_short_datetime(entry.timestamp)}",
                "tertiary",
            )
            time_label.setToolTip(format_datetime(entry.timestamp, seconds=True))
            block.addWidget(title)
            if entry.description:
                block.addWidget(desc)
            block.addWidget(time_label)
            self.history_layout.addLayout(block)
