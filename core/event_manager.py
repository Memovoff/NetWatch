"""Централизованные уведомления UI об изменениях данных."""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QObject, Signal


class EventManager(QObject):
    device_event = Signal(object)
    devices_changed = Signal()
    history_changed = Signal()
    diagnostics_changed = Signal()
    scan_state_changed = Signal(bool)
    monitoring_state_changed = Signal(bool)
    monitoring_cycle_finished = Signal(object)
    preferences_changed = Signal(object)

    def publish_device_events(self, events: Iterable[object]) -> None:
        published = list(events)
        for event in published:
            self.device_event.emit(event)
        if published:
            self.devices_changed.emit()
            self.history_changed.emit()

    def notify_devices_changed(self, *, history: bool = False) -> None:
        self.devices_changed.emit()
        if history:
            self.history_changed.emit()

    def notify_history_changed(self) -> None:
        self.history_changed.emit()

    def notify_diagnostics_changed(self) -> None:
        self.diagnostics_changed.emit()
        self.history_changed.emit()

    def notify_scan_state(self, running: bool) -> None:
        self.scan_state_changed.emit(running)

    def notify_monitoring_state(self, enabled: bool) -> None:
        self.monitoring_state_changed.emit(enabled)
