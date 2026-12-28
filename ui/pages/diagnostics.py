"""Страница диагностики сети: проверки подключения, параметры и результаты."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.constants import (
    DEFAULT_DNS_CHECK_DOMAIN,
    DIAGNOSTIC_CHECK_LABELS,
    DIAGNOSTIC_STATUS_LABELS,
)
from core.network_diagnostics import DiagnosticResult
from database.models import DiagnosticRun
from database.repositories import DiagnosticRepository
from models.device import DiagnosticStatus
from models.network import NetworkInterfaceInfo
from services.diagnostics_service import DiagnosticBatchOutcome, DiagnosticsBusyError
from ui.components.banner import Banner
from ui.components.common import (
    IconTile,
    InfoRow,
    PageHeader,
    WrappingLabel,
    make_card,
    make_divider,
    make_label,
    set_property,
)
from ui.components.state_view import StateView
from ui.formatting import format_duration_ms
from ui.styles import icons
from ui.styles.tokens import ThemeTokens

if TYPE_CHECKING:
    from app.application import AppContext

logger = logging.getLogger(__name__)

_STACK_BREAKPOINT = 980


class _ResultItem(QWidget):
    def __init__(
        self,
        result: DiagnosticResult | DiagnosticRun,
        tokens: ThemeTokens,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        status = result.status
        if status == DiagnosticStatus.SUCCESS.value:
            color, soft, icon_name = tokens.success, tokens.success_soft, "check"
        elif status == DiagnosticStatus.WARNING.value:
            color, soft, icon_name = tokens.warning, tokens.warning_soft, "alert"
        else:
            color, soft, icon_name = tokens.danger, tokens.danger_soft, "alert"
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(11)
        tile = IconTile(icon_name, color=color, background=soft, icon_size=15, tile_size=28)
        layout.addWidget(tile, 0, Qt.AlignmentFlag.AlignTop)
        body = QVBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(8)
        check_label = make_label(
            DIAGNOSTIC_CHECK_LABELS.get(result.check_type, result.check_type),
            "value",
        )
        check_label.setStyleSheet("font-size: 13px; font-weight: 600;")
        top.addWidget(check_label)
        top.addStretch(1)
        status_label = QLabel(DIAGNOSTIC_STATUS_LABELS.get(status, status))
        status_label.setStyleSheet(f"color: {color}; font-size: 12px; font-weight: 600;")
        top.addWidget(status_label)
        duration = make_label(format_duration_ms(result.duration_ms), "tertiary")
        duration.setMinimumWidth(52)
        duration.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(duration)
        body.addLayout(top)
        target_text = result.target
        if target_text and target_text != "—":
            target = WrappingLabel(target_text, "caption")
            target.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            body.addWidget(target)
        summary = WrappingLabel(result.summary, "value")
        summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.addWidget(summary)
        explanation = WrappingLabel(result.explanation, "caption")
        body.addWidget(explanation)
        cause_text = result.possible_cause
        if cause_text:
            cause = WrappingLabel(f"Возможная причина: {cause_text}", "caption")
            cause.setStyleSheet(f"color: {tokens.text_secondary}; font-size: 12px;")
            body.addWidget(cause)
        layout.addLayout(body, 1)


class DiagnosticsPage(QWidget):
    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._context = context
        self._tokens = context.theme.tokens
        self._loaded = False
        self._busy = False
        self._awaiting_batch = False
        self._primary: NetworkInterfaceInfo | None = None
        self._action_buttons: list[QPushButton] = []
        self._results: list[DiagnosticResult | DiagnosticRun] = []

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
            "Диагностика сети",
            "Проверка доступности шлюза и узлов, DNS, разрешения доменных имён и TCP-подключений. "
            "Результаты сохраняются в истории.",
        )
        self.refresh_button = QPushButton()
        self.refresh_button.setProperty("variant", "secondary")
        self.refresh_button.setToolTip("Обновить параметры сети")
        self.refresh_button.setFixedSize(34, 34)
        self.refresh_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_button.clicked.connect(self._on_refresh_parameters)
        self.run_all_button = QPushButton("Проверить всё")
        self.run_all_button.setProperty("variant", "primary")
        self.run_all_button.setIconSize(QSize(15, 15))
        self.run_all_button.setMinimumHeight(36)
        self.run_all_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.run_all_button.clicked.connect(self._on_run_all)
        self.header.add_action(self.refresh_button)
        self.header.add_action(self.run_all_button)
        body.addWidget(self.header)

        self.page_banner = Banner("info", "", tokens=self._tokens)
        body.addWidget(self.page_banner)

        # ------------------------------------------------------------ left column
        self.columns_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.columns_layout.setSpacing(14)
        self._left_column = QWidget()
        left = QVBoxLayout(self._left_column)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(14)

        checks_card = make_card()
        checks_layout = QVBoxLayout(checks_card)
        checks_layout.setContentsMargins(18, 16, 18, 16)
        checks_layout.setSpacing(10)
        checks_layout.addWidget(make_label("Проверки подключения", "cardTitle"))

        # Шлюз
        self.gateway_caption = WrappingLabel("Шлюз не определён", "caption")
        self.gateway_button = self._make_check_button("Проверить")
        self.gateway_button.clicked.connect(self._on_check_gateway)
        self._add_simple_block(checks_layout, "Шлюз по умолчанию", self.gateway_caption, self.gateway_button)

        # Узел
        self.host_edit = QLineEdit()
        self.host_edit.setMinimumHeight(36)
        self.host_edit.setPlaceholderText("Например, 192.168.1.10")
        self.host_edit.setMaxLength(15)
        self.host_edit.returnPressed.connect(self._on_check_host)
        self.host_edit.textChanged.connect(lambda _text: set_property(self.host_edit, "error", False))
        self.host_button = self._make_check_button("Проверить")
        self.host_button.clicked.connect(self._on_check_host)
        self._add_input_block(
            checks_layout,
            "Доступность узла",
            "ICMP-проверка указанного IPv4-адреса.",
            [self.host_edit],
            self.host_button,
        )

        # DNS-серверы
        self.dns_caption = WrappingLabel("DNS-серверы не определены", "caption")
        self.dns_button = self._make_check_button("Проверить")
        self.dns_button.clicked.connect(self._on_check_dns)
        self._add_simple_block(checks_layout, "DNS-серверы", self.dns_caption, self.dns_button, divider=True)

        # Доменное имя
        self.domain_edit = QLineEdit(DEFAULT_DNS_CHECK_DOMAIN)
        self.domain_edit.setMinimumHeight(36)
        self.domain_edit.setPlaceholderText("Например, example.com")
        self.domain_edit.setMaxLength(253)
        self.domain_edit.returnPressed.connect(self._on_resolve_domain)
        self.domain_edit.textChanged.connect(lambda _text: set_property(self.domain_edit, "error", False))
        self.domain_button = self._make_check_button("Проверить")
        self.domain_button.clicked.connect(self._on_resolve_domain)
        self._add_input_block(
            checks_layout,
            "Разрешение доменного имени",
            "Запрос через системный DNS-резолвер.",
            [self.domain_edit],
            self.domain_button,
        )

        # TCP
        self.tcp_host_edit = QLineEdit()
        self.tcp_host_edit.setMinimumHeight(36)
        self.tcp_host_edit.setPlaceholderText("IP-адрес или домен")
        self.tcp_host_edit.setMaxLength(253)
        self.tcp_host_edit.returnPressed.connect(self._on_check_tcp)
        self.tcp_host_edit.textChanged.connect(lambda _text: set_property(self.tcp_host_edit, "error", False))
        self.tcp_port_edit = QLineEdit("443")
        self.tcp_port_edit.setMinimumHeight(36)
        self.tcp_port_edit.setPlaceholderText("Порт")
        self.tcp_port_edit.setFixedWidth(78)
        self.tcp_port_edit.setMaxLength(5)
        self.tcp_port_edit.returnPressed.connect(self._on_check_tcp)
        self.tcp_port_edit.textChanged.connect(lambda _text: set_property(self.tcp_port_edit, "error", False))
        self.tcp_button = self._make_check_button("Проверить")
        self.tcp_button.clicked.connect(self._on_check_tcp)
        self._add_input_block(
            checks_layout,
            "TCP-подключение",
            "Установка TCP-соединения с указанным узлом и портом без передачи данных.",
            [self.tcp_host_edit, self.tcp_port_edit],
            self.tcp_button,
        )
        left.addWidget(checks_card)

        results_card = make_card()
        results_layout = QVBoxLayout(results_card)
        results_layout.setContentsMargins(0, 0, 0, 0)
        results_layout.setSpacing(0)
        results_header = QWidget()
        results_header_layout = QHBoxLayout(results_header)
        results_header_layout.setContentsMargins(16, 11, 16, 11)
        results_header_layout.addWidget(make_label("Результаты проверок", "cardTitle"), 1)
        self.results_caption = make_label("", "caption")
        results_header_layout.addWidget(self.results_caption)
        results_layout.addWidget(results_header)
        results_layout.addWidget(make_divider())
        self.results_stack = QStackedWidget()
        self.results_scroll = QScrollArea()
        self.results_scroll.setWidgetResizable(True)
        self.results_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.results_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results_content = QWidget()
        self.results_content_layout = QVBoxLayout(self.results_content)
        self.results_content_layout.setContentsMargins(16, 8, 16, 12)
        self.results_content_layout.setSpacing(6)
        self.results_scroll.setWidget(self.results_content)
        self.results_state = StateView()
        self.results_stack.addWidget(self.results_scroll)
        self.results_stack.addWidget(self.results_state)
        results_layout.addWidget(self.results_stack, 1)
        self.results_stack.setMinimumHeight(180)
        results_card.setMinimumHeight(240)
        left.addWidget(results_card, 1)

        # ----------------------------------------------------------- right column
        self._right_column = QWidget()
        right = QVBoxLayout(self._right_column)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(14)
        params_card = make_card()
        params_layout = QVBoxLayout(params_card)
        params_layout.setContentsMargins(18, 16, 18, 16)
        params_layout.setSpacing(4)
        params_layout.addWidget(make_label("Параметры сети", "cardTitle"))
        params_layout.addSpacing(6)
        self.param_rows: dict[str, InfoRow] = {
            "ip": InfoRow("Локальный IP"),
            "mask": InfoRow("Маска"),
            "gateway": InfoRow("Шлюз"),
            "dns": InfoRow("DNS-серверы"),
            "interface": InfoRow("Интерфейс"),
            "state": InfoRow("Состояние"),
            "speed": InfoRow("Скорость"),
            "mac": InfoRow("MAC-адрес"),
        }
        for row in self.param_rows.values():
            row.name_label.setFixedWidth(108)
            params_layout.addWidget(row)
        params_layout.addSpacing(6)
        self.params_note = WrappingLabel("Данные активного сетевого интерфейса IPv4.", "caption")
        params_layout.addWidget(self.params_note)
        right.addWidget(params_card)
        right.addStretch(1)
        self.columns_layout.addWidget(self._left_column, 5)
        self.columns_layout.addWidget(self._right_column, 4)
        body.addLayout(self.columns_layout, 1)

        self._banner_timer = QTimer(self)
        self._banner_timer.setSingleShot(True)
        self._banner_timer.timeout.connect(self.page_banner.hide)

        context.diagnostics.busy_changed.connect(self._on_busy_changed)
        context.diagnostics.checks_finished.connect(self._on_checks_finished)
        context.diagnostics.checks_failed.connect(self._on_checks_failed)
        context.theme.theme_changed.connect(self._apply_theme)
        self._apply_theme(self._tokens)

    # ------------------------------------------------------------------ build
    def _make_check_button(self, text: str) -> QPushButton:
        button = QPushButton(text)
        button.setProperty("variant", "secondary")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setMinimumWidth(104)
        button.setMinimumHeight(36)
        button.setAutoDefault(False)
        self._action_buttons.append(button)
        return button

    def _add_simple_block(
        self,
        layout: QVBoxLayout,
        title: str,
        caption: QLabel,
        button: QPushButton,
        *,
        divider: bool = False,
    ) -> None:
        if divider:
            layout.addWidget(make_divider())
        block = QWidget()
        row = QHBoxLayout(block)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(1)
        title_label = make_label(title, "value")
        title_label.setStyleSheet("font-size: 13px; font-weight: 600;")
        text.addWidget(title_label)
        text.addWidget(caption)
        row.addLayout(text, 1)
        row.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(block)

    def _add_input_block(
        self,
        layout: QVBoxLayout,
        title: str,
        description: str,
        inputs: list[QLineEdit],
        button: QPushButton,
    ) -> None:
        layout.addWidget(make_divider())
        block = QWidget()
        block_layout = QVBoxLayout(block)
        block_layout.setContentsMargins(0, 0, 0, 0)
        block_layout.setSpacing(5)
        title_label = make_label(title, "value")
        title_label.setStyleSheet("font-size: 13px; font-weight: 600;")
        desc_label = WrappingLabel(description, "caption")
        block_layout.addWidget(title_label)
        block_layout.addWidget(desc_label)
        row = QHBoxLayout()
        row.setSpacing(8)
        for index, edit in enumerate(inputs):
            row.addWidget(edit, 1 if index == 0 else 0)
        row.addStretch(0)
        row.addWidget(button)
        block_layout.addLayout(row)
        layout.addWidget(block)

    # ------------------------------------------------------------------ theme
    def _apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.refresh_button.setIcon(icons.icon("refresh", tokens.text, 15))
        self.refresh_button.setIconSize(QSize(15, 15))
        self.run_all_button.setIcon(icons.icon("diagnostics", "#FFFFFF", 15))
        self.page_banner.set_tokens(tokens)
        self.results_state.set_tokens(tokens)
        self.gateway_caption.setStyleSheet(f"color: {tokens.text_secondary}; font-size: 12px;")
        self.dns_caption.setStyleSheet(f"color: {tokens.text_secondary}; font-size: 12px;")
        self.params_note.setStyleSheet(f"color: {tokens.text_secondary}; font-size: 12px;")
        self._render_results()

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
            self.columns_layout.setDirection(QBoxLayout.Direction.TopToBottom)
            self.columns_layout.setStretch(0, 0)
            self.columns_layout.setStretch(1, 0)
        else:
            self.columns_layout.setDirection(QBoxLayout.Direction.LeftToRight)
            self.columns_layout.setStretch(0, 5)
            self.columns_layout.setStretch(1, 4)

    def on_show(self) -> None:
        if not self._loaded:
            self._loaded = True
            self._refresh_parameters(force=False)
            if not self._busy:
                self._load_latest_results()
        elif not self._busy:
            self._refresh_parameters(force=False)
            self._load_latest_results()

    def _show_loading(self, title: str = "Выполняется проверка…", description: str = "") -> None:
        self.results_state.set_state("loading", title, description)
        self.results_stack.setCurrentWidget(self.results_state)

    # -------------------------------------------------------------- parameters
    def _on_refresh_parameters(self) -> None:
        self._refresh_parameters(force=True)
        self._show_banner("success", "Параметры сети обновлены")

    def _refresh_parameters(self, *, force: bool) -> None:
        try:
            primary = self._context.network_manager.primary_interface(force=force)
        except Exception:
            logger.exception("Не удалось получить параметры сети")
            primary = None
        self._primary = primary
        if primary is None:
            for row in self.param_rows.values():
                row.set_value("—")
            self.param_rows["state"].set_value("Нет подключения")
            self.gateway_caption.setText("Активный интерфейс не найден")
            self.dns_caption.setText("Активный интерфейс не найден")
            self.params_note.setText(
                "Активный сетевой интерфейс IPv4 не найден. Подключитесь к сети и обновите параметры."
            )
        else:
            self.param_rows["ip"].set_value(primary.ipv4)
            self.param_rows["mask"].set_value(f"{primary.netmask}  (/{primary.prefix_length})")
            self.param_rows["gateway"].set_value(primary.gateway or "Не определён")
            self.param_rows["dns"].set_value(", ".join(primary.dns_servers) or "Не определены")
            self.param_rows["interface"].set_value(primary.name)
            self.param_rows["state"].set_value("Активен" if primary.is_up else "Не активен")
            self.param_rows["speed"].set_value(f"{primary.speed_mbps} Мбит/с" if primary.speed_mbps else "—")
            self.param_rows["mac"].set_value(primary.mac_address or "—")
            self.gateway_caption.setText(
                f"Шлюз: {primary.gateway}" if primary.gateway else "Шлюз не определён в параметрах интерфейса"
            )
            self.dns_caption.setText(
                f"Серверы: {', '.join(primary.dns_servers)}"
                if primary.dns_servers
                else "DNS-серверы не указаны в параметрах интерфейса"
            )
            self.params_note.setText("Данные активного сетевого интерфейса IPv4.")
        self._update_action_buttons()

    def _update_action_buttons(self) -> None:
        enabled = not self._busy
        for button in self._action_buttons:
            button.setEnabled(enabled)
        self.run_all_button.setEnabled(enabled)
        has_primary = self._primary is not None
        self.gateway_button.setEnabled(enabled and has_primary)
        self.dns_button.setEnabled(enabled and has_primary)

    # ------------------------------------------------------------------ banners
    def _show_banner(self, kind: str, text: str) -> None:
        self._banner_timer.stop()
        self.page_banner.set_message(kind, text, visible=True)
        if kind in ("success", "info"):
            self._banner_timer.start(6000)

    # ------------------------------------------------------------------ checks
    def _launch(self, starter: Callable[[], None]) -> str | None:
        """Запускает проверку. Возвращает текст ошибки валидации или None при успехе."""
        self._awaiting_batch = True
        try:
            starter()
        except ValueError as exc:
            self._awaiting_batch = False
            return str(exc)
        except DiagnosticsBusyError as exc:
            self._awaiting_batch = False
            self._show_banner("warning", str(exc))
            return None
        except Exception:
            self._awaiting_batch = False
            logger.exception("Не удалось запустить диагностическую проверку")
            self._show_banner(
                "danger",
                "Не удалось запустить проверку. Технические подробности сохранены в журнале.",
            )
            return None
        return None

    def _on_check_gateway(self) -> None:
        gateway = self._primary.gateway if self._primary is not None else None
        self._launch(lambda: self._context.diagnostics.check_gateway(gateway))

    def _on_check_dns(self) -> None:
        servers = self._primary.dns_servers if self._primary is not None else ()
        self._launch(lambda: self._context.diagnostics.check_dns_servers(servers))

    def _on_check_host(self) -> None:
        text = self.host_edit.text().strip()
        if not text:
            set_property(self.host_edit, "error", True)
            self._show_banner("warning", "Введите IPv4-адрес узла, например 192.168.1.10")
            self.host_edit.setFocus()
            return
        set_property(self.host_edit, "error", False)
        validation_error = self._launch(lambda: self._context.diagnostics.check_host(text))
        if validation_error:
            set_property(self.host_edit, "error", True)
            self._show_banner("warning", validation_error)
            self.host_edit.setFocus()

    def _on_resolve_domain(self) -> None:
        text = self.domain_edit.text().strip()
        if not text:
            set_property(self.domain_edit, "error", True)
            self._show_banner("warning", "Введите доменное имя, например example.com")
            self.domain_edit.setFocus()
            return
        set_property(self.domain_edit, "error", False)
        validation_error = self._launch(lambda: self._context.diagnostics.resolve_domain(text))
        if validation_error:
            set_property(self.domain_edit, "error", True)
            self._show_banner("warning", validation_error)
            self.domain_edit.setFocus()

    def _on_check_tcp(self) -> None:
        host = self.tcp_host_edit.text().strip()
        port = self.tcp_port_edit.text().strip()
        if not host:
            set_property(self.tcp_host_edit, "error", True)
            self._show_banner("warning", "Введите IP-адрес или доменное имя для TCP-проверки")
            self.tcp_host_edit.setFocus()
            return
        set_property(self.tcp_host_edit, "error", False)
        validation_error = self._launch(lambda: self._context.diagnostics.check_tcp(host, port))
        if validation_error:
            lowered = validation_error.casefold()
            if "порт" in lowered or "port" in lowered:
                set_property(self.tcp_port_edit, "error", True)
                self.tcp_port_edit.setFocus()
                self.tcp_port_edit.selectAll()
            else:
                set_property(self.tcp_host_edit, "error", True)
                self.tcp_host_edit.setFocus()
            self._show_banner("warning", validation_error)

    def _on_run_all(self) -> None:
        gateway = self._primary.gateway if self._primary is not None else None
        servers = self._primary.dns_servers if self._primary is not None else ()
        validation_error = self._launch(lambda: self._context.diagnostics.run_all(gateway, servers))
        if validation_error:
            self._show_banner("warning", validation_error)

    # ------------------------------------------------------------ service slots
    def _on_busy_changed(self, busy: bool) -> None:
        self._busy = busy
        self._update_action_buttons()
        if busy and self._awaiting_batch:
            self.results_caption.setText("Выполняется…")
            self._show_loading("Выполняется проверка…", "Ожидаем результат проверки подключения.")

    def _on_checks_finished(self, batch: DiagnosticBatchOutcome) -> None:
        self._awaiting_batch = False
        self._busy = self._context.diagnostics.is_busy
        self._update_action_buttons()
        self._results = list(batch.results)
        count = len(self._results)
        self.results_caption.setText(f"Показано проверок: {count}")
        self._render_results()

    def _on_checks_failed(self, message: str) -> None:
        self._awaiting_batch = False
        self._busy = self._context.diagnostics.is_busy
        self._update_action_buttons()
        self._show_banner("danger", message)
        self.results_caption.setText("Ошибка выполнения")
        self.results_state.set_state(
            "error",
            "Не удалось выполнить проверку",
            message,
            icon_name="alert",
        )
        self.results_stack.setCurrentWidget(self.results_state)

    # ------------------------------------------------------------------ results
    def _load_latest_results(self) -> None:
        if self._busy:
            return
        try:
            with self._context.db.session() as session:
                repo = DiagnosticRepository(session)
                latest = repo.list_runs(limit=1)
                self._results = list(repo.list_by_group(latest[0].group_id)) if latest else []
        except Exception:
            logger.exception("Не удалось загрузить результаты диагностики")
            self.results_state.set_state(
                "error",
                "Не удалось загрузить результаты",
                "Проверьте доступ к локальной базе данных. Технические подробности сохранены в журнале.",
                icon_name="alert",
            )
            self.results_stack.setCurrentWidget(self.results_state)
            return
        self.results_caption.setText(f"Показано проверок: {len(self._results)}" if self._results else "")
        self._render_results()

    def _render_results(self) -> None:
        if not self._results:
            self.results_caption.setText("")
            self.results_state.set_state(
                "empty",
                "Проверок пока не было",
                "Запустите отдельную проверку или нажмите «Проверить всё» — результаты с пояснениями "
                "появятся здесь и сохранятся в истории.",
                icon_name="diagnostics",
            )
            self.results_stack.setCurrentWidget(self.results_state)
            return
        while self.results_content_layout.count():
            item = self.results_content_layout.takeAt(0)
            if item is None:
                continue
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        for index, result in enumerate(self._results):
            self.results_content_layout.addWidget(_ResultItem(result, self._tokens))
            if index < len(self._results) - 1:
                self.results_content_layout.addWidget(make_divider())
        self.results_content_layout.addStretch(1)
        self.results_stack.setCurrentWidget(self.results_scroll)
