"""Каталог устройств: поиск, фильтры, сортировка, подробная панель и экспорт."""

from __future__ import annotations

import ipaddress
import logging
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QAbstractTableModel,
    QItemSelectionModel,
    QModelIndex,
    QPersistentModelIndex,
    QSize,
    QSortFilterProxyModel,
    QStandardPaths,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from app.constants import STATUS_LABELS, TYPE_LABELS
from database.models import Device
from database.repositories import DeviceRepository
from models.device import DeviceStatus, DeviceType
from services.export_service import ExportSummary, ExportWorker
from ui.components.banner import Banner
from ui.components.common import PageHeader, make_card, make_divider
from ui.components.device_card import icon_for_type
from ui.components.device_detail import DeviceDetailPanel
from ui.components.search_field import SearchField
from ui.components.state_view import StateView
from ui.components.status_indicator import status_color
from ui.formatting import escape_tooltip, format_datetime, format_relative, plural_ru
from ui.styles import icons
from ui.styles.colors import qcolor
from ui.styles.tokens import ThemeTokens

if TYPE_CHECKING:
    from app.application import AppContext

logger = logging.getLogger(__name__)

COL_FAVORITE = 0
COL_NAME = 1
COL_IP = 2
COL_MAC = 3
COL_VENDOR = 4
COL_TYPE = 5
COL_STATUS = 6
COL_LAST_SEEN = 7
COLUMN_COUNT = 8
ModelIndex = QModelIndex | QPersistentModelIndex
_ROOT_INDEX = QModelIndex()
DEVICE_ROLE = int(Qt.ItemDataRole.UserRole) + 1
SORT_ROLE = int(Qt.ItemDataRole.UserRole) + 2

_HEADERS = (
    "",
    "Устройство",
    "IP-адрес",
    "MAC-адрес",
    "Производитель",
    "Категория",
    "Статус",
    "Обнаружено",
)
_STATUS_ORDER = {"online": 0, "unreachable": 1, "offline": 2, "unknown": 3}
_DETAIL_NARROW_BREAKPOINT = 900


class DeviceTableModel(QAbstractTableModel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._devices: list[Device] = []

    def set_devices(self, devices: list[Device]) -> None:
        self.beginResetModel()
        self._devices = list(devices)
        self.endResetModel()

    def device_at(self, row: int) -> Device | None:
        if 0 <= row < len(self._devices):
            return self._devices[row]
        return None

    def rowCount(self, parent: ModelIndex = _ROOT_INDEX) -> int:
        return 0 if parent.isValid() else len(self._devices)

    def columnCount(self, parent: ModelIndex = _ROOT_INDEX) -> int:
        return 0 if parent.isValid() else COLUMN_COUNT

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> object:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return _HEADERS[section] if 0 <= section < COLUMN_COUNT else ""
        return None

    def _sort_value(self, device: Device, column: int) -> object:
        if column == COL_FAVORITE:
            return 1 if device.is_favorite else 0
        if column == COL_NAME:
            return (device.custom_name or device.hostname or device.vendor or device.ip_address).casefold()
        if column == COL_IP:
            try:
                return int(ipaddress.IPv4Address(device.ip_address))
            except ValueError:
                return 0
        if column == COL_MAC:
            return (device.mac_address or "").casefold()
        if column == COL_VENDOR:
            return (device.vendor or "").casefold()
        if column == COL_TYPE:
            return TYPE_LABELS.get(device.device_type, device.device_type).casefold()
        if column == COL_STATUS:
            return _STATUS_ORDER.get(device.status, 9)
        if column == COL_LAST_SEEN:
            return device.last_seen.timestamp() if device.last_seen else 0.0
        return ""

    def data(self, index: ModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid():
            return None
        device = self._devices[index.row()]
        column = index.column()
        if role == DEVICE_ROLE:
            return device
        if role == SORT_ROLE:
            return self._sort_value(device, column)
        if role == Qt.ItemDataRole.DisplayRole:
            if column == COL_FAVORITE:
                return ""
            if column == COL_NAME:
                return device.custom_name or device.hostname or device.vendor or device.ip_address
            if column == COL_IP:
                return device.ip_address
            if column == COL_MAC:
                return device.mac_address or "—"
            if column == COL_VENDOR:
                return device.vendor or "—"
            if column == COL_TYPE:
                return TYPE_LABELS.get(device.device_type, device.device_type)
            if column == COL_STATUS:
                return STATUS_LABELS.get(device.status, device.status)
            if column == COL_LAST_SEEN:
                return format_relative(device.last_seen)
        if role == Qt.ItemDataRole.ToolTipRole:
            tooltip: str | None = None
            if column == COL_NAME:
                tooltip = device.custom_name or device.hostname or device.vendor or device.ip_address
            elif column == COL_TYPE:
                if device.type_source == "user":
                    tooltip = "Категория указана пользователем"
                else:
                    tooltip = (
                        "Категория определена автоматически по доступным признакам и может быть неточной"
                    )
            elif column == COL_STATUS:
                tooltip = {
                    "unreachable": "Устройство не ответило на очередную проверку",
                    "offline": "Устройство не отвечает на проверки доступности",
                    "online": "Устройство отвечает на проверки",
                }.get(device.status, "Статус ещё не определён")
            elif column == COL_LAST_SEEN:
                tooltip = format_datetime(device.last_seen, seconds=True)
            elif column == COL_VENDOR and not device.vendor:
                tooltip = "Производитель не определён"
            if tooltip is not None:
                return escape_tooltip(tooltip)
        if role == Qt.ItemDataRole.FontRole and column in (COL_IP, COL_MAC):
            font = QFont("Cascadia Mono")
            font.setStyleHint(QFont.StyleHint.Monospace)
            font.setPixelSize(12)
            return font
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if column == COL_FAVORITE:
                return int(Qt.AlignmentFlag.AlignCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return None


class DeviceFilterProxyModel(QSortFilterProxyModel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._search = ""
        self._filter_key = "all"
        self._category = "all"
        self._vendor = "all"
        self.setDynamicSortFilter(True)
        self.setSortRole(SORT_ROLE)

    def invalidate_rows(self) -> None:
        self.beginFilterChange()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_search(self, text: str) -> None:
        normalized = " ".join(text.casefold().split())
        if normalized != self._search:
            self._search = normalized
            self.invalidate_rows()

    def set_filter_key(self, key: str) -> None:
        if key != self._filter_key:
            self._filter_key = key
            self.invalidate_rows()

    def set_category(self, category: str) -> None:
        if category != self._category:
            self._category = category
            self.invalidate_rows()

    def set_vendor(self, vendor: str) -> None:
        if vendor != self._vendor:
            self._vendor = vendor
            self.invalidate_rows()

    def filterAcceptsRow(self, source_row: int, source_parent: ModelIndex) -> bool:
        source = self.sourceModel()
        if not isinstance(source, DeviceTableModel):
            return True
        device = source.device_at(source_row)
        if device is None:
            return False
        if self._filter_key == "online" and device.status != DeviceStatus.ONLINE.value:
            return False
        if self._filter_key == "unavailable" and device.status not in (
            DeviceStatus.UNREACHABLE.value,
            DeviceStatus.OFFLINE.value,
        ):
            return False
        if self._filter_key == "new" and not device.is_new:
            return False
        if self._filter_key == "favorite" and not device.is_favorite:
            return False
        if self._category != "all" and device.device_type != self._category:
            return False
        if self._vendor != "all" and (device.vendor or "") != self._vendor:
            return False
        if self._search:
            mac_compact = (device.mac_address or "").replace(":", "").casefold()
            haystack = " ".join(
                [
                    device.ip_address,
                    device.mac_address or "",
                    mac_compact,
                    device.hostname or "",
                    device.vendor or "",
                    device.custom_name or "",
                    device.device_type,
                    TYPE_LABELS.get(device.device_type, ""),
                    STATUS_LABELS.get(device.status, ""),
                    device.status,
                    " ".join(device.tags),
                    device.notes or "",
                ]
            ).casefold()
            if not all(token in haystack for token in self._search.split()):
                return False
        return True

    def lessThan(self, left: ModelIndex, right: ModelIndex) -> bool:
        left_value = left.data(SORT_ROLE)
        right_value = right.data(SORT_ROLE)
        if left_value is None:
            return True
        if right_value is None:
            return False
        try:
            return bool(left_value < right_value)
        except TypeError:
            return str(left_value) < str(right_value)


class DeviceTableDelegate(QStyledItemDelegate):
    def __init__(self, tokens: ThemeTokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._name_font = QFont()
        self._name_font.setPixelSize(13)
        self._name_font.setWeight(QFont.Weight.DemiBold)
        self._secondary_font = QFont()
        self._secondary_font.setPixelSize(11)
        self._secondary_font.setWeight(QFont.Weight.Normal)
        self._pill_font = QFont()
        self._pill_font.setPixelSize(12)
        self._pill_font.setWeight(QFont.Weight.Medium)
        self._category_font = QFont()
        self._category_font.setPixelSize(13)

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens

    def sizeHint(self, option: QStyleOptionViewItem, index: ModelIndex) -> QSize:
        return QSize(70, 54)

    def _paint_cell_background(self, painter: QPainter, option: QStyleOptionViewItem) -> None:
        tokens = self._tokens
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected:
            painter.fillRect(option.rect, qcolor(tokens.row_selected))
        painter.setPen(qcolor(tokens.border))
        painter.drawLine(option.rect.left(), option.rect.bottom(), option.rect.right(), option.rect.bottom())

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: ModelIndex) -> None:
        column = index.column()
        if column not in (COL_FAVORITE, COL_NAME, COL_TYPE, COL_STATUS):
            super().paint(painter, option, index)
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._paint_cell_background(painter, option)
        tokens = self._tokens
        rect = option.rect
        if column == COL_FAVORITE:
            device = index.data(DEVICE_ROLE)
            if isinstance(device, Device) and device.is_favorite:
                pix = icons.pixmap("star", tokens.warning, 17, filled=True)
            else:
                pix = icons.pixmap("star", tokens.text_tertiary, 17)
            x = rect.center().x() - 8
            y = rect.center().y() - 8
            painter.drawPixmap(x, y, pix)
        elif column == COL_NAME:
            device = index.data(DEVICE_ROLE)
            if not isinstance(device, Device):
                painter.restore()
                return
            tile_rect = rect.adjusted(10, (rect.height() - 30) // 2, 0, -(rect.height() - 30) // 2)
            tile_rect.setWidth(30)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(qcolor(tokens.accent_soft))
            painter.drawRoundedRect(tile_rect, 8, 8)
            icon_pix = icons.pixmap(icon_for_type(device.device_type), tokens.accent, 16)
            painter.drawPixmap(tile_rect.center().x() - 8, tile_rect.center().y() - 8, icon_pix)
            text_left = tile_rect.right() + 10
            text_width = max(20, rect.right() - text_left - 6)
            name = device.custom_name or device.hostname or device.vendor or device.ip_address
            secondary = self._secondary_text(device)
            painter.setFont(self._name_font)
            painter.setPen(qcolor(tokens.text))
            name_text = QFontMetrics(self._name_font).elidedText(
                name, Qt.TextElideMode.ElideRight, text_width
            )
            painter.drawText(
                text_left,
                rect.top() + 8,
                text_width,
                rect.height() // 2 - 6,
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                name_text,
            )
            painter.setFont(self._secondary_font)
            painter.setPen(qcolor(tokens.text_secondary))
            secondary_text = QFontMetrics(self._secondary_font).elidedText(
                secondary, Qt.TextElideMode.ElideRight, text_width
            )
            painter.drawText(
                text_left,
                rect.center().y() + 3,
                text_width,
                rect.height() // 2 - 6,
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                secondary_text,
            )
        elif column == COL_TYPE:
            device = index.data(DEVICE_ROLE)
            label = (
                TYPE_LABELS.get(device.device_type, device.device_type) if isinstance(device, Device) else ""
            )
            painter.setFont(self._category_font)
            if isinstance(device, Device) and device.device_type == DeviceType.UNKNOWN.value:
                painter.setPen(qcolor(tokens.text_secondary))
            else:
                painter.setPen(qcolor(tokens.text))
            elided = QFontMetrics(self._category_font).elidedText(
                label, Qt.TextElideMode.ElideRight, max(20, rect.width() - 16)
            )
            painter.drawText(
                rect.adjusted(8, 0, -8, 0),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                elided,
            )
        elif column == COL_STATUS:
            device = index.data(DEVICE_ROLE)
            status = device.status if isinstance(device, Device) else "unknown"
            label = STATUS_LABELS.get(status, status)
            metrics = QFontMetrics(self._pill_font)
            pill_width = min(rect.width() - 10, metrics.horizontalAdvance(label) + 30)
            pill_height = 24
            pill_rect = rect.adjusted(8, (rect.height() - pill_height) // 2, 0, 0)
            pill_rect.setWidth(pill_width)
            pill_rect.setHeight(pill_height)
            background, foreground, dot = self._status_colors(status)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(background)
            painter.drawRoundedRect(pill_rect, 12, 12)
            painter.setBrush(dot)
            painter.drawEllipse(pill_rect.left() + 9, pill_rect.center().y() - 3, 6, 6)
            painter.setFont(self._pill_font)
            painter.setPen(foreground)
            painter.drawText(
                pill_rect.adjusted(21, 0, -6, 0),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                metrics.elidedText(label, Qt.TextElideMode.ElideRight, pill_width - 27),
            )
        painter.restore()

    def _status_colors(self, status: str) -> tuple[QColor, QColor, QColor]:
        tokens = self._tokens
        dot = status_color(status, tokens)
        if status == "online":
            background = qcolor(tokens.success_soft)
        elif status == "unreachable":
            background = qcolor(tokens.warning_soft)
        elif status == "offline":
            background = qcolor(tokens.danger_soft)
        else:
            background = qcolor(tokens.neutral_soft)
        return background, qcolor(tokens.text), dot

    @staticmethod
    def _secondary_text(device: Device) -> str:
        type_label = TYPE_LABELS.get(device.device_type, device.device_type)
        if device.custom_name:
            base = device.hostname or device.vendor or type_label
        elif device.hostname:
            base = device.vendor or type_label
        elif device.vendor:
            base = type_label
        else:
            base = type_label
        markers: list[str] = []
        if device.is_gateway:
            markers.append("Шлюз")
        if device.is_local:
            markers.append("Это устройство")
        if markers:
            return f"{' · '.join(markers)} · {base}"
        return base


class DevicesPage(QWidget):
    navigate = Signal(str, object)

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._context = context
        self._tokens = context.theme.tokens
        self._loaded = False
        self._refreshing = False
        self._load_error = False
        self._all_devices: list[Device] = []
        self._device_by_id: dict[int, Device] = {}
        self._detail_visible = False
        self._narrow = False
        self._export_worker: ExportWorker | None = None
        self._suppress_detail = False
        self._pending_select_id: int | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 24)
        root.setSpacing(12)

        self.header = PageHeader("Устройства", "Каталог обнаруженных устройств сети")
        self.refresh_button = QPushButton()
        self.refresh_button.setProperty("variant", "secondary")
        self.refresh_button.setToolTip("Обновить список")
        self.refresh_button.setFixedSize(34, 34)
        self.refresh_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_button.clicked.connect(lambda: self.refresh(force_network=True))
        self.export_button = QPushButton("Экспорт")
        self.export_button.setProperty("variant", "secondary")
        self.export_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_menu = QMenu(self)
        self.action_export_selected_csv = self.export_menu.addAction("Выбранные устройства → CSV")
        self.action_export_selected_json = self.export_menu.addAction("Выбранные устройства → JSON")
        self.export_menu.addSeparator()
        self.action_export_all_csv = self.export_menu.addAction("Все устройства → CSV")
        self.action_export_all_json = self.export_menu.addAction("Все устройства → JSON")
        self.export_menu.aboutToShow.connect(self._prepare_export_menu)
        self.export_button.setMenu(self.export_menu)
        self.action_export_selected_csv.triggered.connect(lambda: self._start_export("csv", selected=True))
        self.action_export_selected_json.triggered.connect(lambda: self._start_export("json", selected=True))
        self.action_export_all_csv.triggered.connect(lambda: self._start_export("csv", selected=False))
        self.action_export_all_json.triggered.connect(lambda: self._start_export("json", selected=False))
        self.header.add_action(self.refresh_button)
        self.header.add_action(self.export_button)
        root.addWidget(self.header)

        self.banner = Banner("info", "", tokens=self._tokens)
        root.addWidget(self.banner)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(12)

        left_card = make_card()
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(0)

        # Панель поиска и фильтров в два ряда, чтобы не распирать ширину каталога
        # при открытой панели устройства и на небольших экранах.
        toolbar = QWidget()
        toolbar_layout = QVBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(14, 10, 14, 10)
        toolbar_layout.setSpacing(8)
        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.search_field = SearchField("Поиск по IP, MAC, имени, производителю…")
        self.search_field.setMinimumHeight(36)
        self.search_field.textChanged.connect(self._on_filters_changed)
        search_row.addWidget(self.search_field, 1)

        self.reset_filters_button = QPushButton()
        self.reset_filters_button.setProperty("variant", "secondary")
        self.reset_filters_button.setToolTip("Сбросить фильтры")
        self.reset_filters_button.setFixedSize(36, 36)
        self.reset_filters_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_filters_button.clicked.connect(self._reset_filters)
        self.reset_filters_button.setEnabled(False)
        search_row.addWidget(self.reset_filters_button)
        toolbar_layout.addLayout(search_row)

        filters_row = QHBoxLayout()
        filters_row.setSpacing(8)
        self.status_filter = QComboBox()
        self.status_filter.addItem("Все устройства", "all")
        self.status_filter.addItem("Активные", "online")
        self.status_filter.addItem("Недоступные", "unavailable")
        self.status_filter.addItem("Новые", "new")
        self.status_filter.addItem("Избранные", "favorite")
        self.status_filter.setMinimumWidth(88)
        self.status_filter.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.status_filter.currentIndexChanged.connect(self._on_filters_changed)
        filters_row.addWidget(self.status_filter, 1)

        self.category_filter = QComboBox()
        self.category_filter.addItem("Все категории", "all")
        for device_type in DeviceType:
            self.category_filter.addItem(TYPE_LABELS[device_type.value], device_type.value)
        self.category_filter.setMinimumWidth(96)
        self.category_filter.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.category_filter.currentIndexChanged.connect(self._on_filters_changed)
        filters_row.addWidget(self.category_filter, 1)

        self.vendor_filter = QComboBox()
        self.vendor_filter.addItem("Все производители", "all")
        self.vendor_filter.setMinimumWidth(104)
        self.vendor_filter.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.vendor_filter.currentIndexChanged.connect(self._on_filters_changed)
        filters_row.addWidget(self.vendor_filter, 1)
        toolbar_layout.addLayout(filters_row)

        left_layout.addWidget(toolbar)
        left_layout.addWidget(make_divider())

        self.stack = QStackedWidget()
        self.model = DeviceTableModel(self)
        self.proxy = DeviceFilterProxyModel(self)
        self.proxy.setSourceModel(self.model)
        self.delegate = DeviceTableDelegate(self._tokens, self)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setItemDelegate(self.delegate)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(54)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table.setSortingEnabled(True)
        self.table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setMinimumSectionSize(32)
        header.setSectionResizeMode(COL_FAVORITE, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(COL_IP, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(COL_MAC, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(COL_VENDOR, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(COL_TYPE, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(COL_LAST_SEEN, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(COL_FAVORITE, 38)
        self.table.setColumnWidth(COL_IP, 123)
        self.table.setColumnWidth(COL_MAC, 153)
        self.table.setColumnWidth(COL_VENDOR, 166)
        self.table.setColumnWidth(COL_TYPE, 112)
        self.table.setColumnWidth(COL_STATUS, 120)
        self.table.setColumnWidth(COL_LAST_SEEN, 132)
        self.table.sortByColumn(COL_IP, Qt.SortOrder.AscendingOrder)
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        self.table.clicked.connect(lambda _index: self._sync_detail_from_selection())

        self.state_view = StateView()
        self.state_view.action_clicked.connect(self._on_state_action)
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.state_view)
        left_layout.addWidget(self.stack, 1)
        self.left_card = left_card
        self.splitter.addWidget(left_card)

        self.detail = DeviceDetailPanel(context, self)
        self.detail.setVisible(False)
        self.detail.closed.connect(self._close_detail)
        self.detail.notify.connect(self._show_banner)
        self.splitter.addWidget(self.detail)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([760, 360])
        root.addWidget(self.splitter, 1)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(30)
        self._refresh_timer.timeout.connect(self._scheduled_refresh)
        self._banner_timer = QTimer(self)
        self._banner_timer.setSingleShot(True)
        self._banner_timer.timeout.connect(self.banner.hide)
        self._export_pool = QThreadPool(self)
        self._export_pool.setMaxThreadCount(1)

        context.events.devices_changed.connect(self._schedule_refresh)
        context.theme.theme_changed.connect(self._apply_theme)
        self._apply_theme(self._tokens)
        self._update_visible_columns()

    # ------------------------------------------------------------------ theme
    def _apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.refresh_button.setIcon(icons.icon("refresh", tokens.text, 15))
        self.export_button.setIcon(icons.icon("download", tokens.text, 15))
        self.reset_filters_button.setIcon(icons.icon("rotate-ccw", tokens.text_secondary, 15))
        self.refresh_button.setIconSize(QSize(15, 15))
        self.export_button.setIconSize(QSize(15, 15))
        self.reset_filters_button.setIconSize(QSize(15, 15))
        self.search_field.apply_tokens(tokens)
        self.delegate.set_tokens(tokens)
        self.state_view.set_tokens(tokens)
        self.banner.set_tokens(tokens)
        self.table.viewport().update()
        self.table.horizontalHeader().viewport().update()

    # --------------------------------------------------------------- lifecycle
    def on_show(self) -> None:
        if not self._loaded:
            self.state_view.set_tokens(self._tokens)
            self.state_view.set_state(
                "loading",
                "Загрузка каталога устройств…",
                "Читаем локальную базу данных.",
            )
            self.stack.setCurrentWidget(self.state_view)
            QTimer.singleShot(0, self._first_load)
        else:
            self.refresh()

    def _first_load(self) -> None:
        if not self._loaded:
            self.refresh()
            self._loaded = True

    def select_device(self, device_id: int) -> None:
        """Открывает карточку устройства по идентификатору (переход из других страниц)."""
        self._pending_select_id = device_id
        if self._loaded and not self._refreshing:
            self._apply_pending_selection()

    def _apply_pending_selection(self) -> None:
        device_id = self._pending_select_id
        if device_id is None:
            return
        self._pending_select_id = None
        if device_id not in self._device_by_id:
            return
        if not self._is_id_visible(device_id):
            self._refreshing = True
            try:
                self._reset_filters()
            finally:
                self._refreshing = False
            self._update_subtitle()
            self._update_table_state()
            self._update_styles_for_filters()
        self._refreshing = True
        try:
            self._restore_selection(device_id, [])
        finally:
            self._refreshing = False

    def _schedule_refresh(self, *_args: object) -> None:
        if self._loaded:
            self._refresh_timer.start()

    def _scheduled_refresh(self) -> None:
        if self._loaded:
            self.refresh()

    # -------------------------------------------------------------------- data
    def refresh(self, *, force_network: bool = False) -> None:
        if self._refreshing:
            return
        self._refreshing = True
        try:
            current_detail_id = self.detail.device_id if self._detail_visible else None
            previous_selected = self._selected_ids() if self._loaded else []
            with self._context.db.session() as session:
                devices = DeviceRepository(session).list_all()
            self._load_error = False
            self._all_devices = devices
            self._device_by_id = {device.id: device for device in devices}
            self._update_vendor_filter(devices)
            self.model.set_devices(devices)
            self.proxy.invalidate_rows()
            self._restore_selection(current_detail_id, previous_selected)
            self._update_subtitle()
            self._update_table_state()
            self._update_styles_for_filters()
            self.export_button.setEnabled(bool(devices) and self._export_worker is None)
            if current_detail_id is not None and self._detail_visible:
                device = self._device_by_id.get(current_detail_id)
                if device is None or not self._is_id_visible(current_detail_id):
                    self._hide_detail_internal()
                else:
                    self.detail.set_device(device)
            elif not devices:
                self._hide_detail_internal()
            self._refreshing = False
            self._apply_pending_selection()
        except Exception:
            logger.exception("Devices refresh failed")
            self._load_error = True
            self._update_table_state()
        finally:
            self._refreshing = False

    def _update_vendor_filter(self, devices: list[Device]) -> None:
        current = self.vendor_filter.currentData() or "all"
        vendors = sorted({device.vendor for device in devices if device.vendor}, key=str.casefold)
        self.vendor_filter.blockSignals(True)
        self.vendor_filter.clear()
        self.vendor_filter.addItem("Все производители", "all")
        for vendor in vendors:
            self.vendor_filter.addItem(vendor, vendor)
        index = self.vendor_filter.findData(current)
        if index < 0:
            index = 0
        self.vendor_filter.setCurrentIndex(index)
        self.vendor_filter.blockSignals(False)
        self.proxy.set_vendor(self.vendor_filter.currentData() or "all")

    def _restore_selection(self, current_detail_id: int | None, previous_selected: list[int]) -> None:
        selection_model = self.table.selectionModel()
        selection_model.clearSelection()
        wanted = (
            current_detail_id
            if current_detail_id is not None
            else (previous_selected[0] if previous_selected else None)
        )
        if wanted is None or not self._is_id_visible(wanted):
            if self._detail_visible:
                self._hide_detail_internal()
            return
        proxy_index = self._proxy_index_for_id(wanted)
        if proxy_index is None:
            self._hide_detail_internal()
            return
        selection_model.setCurrentIndex(
            proxy_index,
            QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
        )
        self.table.scrollTo(proxy_index)
        device = self._device_by_id.get(wanted)
        if device is not None:
            self._present_detail(device)

    def _is_id_visible(self, device_id: int) -> bool:
        return self._proxy_index_for_id(device_id) is not None

    def _proxy_index_for_id(self, device_id: int) -> QModelIndex | None:
        for row in range(self.model.rowCount()):
            device = self.model.device_at(row)
            if device is not None and device.id == device_id:
                source_index = self.model.index(row, 0)
                proxy_index = self.proxy.mapFromSource(source_index)
                if proxy_index.isValid():
                    return proxy_index
                return None
        return None

    def _selected_ids(self) -> list[int]:
        if not hasattr(self, "table") or self.table.selectionModel() is None:
            return []
        result: list[int] = []
        for proxy_index in self.table.selectionModel().selectedRows(COL_FAVORITE):
            source = self.proxy.mapToSource(proxy_index)
            device = self.model.device_at(source.row())
            if device is not None:
                result.append(device.id)
        return result

    def _selected_devices(self) -> list[Device]:
        return [
            self._device_by_id[device_id]
            for device_id in self._selected_ids()
            if device_id in self._device_by_id
        ]

    # ------------------------------------------------------------------ filters
    def _filter_active(self) -> bool:
        return bool(
            self.search_field.text().strip()
            or (self.status_filter.currentData() or "all") != "all"
            or (self.category_filter.currentData() or "all") != "all"
            or (self.vendor_filter.currentData() or "all") != "all"
        )

    def _on_filters_changed(self, *_args: object) -> None:
        self.proxy.set_search(self.search_field.text())
        self.proxy.set_filter_key(str(self.status_filter.currentData() or "all"))
        self.proxy.set_category(str(self.category_filter.currentData() or "all"))
        self.proxy.set_vendor(str(self.vendor_filter.currentData() or "all"))
        self._update_styles_for_filters()
        self._update_subtitle()
        self._update_table_state()
        self._sync_detail_from_selection()

    def _update_styles_for_filters(self) -> None:
        self.reset_filters_button.setEnabled(self._filter_active())

    def _reset_filters(self) -> None:
        self.search_field.blockSignals(True)
        self.status_filter.blockSignals(True)
        self.category_filter.blockSignals(True)
        self.vendor_filter.blockSignals(True)
        self.search_field.clear()
        self.status_filter.setCurrentIndex(0)
        self.category_filter.setCurrentIndex(0)
        self.vendor_filter.setCurrentIndex(0)
        self.search_field.blockSignals(False)
        self.status_filter.blockSignals(False)
        self.category_filter.blockSignals(False)
        self.vendor_filter.blockSignals(False)
        self._on_filters_changed()

    def _update_subtitle(self) -> None:
        total = len(self._all_devices)
        online = sum(1 for device in self._all_devices if device.status == DeviceStatus.ONLINE.value)
        visible = self.proxy.rowCount()
        total_text = f"{total} {plural_ru(total, 'устройство', 'устройства', 'устройств')} в каталоге"
        parts = [total_text, f"{online} доступно"]
        if self._filter_active() and not self._load_error:
            parts.append(f"показано {visible}")
        self.header.set_subtitle("  ·  ".join(parts))

    def _update_table_state(self, *, loading: bool = False) -> None:
        if loading:
            self.state_view.set_state(
                "loading", "Загрузка каталога устройств…", "Читаем локальную базу данных."
            )
            self.stack.setCurrentWidget(self.state_view)
            return
        if self._load_error:
            self.state_view.set_state(
                "error",
                "Не удалось загрузить каталог устройств",
                "Проверьте доступ к локальной базе данных. Технические подробности сохранены в журнале.",
                action_text="Повторить",
                icon_name="alert",
            )
            self.stack.setCurrentWidget(self.state_view)
            return
        if not self._all_devices:
            self.state_view.set_state(
                "empty",
                "Устройств пока нет",
                "Запустите сканирование сети, чтобы обнаружить устройства. Найденные узлы появятся "
                "в каталоге вместе с адресами, производителями и историей доступности.",
                action_text="Перейти к сканеру",
                icon_name="devices",
            )
            self.stack.setCurrentWidget(self.state_view)
            return
        if self.proxy.rowCount() == 0:
            self.state_view.set_state(
                "empty",
                "Ничего не найдено",
                "Попробуйте изменить поисковый запрос или сбросить выбранные фильтры.",
                action_text="Сбросить фильтры",
                icon_name="search",
            )
            self.stack.setCurrentWidget(self.state_view)
            return
        self.stack.setCurrentWidget(self.table)

    def _on_state_action(self) -> None:
        if self._load_error:
            self.refresh(force_network=True)
        elif not self._all_devices:
            self.navigate.emit("scanner", None)
        else:
            self._reset_filters()

    # ------------------------------------------------------------------- detail
    def _on_selection_changed(self, *_args: object) -> None:
        if self._refreshing or self._suppress_detail:
            return
        self._sync_detail_from_selection()

    def _sync_detail_from_selection(self) -> None:
        if self._refreshing or self._suppress_detail:
            return
        ids = self._selected_ids()
        if not ids:
            self._hide_detail_internal()
            return
        current = self.table.currentIndex()
        target_id = ids[0]
        if current.isValid() and current.row() in {
            index.row() for index in self.table.selectionModel().selectedRows(COL_FAVORITE)
        }:
            source = self.proxy.mapToSource(current)
            device = self.model.device_at(source.row())
            if device is not None and device.id in ids:
                target_id = device.id
        device = self._device_by_id.get(target_id)
        if device is not None:
            self._present_detail(device)

    def _present_detail(self, device: Device) -> None:
        self._detail_visible = True
        self.detail.setVisible(True)
        self.detail.set_device(device)
        self._apply_responsive_layout()
        self._update_visible_columns()

    def _hide_detail_internal(self) -> None:
        self._detail_visible = False
        self.detail.clear()
        self.detail.setVisible(False)
        self.detail.reset_edit_mode()
        self._apply_responsive_layout()
        self._update_visible_columns()

    def _close_detail(self) -> None:
        self._suppress_detail = True
        self.table.clearSelection()
        self._suppress_detail = False
        self._hide_detail_internal()

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._apply_responsive_layout()
        self._update_visible_columns()

    def _apply_responsive_layout(self) -> None:
        """На узком экране открытая панель устройства заменяет таблицу, а не сжимает её."""
        if not hasattr(self, "splitter") or not hasattr(self, "detail"):
            return
        narrow = self.width() < _DETAIL_NARROW_BREAKPOINT
        was_narrow = self._narrow
        self._narrow = narrow
        if narrow:
            if self._detail_visible:
                self.left_card.setVisible(False)
                self.detail.setMaximumWidth(16777215)
            else:
                self.left_card.setVisible(True)
                self.detail.setMaximumWidth(392)
            return
        self.left_card.setVisible(True)
        self.detail.setMaximumWidth(392)
        if self._detail_visible and (was_narrow or self.splitter.sizes()[0] < 100):
            total = max(640, self.width() - 56 - self.splitter.handleWidth())
            detail_width = 360
            self.splitter.setSizes([max(320, total - detail_width), detail_width])

    def _update_visible_columns(self) -> None:
        if not hasattr(self, "table"):
            return
        if self._narrow and self._detail_visible:
            # Таблица скрыта: панель устройства занимает всю ширину страницы.
            return
        estimated_width = self.width() - 56 - 24
        hidden: set[int] = set()
        if self._detail_visible:
            detail_width = min(392, max(320, self.detail.width()))
            estimated_width -= detail_width + 12
            # В подробной панели эти данные уже показаны, поэтому освобождаем место имени.
            hidden.update({COL_MAC, COL_VENDOR, COL_LAST_SEEN})
            if estimated_width < 560:
                hidden.add(COL_TYPE)
        else:
            if estimated_width < 890:
                hidden.add(COL_VENDOR)
            if estimated_width < 760:
                hidden.add(COL_LAST_SEEN)
            if estimated_width < 660:
                hidden.add(COL_MAC)
        for column in range(COLUMN_COUNT):
            self.table.setColumnHidden(column, column in hidden)

    # ------------------------------------------------------------------ banners
    def _show_banner(self, kind: str, text: str) -> None:
        self._banner_timer.stop()
        self.banner.set_message(kind, text, visible=True)
        if kind in ("success", "info"):
            self._banner_timer.start(7000)

    # ------------------------------------------------------------------- export
    def _prepare_export_menu(self) -> None:
        selected = len(self._selected_devices()) if self._loaded else 0
        total = len(self._all_devices)
        running = self._export_worker is not None
        for action in (
            self.action_export_selected_csv,
            self.action_export_selected_json,
        ):
            action.setEnabled(selected > 0 and not running)
            export_format = "CSV" if action is self.action_export_selected_csv else "JSON"
            action.setText(f"Выбранные устройства ({selected}) → {export_format}")
        for action in (self.action_export_all_csv, self.action_export_all_json):
            action.setEnabled(total > 0 and not running)
            export_format = "CSV" if action is self.action_export_all_csv else "JSON"
            action.setText(f"Все устройства ({total}) → {export_format}")

    def _start_export(self, fmt: str, *, selected: bool) -> None:
        if self._export_worker is not None:
            self._show_banner("warning", "Экспорт уже выполняется. Дождитесь его завершения.")
            return
        devices = self._selected_devices() if selected else list(self._all_devices)
        if not devices:
            self._show_banner("warning", "Нет устройств для экспорта")
            return
        documents = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        directory = Path(documents) if documents else Path.home()
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        default_path = str(directory / f"netwatch-devices-{stamp}.{fmt}")
        file_filter = "CSV (*.csv)" if fmt == "csv" else "JSON (*.json)"
        chosen, _ = QFileDialog.getSaveFileName(self, "Экспорт устройств", default_path, file_filter)
        if not chosen:
            return
        target = Path(chosen)
        if target.suffix.lower() != f".{fmt}":
            target = target.with_name(f"{target.name}.{fmt}")
        worker = ExportWorker(self._context.export_service, devices, str(target), fmt)
        worker.signals.finished.connect(self._on_export_finished)
        worker.signals.failed.connect(self._on_export_failed)
        self._export_worker = worker
        self.export_button.setEnabled(False)
        self._show_banner("info", f"Экспорт {len(devices)} устройств в {fmt.upper()}…")
        self._export_pool.start(worker)

    def _on_export_finished(self, summary: ExportSummary) -> None:
        self._export_worker = None
        self.export_button.setEnabled(bool(self._all_devices))
        self._show_banner(
            "success",
            f"Экспортировано устройств: {summary.count}. Файл сохранён: {summary.path}",
        )

    def _on_export_failed(self, message: str) -> None:
        self._export_worker = None
        self.export_button.setEnabled(bool(self._all_devices))
        self._show_banner("danger", message)

    def shutdown_export(self, timeout_ms: int = 3000) -> bool:
        return bool(self._export_pool.waitForDone(timeout_ms))
