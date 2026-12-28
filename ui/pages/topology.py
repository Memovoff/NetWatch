"""Интерактивная логическая карта сети (QGraphicsView / QGraphicsScene)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGraphicsItem,
    QGraphicsObject,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsSceneHoverEvent,
    QGraphicsSceneMouseEvent,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QStyleOptionGraphicsItem,
    QVBoxLayout,
    QWidget,
)

from app.constants import STATUS_LABELS, TYPE_LABELS
from core.topology_manager import TopologyNodeSpec, compute_topology_layout
from database.models import Device
from database.repositories import DeviceRepository
from models.device import DeviceType
from ui.components.common import PageHeader, make_card, make_divider, make_label
from ui.components.device_card import icon_for_type
from ui.components.state_view import StateView
from ui.formatting import escape_tooltip, plural_ru
from ui.styles import icons
from ui.styles.colors import qcolor
from ui.styles.tokens import ThemeTokens

if TYPE_CHECKING:
    from app.application import AppContext

logger = logging.getLogger(__name__)

_VIRTUAL_GATEWAY_ID = -1
_STATUS_TOPOLOGY_RING = {
    "online": "success",
    "unreachable": "danger",
    "offline": "danger",
    "unknown": "neutral",
}


class _NodeItem(QGraphicsObject):
    def __init__(
        self,
        *,
        device_id: int | None,
        label: str,
        ip_address: str,
        device_type: str,
        status: str,
        icon_name: str,
        tooltip: str,
        is_gateway: bool,
        tokens: ThemeTokens,
        on_position_changed: Callable[[_NodeItem], None],
        on_double_clicked: Callable[[int | None], None],
    ) -> None:
        super().__init__()
        self.device_id = device_id
        self._label = label
        self._ip = ip_address
        self._device_type = device_type
        self._status = status
        self._icon_name = icon_name
        self._is_gateway = is_gateway
        self._tokens = tokens
        self._on_position_changed = on_position_changed
        self._on_double_clicked = on_double_clicked
        self._hovered = False
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setZValue(2)
        self.setToolTip(escape_tooltip(tooltip))
        self._label_font = QFont()
        self._label_font.setPixelSize(12)
        self._label_font.setWeight(QFont.Weight.DemiBold)
        self._ip_font = QFont()
        self._ip_font.setPixelSize(11)
        self._ip_font.setWeight(QFont.Weight.Normal)

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def boundingRect(self) -> QRectF:
        return QRectF(-98.0, -42.0, 196.0, 114.0)

    def _ring_color(self) -> QColor:
        tokens = self._tokens
        if self._is_gateway:
            return qcolor(tokens.accent)
        key = _STATUS_TOPOLOGY_RING.get(self._status, "neutral")
        return qcolor(getattr(tokens, key))

    def _fill_color(self) -> QColor:
        tokens = self._tokens
        if self._is_gateway:
            return qcolor(tokens.accent_soft)
        return qcolor(tokens.surface)

    def paint(
        self, painter: QPainter, option: QStyleOptionGraphicsItem, widget: QWidget | None = None
    ) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        tokens = self._tokens
        radius = 33.0
        if self.isSelected() or self._hovered:
            halo_pen = QPen(qcolor(tokens.accent, 0.22 if self.isSelected() else 0.14), 6.0)
            halo_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(halo_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(0.0, 0.0), radius + 3.0, radius + 3.0)
        ring = self._ring_color()
        ring_pen = QPen(ring, 3.0 if self._hovered else 2.4)
        if self._status in ("offline", "unreachable") and not self._is_gateway:
            ring_pen.setStyle(Qt.PenStyle.SolidLine)
        painter.setPen(ring_pen)
        painter.setBrush(self._fill_color())
        painter.drawEllipse(QPointF(0.0, 0.0), radius, radius)

        icon_color = tokens.accent if self._is_gateway else tokens.text_secondary
        icon_pix = icons.pixmap(self._icon_name, icon_color, 24)
        painter.drawPixmap(-12, -12, icon_pix)

        painter.setFont(self._label_font)
        painter.setPen(qcolor(tokens.text))
        name = QFontMetrics(self._label_font).elidedText(self._label, Qt.TextElideMode.ElideRight, 184)
        painter.drawText(
            QRectF(-94.0, 41.0, 188.0, 18.0),
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            name,
        )
        painter.setFont(self._ip_font)
        painter.setPen(qcolor(tokens.text_secondary))
        painter.drawText(
            QRectF(-94.0, 58.0, 188.0, 16.0),
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            self._ip,
        )

    def hoverEnterEvent(self, event: QGraphicsSceneHoverEvent) -> None:
        self._hovered = True
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event: QGraphicsSceneHoverEvent) -> None:
        self._hovered = False
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.update()
        super().hoverLeaveEvent(event)

    def mouseDoubleClickEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        self._on_double_clicked(self.device_id)
        # Событие не передаётся дальше, чтобы двойной клик не запускал перемещение.
        event.accept()

    def itemChange(self, change: QGraphicsItem.GraphicsItemChange, value: object) -> object:
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self._on_position_changed(self)
        return super().itemChange(change, value)


class _EdgeItem(QGraphicsPathItem):
    def __init__(
        self,
        source: _NodeItem,
        target: _NodeItem,
        tokens: ThemeTokens,
        *,
        target_offline: bool,
    ) -> None:
        super().__init__()
        self._source = source
        self._target = target
        self._tokens = tokens
        self._target_offline = target_offline
        self.setZValue(-1)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self._apply_pen()
        self.update_path()

    def set_tokens(self, tokens: ThemeTokens, *, target_offline: bool | None = None) -> None:
        self._tokens = tokens
        if target_offline is not None:
            self._target_offline = target_offline
        self._apply_pen()

    def _apply_pen(self) -> None:
        color = qcolor(self._tokens.border_strong, 0.7 if self._target_offline else 1.0)
        pen = QPen(color, 1.3)
        if self._target_offline:
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setDashPattern([4.0, 4.0])
        self.setPen(pen)

    def update_path(self) -> None:
        path = QPainterPath()
        source_pos = self._source.pos()
        target_pos = self._target.pos()
        path.moveTo(source_pos)
        path.lineTo(target_pos)
        self.setPath(path)


class TopologyView(QGraphicsView):
    zoom_changed = Signal(int)

    def __init__(self, scene: QGraphicsScene, tokens: ThemeTokens, parent: QWidget | None = None) -> None:
        super().__init__(scene, parent)
        self._tokens = tokens
        self._panning = False
        self._pan_start = QPointF()
        self.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.BoundingRectViewportUpdate)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setBackgroundBrush(Qt.BrushStyle.NoBrush)
        self.setStyleSheet("QGraphicsView { background: transparent; border: none; }")
        self.setMinimumHeight(300)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.viewport().update()

    def drawBackground(self, painter: QPainter, rect: QRectF | QRect) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dot_color = qcolor(self._tokens.border_strong, 0.55)
        painter.setPen(QPen(dot_color, 1.4))
        step = 30.0
        left = int(rect.left() / step) * step
        top = int(rect.top() / step) * step
        x = left
        while x < rect.right():
            y = top
            while y < rect.bottom():
                painter.drawPoint(QPointF(x, y))
                y += step
            x += step
        painter.restore()

    def _emit_zoom(self) -> None:
        self.zoom_changed.emit(round(self.transform().m11() * 100))

    def fit_content(self) -> None:
        scene = self.scene()
        if scene is None:
            return
        rect = scene.itemsBoundingRect()
        if rect.isNull() or rect.isEmpty():
            return
        padded = rect.adjusted(-60.0, -50.0, 60.0, 55.0)
        self.resetTransform()
        self.fitInView(padded, Qt.AspectRatioMode.KeepAspectRatio)
        if self.transform().m11() > 1.0:
            self.resetTransform()
            self.centerOn(rect.center())
        self._emit_zoom()

    def zoom_by(self, factor: float) -> None:
        current = self.transform().m11()
        target = current * factor
        if target < 0.25 or target > 2.4:
            return
        previous_anchor = self.transformationAnchor()
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.scale(factor, factor)
        self.setTransformationAnchor(previous_anchor)
        self._emit_zoom()

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        self.zoom_by(1.14 if delta > 0 else 1.0 / 1.14)
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            item = self.itemAt(event.position().toPoint())
            if item is None or isinstance(item, _EdgeItem):
                self._panning = True
                self._pan_start = event.position()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning = True
            self._pan_start = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._panning:
            delta = event.position() - self._pan_start
            self._pan_start = event.position()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - int(delta.x()))
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - int(delta.y()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._panning and event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            self._panning = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _LegendItem(QWidget):
    def __init__(self, color: str, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.dot = QLabel()
        self.dot.setFixedSize(8, 8)
        layout.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.label = make_label(text, "caption")
        layout.addWidget(self.label)
        self.set_color(color)

    def set_color(self, color: str) -> None:
        self.dot.setStyleSheet(f"background: {color}; border-radius: 4px; border: none;")


class TopologyPage(QWidget):
    navigate = Signal(str, object)
    view: TopologyView

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._context = context
        self._tokens = context.theme.tokens
        self._loaded = False
        self._refreshing = False
        self._load_error = False
        self._all_devices: list[Device] = []
        self._node_items: dict[int, _NodeItem] = {}
        self._edges: list[_EdgeItem] = []
        self._gateway_key: int | None = None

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
            "Топология сети",
            "Логическая схема принадлежности устройств к сети. Перетаскивайте узлы, "
            "используйте колесо мыши для масштаба; двойной клик откроет устройство в каталоге.",
        )
        body.addWidget(self.header)

        self.card = make_card()
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        toolbar = QWidget()
        toolbar_layout = QVBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(14, 8, 14, 8)
        toolbar_layout.setSpacing(6)
        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)
        self.category_filter = QComboBox()
        self.category_filter.addItem("Все категории", "all")
        for device_type in DeviceType:
            self.category_filter.addItem(TYPE_LABELS[device_type.value], device_type.value)
        self.category_filter.setMinimumWidth(140)
        self.category_filter.currentIndexChanged.connect(self._on_filter_changed)
        filter_row.addWidget(self.category_filter)

        self.hide_unavailable = QCheckBox("Скрывать недоступные")
        self.hide_unavailable.toggled.connect(self._on_filter_changed)
        filter_row.addWidget(self.hide_unavailable)
        filter_row.addStretch(1)
        self.count_label = make_label("", "caption")
        filter_row.addWidget(self.count_label)
        toolbar_layout.addLayout(filter_row)

        zoom_row = QHBoxLayout()
        zoom_row.setSpacing(6)
        zoom_row.addStretch(1)
        self.zoom_out_button = QPushButton()
        self.zoom_out_button.setProperty("variant", "secondary")
        self.zoom_out_button.setToolTip("Уменьшить масштаб")
        self.zoom_out_button.setFixedSize(30, 30)
        self.zoom_out_button.clicked.connect(lambda: self.view.zoom_by(1.0 / 1.18))
        self.zoom_label = make_label("100%", "caption")
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_label.setFixedWidth(44)
        self.zoom_in_button = QPushButton()
        self.zoom_in_button.setProperty("variant", "secondary")
        self.zoom_in_button.setToolTip("Увеличить масштаб")
        self.zoom_in_button.setFixedSize(30, 30)
        self.zoom_in_button.clicked.connect(lambda: self.view.zoom_by(1.18))
        self.fit_button = QPushButton()
        self.fit_button.setProperty("variant", "secondary")
        self.fit_button.setToolTip("Показать всю схему")
        self.fit_button.setFixedSize(30, 30)
        self.fit_button.clicked.connect(lambda: self.view.fit_content())
        self.relayout_button = QPushButton("Разместить")
        self.relayout_button.setProperty("variant", "secondary")
        self.relayout_button.setToolTip("Вернуть автоматическое расположение узлов")
        self.relayout_button.clicked.connect(self._relayout_clicked)
        for widget in (
            self.zoom_out_button,
            self.zoom_label,
            self.zoom_in_button,
            self.fit_button,
            self.relayout_button,
        ):
            zoom_row.addWidget(widget)
        toolbar_layout.addLayout(zoom_row)
        card_layout.addWidget(toolbar)
        card_layout.addWidget(make_divider())

        self.scene = QGraphicsScene(self)
        self.view = TopologyView(self.scene, self._tokens, self)
        self.view.zoom_changed.connect(lambda percent: self.zoom_label.setText(f"{percent}%"))
        self.state_view = StateView(self)
        self.state_view.action_clicked.connect(self._on_state_action)
        self.stack = QStackedWidget(self)
        self.stack.addWidget(self.view)
        self.stack.addWidget(self.state_view)
        card_layout.addWidget(self.stack, 1)

        card_layout.addWidget(make_divider())
        footer = QWidget()
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(14, 8, 14, 9)
        footer_layout.setSpacing(14)
        self._legend_online = _LegendItem(self._tokens.success, "Доступно")
        self._legend_unavailable = _LegendItem(self._tokens.danger, "Недоступно / не отвечает")
        self._legend_unknown = _LegendItem(self._tokens.neutral, "Статус неизвестен")
        self._legend_gateway = _LegendItem(self._tokens.accent, "Шлюз")
        for item in (
            self._legend_online,
            self._legend_unavailable,
            self._legend_unknown,
            self._legend_gateway,
        ):
            footer_layout.addWidget(item)
        footer_layout.addStretch(1)
        self.footer_note = make_label(
            "Схема отражает логическую принадлежность к сети, а не физические связи.", "tertiary"
        )
        footer_layout.addWidget(self.footer_note)
        card_layout.addWidget(footer)
        body.addWidget(self.card, 1)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(40)
        self._refresh_timer.timeout.connect(self._scheduled_refresh)
        context.events.devices_changed.connect(self._schedule_refresh)
        context.theme.theme_changed.connect(self._apply_theme)
        self._apply_theme(self._tokens)

    # ------------------------------------------------------------------ theme
    def _apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.zoom_in_button.setIcon(icons.icon("plus", tokens.text, 15))
        self.zoom_out_button.setIcon(icons.icon("minus", tokens.text, 15))
        self.fit_button.setIcon(icons.icon("maximize", tokens.text, 14))
        for button in (self.zoom_in_button, self.zoom_out_button, self.fit_button):
            button.setIconSize(QSize(15, 15))
        self.view.set_tokens(tokens)
        self.state_view.set_tokens(tokens)
        self._legend_online.set_color(tokens.success)
        self._legend_unavailable.set_color(tokens.danger)
        self._legend_unknown.set_color(tokens.neutral)
        self._legend_gateway.set_color(tokens.accent)
        for node in self._node_items.values():
            node.set_tokens(tokens)
        for edge in self._edges:
            edge.set_tokens(tokens)

    # --------------------------------------------------------------- lifecycle
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.footer_note.setVisible(event.size().width() >= 980)

    def on_show(self) -> None:
        if not self._loaded:
            self.state_view.set_state(
                "loading", "Построение карты сети…", "Загружаем устройства из локального каталога."
            )
            self.stack.setCurrentWidget(self.state_view)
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

    def _scheduled_refresh(self) -> None:
        if self._loaded:
            self.refresh()

    # -------------------------------------------------------------------- data
    def refresh(self) -> None:
        if self._refreshing:
            return
        self._refreshing = True
        try:
            with self._context.db.session() as session:
                devices = DeviceRepository(session).list_all()
            self._all_devices = devices
            self._load_error = False
            self._rebuild_scene(fit=True)
        except Exception:
            logger.exception("Topology refresh failed")
            self._load_error = True
            self.state_view.set_state(
                "error",
                "Не удалось построить карту сети",
                "Проверьте доступ к локальной базе данных. Технические подробности сохранены в журнале.",
                action_text="Повторить",
                icon_name="alert",
            )
            self.stack.setCurrentWidget(self.state_view)
        finally:
            self._refreshing = False

    def _on_filter_changed(self, *_args: object) -> None:
        if not self._loaded:
            return
        self._rebuild_scene(fit=True)

    def _relayout_clicked(self) -> None:
        self._rebuild_scene(fit=True)

    def _selected_category(self) -> str:
        return str(self.category_filter.currentData() or "all")

    def _filtered_devices(self) -> list[Device]:
        category = self._selected_category()
        hide_unavailable = self.hide_unavailable.isChecked()
        return [
            device
            for device in self._all_devices
            if (category == "all" or device.device_type == category)
            and (not hide_unavailable or device.status not in ("offline", "unreachable"))
        ]

    def _rebuild_scene(self, *, fit: bool) -> None:
        devices = self._filtered_devices()
        self.scene.clear()
        self._node_items = {}
        self._edges = []
        self._gateway_key = None
        primary = self._context.network_manager.primary_interface()
        gateway_ip = primary.gateway if primary is not None else None
        if not devices:
            total = len(self._all_devices)
            if total == 0:
                self.count_label.setText("0 устройств")
                self.state_view.set_state(
                    "empty",
                    "Карта сети пока пуста",
                    "После сканирования здесь появится логическая схема: шлюз в центре и "
                    "обнаруженные устройства вокруг него.",
                    action_text="Перейти к сканеру",
                    icon_name="topology",
                )
            else:
                self.count_label.setText(
                    "0 из " + f"{total} {plural_ru(total, 'устройства', 'устройств', 'устройств')}"
                )
                self.state_view.set_state(
                    "empty",
                    "Нет устройств для отображения",
                    "Измените фильтр категории или включите отображение недоступных устройств.",
                    action_text="Сбросить фильтры",
                    icon_name="filter",
                )
            self.stack.setCurrentWidget(self.state_view)
            return

        gateway_device = next((device for device in devices if device.is_gateway), None)
        specs: list[TopologyNodeSpec] = []
        device_by_key: dict[int, Device | None] = {}
        for device in devices:
            label = device.custom_name or device.hostname or device.vendor or device.ip_address
            specs.append(
                TopologyNodeSpec(
                    device_id=device.id,
                    ip_address=device.ip_address,
                    label=label,
                    device_type=device.device_type,
                    status=device.status,
                    is_gateway=device.is_gateway,
                )
            )
            device_by_key[device.id] = device
        if gateway_device is None and gateway_ip:
            specs.append(
                TopologyNodeSpec(
                    device_id=_VIRTUAL_GATEWAY_ID,
                    ip_address=gateway_ip,
                    label="Шлюз сети",
                    device_type=DeviceType.ROUTER.value,
                    status="online",
                    is_gateway=True,
                )
            )
            device_by_key[_VIRTUAL_GATEWAY_ID] = None
        layout = compute_topology_layout(specs)
        self._gateway_key = layout.gateway_device_id

        scene_rect = QRectF(
            -layout.width / 2.0,
            -layout.height / 2.0,
            layout.width,
            layout.height,
        )
        self.scene.setSceneRect(scene_rect)
        for spec in specs:
            catalog_device = device_by_key.get(spec.device_id)
            if catalog_device is not None:
                tooltip = (
                    f"{spec.label}\n{spec.ip_address}\n"
                    f"{TYPE_LABELS.get(spec.device_type, spec.device_type)} · "
                    f"{STATUS_LABELS.get(spec.status, spec.status)}\n"
                    "Двойной клик — открыть в каталоге устройств"
                )
                device_id = catalog_device.id
                icon_name = icon_for_type(catalog_device.device_type)
                is_gateway = catalog_device.is_gateway
            else:
                tooltip = f"Шлюз сети\n{spec.ip_address}\nАдрес шлюза из параметров активного интерфейса"
                device_id = None
                icon_name = "router"
                is_gateway = True
            node = _NodeItem(
                device_id=device_id,
                label=spec.label,
                ip_address=spec.ip_address,
                device_type=spec.device_type,
                status=spec.status,
                icon_name=icon_name,
                tooltip=tooltip,
                is_gateway=is_gateway,
                tokens=self._tokens,
                on_position_changed=self._on_node_moved,
                on_double_clicked=self._on_node_double_clicked,
            )
            pos = layout.positions.get(spec.device_id, (0.0, 0.0))
            node.setPos(pos[0], pos[1])
            self.scene.addItem(node)
            self._node_items[spec.device_id] = node

        gateway_node = self._node_items.get(self._gateway_key) if self._gateway_key is not None else None
        if gateway_node is not None:
            for key, node in self._node_items.items():
                if key == self._gateway_key:
                    continue
                offline = node._status in ("offline", "unreachable")
                edge = _EdgeItem(gateway_node, node, self._tokens, target_offline=offline)
                self.scene.addItem(edge)
                self._edges.append(edge)

        shown = len(devices)
        total = len(self._all_devices)
        count_text = f"{shown} {plural_ru(shown, 'устройство', 'устройства', 'устройств')} на схеме"
        if shown != total:
            count_text += f" из {total}"
        self.count_label.setText(count_text)
        self.stack.setCurrentWidget(self.view)
        if fit:
            QTimer.singleShot(0, self.view.fit_content)

    def _on_node_moved(self, node: _NodeItem) -> None:
        for edge in self._edges:
            if edge._source is node or edge._target is node:
                edge.update_path()

    def _on_node_double_clicked(self, device_id: int | None) -> None:
        if device_id is not None:
            self.navigate.emit("devices", device_id)

    def _on_state_action(self) -> None:
        if self._load_error:
            self.refresh()
        elif not self._all_devices:
            self.navigate.emit("scanner", None)
        else:
            self.category_filter.setCurrentIndex(0)
            self.hide_unavailable.setChecked(False)
            self._rebuild_scene(fit=True)
