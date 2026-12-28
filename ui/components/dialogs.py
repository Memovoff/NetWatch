"""Модальные диалоги подтверждения и запуска сканирования."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.constants import SCAN_MODE_LABELS
from models.scan_result import ScanRequest
from ui.components.banner import Banner
from ui.components.common import IconTile, InfoRow, make_label
from ui.formatting import format_host_count
from ui.styles.tokens import LIGHT_TOKENS, ThemeTokens


class ConfirmDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        message: str,
        *,
        confirm_text: str = "Подтвердить",
        cancel_text: str = "Отмена",
        danger: bool = False,
        icon_name: str | None = None,
        tokens: ThemeTokens = LIGHT_TOKENS,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(460)
        self.setMaximumWidth(540)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)

        content = QHBoxLayout()
        content.setSpacing(14)
        color = tokens.danger if danger else tokens.accent
        soft = tokens.danger_soft if danger else tokens.accent_soft
        tile = IconTile(
            icon_name or ("alert" if danger else "info"),
            color=color,
            background=soft,
            icon_size=20,
            tile_size=42,
        )
        tile.setSizePolicy(tile.sizePolicy().horizontalPolicy(), tile.sizePolicy().verticalPolicy())
        content.addWidget(tile, 0, Qt.AlignmentFlag.AlignTop)
        text_layout = QVBoxLayout()
        text_layout.setSpacing(6)
        title_label = make_label(title, "sectionTitle")
        title_label.setWordWrap(True)
        message_label = make_label(message, "secondary")
        message_label.setWordWrap(True)
        text_layout.addWidget(title_label)
        text_layout.addWidget(message_label)
        content.addLayout(text_layout, 1)
        layout.addLayout(content)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        cancel_button = QPushButton(cancel_text)
        cancel_button.setAutoDefault(False)
        cancel_button.clicked.connect(self.reject)
        confirm_button = QPushButton(confirm_text)
        confirm_button.setProperty("variant", "dangerSolid" if danger else "primary")
        confirm_button.setDefault(True)
        confirm_button.clicked.connect(self.accept)
        buttons.addWidget(cancel_button)
        buttons.addWidget(confirm_button)
        layout.addLayout(buttons)


def confirm(
    parent: QWidget | None,
    title: str,
    message: str,
    *,
    confirm_text: str = "Подтвердить",
    cancel_text: str = "Отмена",
    danger: bool = False,
    tokens: ThemeTokens = LIGHT_TOKENS,
) -> bool:
    dialog = ConfirmDialog(
        parent,
        title,
        message,
        confirm_text=confirm_text,
        cancel_text=cancel_text,
        danger=danger,
        tokens=tokens,
    )
    return dialog.exec() == QDialog.DialogCode.Accepted


class ScanConfirmDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        request: ScanRequest,
        warnings: Sequence[str],
        *,
        tokens: ThemeTokens = LIGHT_TOKENS,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Подтверждение сканирования")
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setMaximumWidth(620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)

        header = QHBoxLayout()
        header.setSpacing(14)
        tile = IconTile(
            "scanner", color=tokens.accent, background=tokens.accent_soft, icon_size=21, tile_size=42
        )
        header.addWidget(tile, 0, Qt.AlignmentFlag.AlignTop)
        header_text = QVBoxLayout()
        header_text.setSpacing(4)
        title = make_label("Начать сканирование?", "sectionTitle")
        subtitle = make_label(
            "Проверьте параметры операции. Сканирование выполняется в фоновом режиме.",
            "secondary",
        )
        subtitle.setWordWrap(True)
        header_text.addWidget(title)
        header_text.addWidget(subtitle)
        header.addLayout(header_text, 1)
        layout.addLayout(header)

        card = QWidget()
        card.setObjectName("dialogInfoCard")
        card.setStyleSheet(
            f"QWidget#dialogInfoCard {{ background: {tokens.surface_secondary}; border-radius: 10px; }}"
        )
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 10, 16, 10)
        card_layout.setSpacing(0)
        self.range_row = InfoRow("Диапазон", request.range_text)
        self.interface_row = InfoRow("Интерфейс", request.interface.name)
        self.mode_row = InfoRow("Режим", SCAN_MODE_LABELS.get(request.mode.value, request.mode.value))
        self.count_row = InfoRow("Адресов", format_host_count(request.total))
        for row in (self.range_row, self.interface_row, self.mode_row, self.count_row):
            row.name_label.setStyleSheet(f"color: {tokens.text_secondary}; font-size: 12px;")
            row.value_label.setStyleSheet(f"color: {tokens.text}; font-size: 13px;")
            card_layout.addWidget(row)
        layout.addWidget(card)

        for warning in warnings:
            banner = Banner("warning", warning, tokens=tokens)
            layout.addWidget(banner)

        note = QLabel(
            "NetWatch отправит только ARP- и ICMP-запросы, а также ограниченный набор "
            "TCP-подключений к выбранному диапазону. Приложение не подбирает пароли, "
            "не эксплуатирует уязвимости и не собирает содержимое трафика."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {tokens.text_secondary}; font-size: 12px;")
        layout.addWidget(note)

        self.permission_check = QCheckBox("У меня есть разрешение на сканирование этого диапазона")
        layout.addWidget(self.permission_check)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        cancel_button = QPushButton("Отмена")
        cancel_button.setAutoDefault(False)
        cancel_button.clicked.connect(self.reject)
        self.start_button = QPushButton("Начать сканирование")
        self.start_button.setProperty("variant", "primary")
        self.start_button.setEnabled(False)
        self.start_button.clicked.connect(self.accept)
        self.permission_check.toggled.connect(self.start_button.setEnabled)
        buttons.addWidget(cancel_button)
        buttons.addWidget(self.start_button)
        layout.addLayout(buttons)
