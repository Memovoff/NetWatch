"""График изменения количества активных устройств (PyQtGraph)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime

import pyqtgraph as pg
from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QSizePolicy, QStackedWidget, QVBoxLayout, QWidget

from ui.components.state_view import StateView
from ui.styles.colors import qcolor
from ui.styles.tokens import LIGHT_TOKENS, ThemeTokens


class _TimeAxis(pg.AxisItem):  # type: ignore[misc]
    def __init__(self) -> None:
        super().__init__(orientation="bottom")
        self._span_seconds = 3600.0

    def set_span(self, span_seconds: float) -> None:
        self._span_seconds = max(span_seconds, 1.0)

    def tickStrings(self, values: list[float], scale: float, spacing: float) -> list[str]:
        labels: list[str] = []
        for value in values:
            try:
                local = datetime.fromtimestamp(value, tz=UTC).astimezone()
            except (OverflowError, OSError, ValueError):
                labels.append("")
                continue
            if self._span_seconds > 72 * 3600:
                labels.append(local.strftime("%d.%m"))
            elif self._span_seconds > 18 * 3600:
                labels.append(local.strftime("%d.%m %H:%M"))
            else:
                labels.append(local.strftime("%H:%M"))
        return labels


class ActiveDevicesChart(QWidget):
    def __init__(self, tokens: ThemeTokens = LIGHT_TOKENS, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._points: list[tuple[datetime, int]] = []
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._stack = QStackedWidget(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._stack)

        self._time_axis = _TimeAxis()
        self.plot_widget = pg.PlotWidget(axisItems={"bottom": self._time_axis})
        self.plot_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.plot_widget.setMinimumHeight(200)
        self.plot_widget.setMenuEnabled(False)
        self.plot_widget.hideButtons()
        plot_item = self.plot_widget.getPlotItem()
        plot_item.setMouseEnabled(x=False, y=False)
        plot_item.hideAxis("top")
        plot_item.hideAxis("right")
        plot_item.setContentsMargins(2, 6, 6, 2)
        self._plot_item = plot_item
        self._curve: pg.PlotDataItem | None = None

        self.empty_view = StateView(self)
        self.empty_view.set_state(
            "empty",
            "Недостаточно данных для графика",
            "Завершите сканирование сети — здесь появится динамика количества активных устройств по сеансам.",
            icon_name="diagnostics",
        )
        self._stack.addWidget(self.plot_widget)
        self._stack.addWidget(self.empty_view)
        self._apply_tokens()

    def sizeHint(self) -> QSize:
        return QSize(620, 240)

    def minimumSizeHint(self) -> QSize:
        return QSize(320, 200)

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.empty_view.set_tokens(tokens)
        self._apply_tokens()

    def set_data(self, points: Sequence[tuple[datetime, int]]) -> None:
        self._points = list(points)
        if not self._points:
            self._stack.setCurrentWidget(self.empty_view)
            if self._curve is not None:
                self._curve.setData([], [])
            return
        self._stack.setCurrentWidget(self.plot_widget)
        xs: list[float] = []
        ys: list[float] = []
        for moment, count in self._points:
            aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
            xs.append(aware.timestamp())
            ys.append(float(max(count, 0)))
        span = max(max(xs) - min(xs), 1800.0)
        self._time_axis.set_span(span)
        if len(xs) == 1:
            self._plot_item.setXRange(xs[0] - 1800.0, xs[0] + 1800.0, padding=0.0)
        else:
            padding = span * 0.05
            self._plot_item.setXRange(min(xs) - padding, max(xs) + padding, padding=0.0)
        top = max(2, math.ceil(max(ys)) + 1)
        self._plot_item.setYRange(0.0, float(top), padding=0.02)
        step = 1 if top <= 6 else max(1, math.ceil(top / 5))
        ticks = [(value, str(value)) for value in range(0, top + 1, step)]
        if ticks[-1][0] != top:
            ticks.append((top, str(top)))
        self._plot_item.getAxis("left").setTicks([ticks])
        self._update_curve(xs, ys)

    def _update_curve(self, xs: list[float], ys: list[float]) -> None:
        tokens = self._tokens
        accent = qcolor(tokens.accent)
        fill = QColor(accent)
        fill.setAlpha(20 if not tokens.is_dark else 32)
        pen = pg.mkPen(accent, width=2.2)
        symbol_pen = pg.mkPen(tokens.surface, width=1.5)
        symbol_brush = pg.mkBrush(accent)
        if self._curve is None:
            self._curve = self._plot_item.plot(
                xs,
                ys,
                pen=pen,
                fillLevel=0.0,
                brush=fill,
                symbol="o",
                symbolSize=7,
                symbolPen=symbol_pen,
                symbolBrush=symbol_brush,
                connect="finite",
            )
        else:
            self._curve.setPen(pen)
            self._curve.setBrush(fill)
            self._curve.setSymbolPen(symbol_pen)
            self._curve.setSymbolBrush(symbol_brush)
            self._curve.setData(xs, ys)

    def _apply_tokens(self) -> None:
        tokens = self._tokens
        axis_pen = pg.mkPen(tokens.chart_axis, width=1)
        text_pen = pg.mkPen(tokens.text_secondary)
        font = QFont()
        font.setPixelSize(11)
        for name in ("left", "bottom"):
            axis = self._plot_item.getAxis(name)
            axis.setPen(axis_pen)
            axis.setTextPen(text_pen)
            axis.setTickFont(font)
            axis.setStyle(tickLength=-4, tickTextOffset=8, autoExpandTextSpace=True)
            axis.setTextPen(text_pen)
            axis.setLabel(None)
        self._plot_item.showGrid(x=False, y=True, alpha=0.14 if not tokens.is_dark else 0.10)
        self.plot_widget.setBackground(tokens.surface)
        if self._curve is not None and self._points:
            xs = [
                point[0].replace(tzinfo=UTC).timestamp() if point[0].tzinfo is None else point[0].timestamp()
                for point in self._points
            ]
            ys = [float(max(point[1], 0)) for point in self._points]
            self._update_curve(xs, ys)
