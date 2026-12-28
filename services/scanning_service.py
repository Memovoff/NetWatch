"""Сервис фонового сканирования и сохранения результатов."""

from __future__ import annotations

import logging
import socket
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot
from sqlalchemy.orm import Session

from app.config import AppConfig
from app.timeutil import utcnow
from core.device_detector import infer_device_type
from core.event_manager import EventManager
from core.network_manager import NetworkManager
from core.oui_database import OuiDatabase
from core.scanner import NetworkScanner
from core.validators import normalize_mac, sanitize_single_line
from database.connection import Database
from database.models import DeviceEvent
from database.repositories import (
    DeviceRepository,
    DiscoveryObservation,
    ScanSessionRepository,
)
from models.device import DeviceStatus, ScanStatus
from models.network import NetworkInterfaceInfo
from models.scan_result import DiscoveredDevice, DiscoveredHost, ScanRequest

logger = logging.getLogger(__name__)


class ScanBusyError(RuntimeError):
    """Сканирование уже выполняется или конфликтует с другим сетевым действием."""


@dataclass(frozen=True, slots=True)
class PersistedDiscovery:
    events: tuple[DeviceEvent, ...]
    new_device_ids: tuple[int, ...]
    created_count: int


@dataclass(frozen=True, slots=True)
class ScanOutcome:
    session_id: int
    status: str
    network_range: str
    interface_name: str
    scan_mode: str
    started_at: datetime
    finished_at: datetime
    checked_count: int
    total_count: int
    discovered_count: int
    new_count: int
    duration_ms: int
    warnings: tuple[str, ...]
    discovered: tuple[DiscoveredDevice, ...]
    new_device_ids: tuple[int, ...]
    arp_used: bool
    events: tuple[DeviceEvent, ...] = ()

    @property
    def was_cancelled(self) -> bool:
        return self.status == ScanStatus.CANCELLED.value


def enrich_host(
    host: DiscoveredHost,
    *,
    oui: OuiDatabase,
    local_ip: str,
    gateway: str | None,
    local_mac: str | None = None,
) -> DiscoveredDevice:
    is_local = host.ip_address == local_ip
    is_gateway = bool(gateway and host.ip_address == gateway)
    hostname = host.hostname
    mac_address = host.mac_address
    if mac_address is not None:
        try:
            mac_address = normalize_mac(mac_address)
        except ValueError:
            mac_address = None
    if is_local and mac_address is None and local_mac:
        try:
            mac_address = normalize_mac(local_mac)
        except ValueError:
            mac_address = None
    if is_local and not hostname:
        hostname = sanitize_single_line(socket.gethostname(), 255) or None
    if hostname != host.hostname or mac_address != host.mac_address:
        host = replace(host, hostname=hostname, mac_address=mac_address)
    vendor = oui.lookup(mac_address)
    device_type = infer_device_type(
        ip_address=host.ip_address,
        gateway=gateway,
        vendor=vendor,
        hostname=hostname,
        open_ports=host.open_ports,
        is_local=is_local,
    )
    return DiscoveredDevice(
        host=host,
        vendor=vendor,
        device_type=device_type,
        is_local=is_local,
        is_gateway=is_gateway,
    )


def persist_discovery_hosts(
    session: Session,
    devices: Sequence[DiscoveredDevice],
    *,
    interface: NetworkInterfaceInfo,
    targets: Sequence[str],
    session_id: int | None,
    reset_new_flags: bool,
    clear_new_existing: bool,
    mark_missed: bool,
    now: datetime,
) -> PersistedDiscovery:
    """Сохраняет найденные устройства и события в переданной транзакции."""
    repo = DeviceRepository(session)
    repo.set_network_roles(gateway=interface.gateway, local_ip=interface.ipv4)
    if reset_new_flags:
        repo.reset_new_flags()
    events: list[DeviceEvent] = []
    new_ids: list[int] = []
    created_count = 0
    for device in devices:
        observation = DiscoveryObservation(
            ip_address=device.host.ip_address,
            mac_address=device.host.mac_address,
            vendor=device.vendor,
            hostname=device.host.hostname,
            device_type=device.device_type,
            status=DeviceStatus.ONLINE,
            response_time_ms=device.host.response_time_ms,
            check_method=device.host.discovery_method,
            is_gateway=device.is_gateway,
            is_local=device.is_local,
            now=now,
        )
        record = repo.record_discovery(
            observation,
            session_id=session_id,
            clear_new_existing=clear_new_existing,
            increment_detections=True,
        )
        events.extend(record.events)
        if record.created:
            created_count += 1
            new_ids.append(record.device.id)
    if mark_missed:
        discovered_ips = {device.host.ip_address for device in devices}
        missed = [target for target in targets if target not in discovered_ips]
        events.extend(repo.mark_unanswered(missed, now=now, session_id=session_id))
    return PersistedDiscovery(
        events=tuple(events),
        new_device_ids=tuple(new_ids),
        created_count=created_count,
    )


class _ScanWorkerSignals(QObject):
    progress = Signal(object)
    host_found = Signal(object)
    finished = Signal(object)
    failed = Signal(str)


class _ScanWorker(QRunnable):
    def __init__(
        self,
        *,
        config: AppConfig,
        db: Database,
        scanner: NetworkScanner,
        oui: OuiDatabase,
        request: ScanRequest,
        cancel_event: threading.Event,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.signals = _ScanWorkerSignals()
        self._config = config
        self._db = db
        self._scanner = scanner
        self._oui = oui
        self._request = request
        self._cancel = cancel_event

    def _mark_session_failed(self, session_id: int, message: str) -> None:
        try:
            with self._db.session() as session:
                scan_session = ScanSessionRepository(session).get(session_id)
                if scan_session is not None:
                    now = utcnow()
                    scan_session.status = ScanStatus.FAILED.value
                    scan_session.finished_at = now
                    scan_session.duration_ms = int((now - scan_session.started_at).total_seconds() * 1000)
                    scan_session.error_message = message
        except Exception:
            logger.exception("Не удалось сохранить статус ошибки сканирования")

    @Slot()
    def run(self) -> None:
        request = self._request
        started_wall = utcnow()
        try:
            with self._db.session() as session:
                scan_session = ScanSessionRepository(session).create(
                    network_range=request.range_text,
                    interface_name=request.interface.name,
                    scan_mode=request.mode.value,
                    total_count=request.total,
                    started_at=started_wall,
                )
                session_id = scan_session.id
        except Exception:
            logger.exception("Не удалось создать сеанс сканирования")
            self.signals.failed.emit(
                "Не удалось начать сканирование: нет доступа к базе данных. Подробности сохранены в журнале."
            )
            return

        def on_host(host: DiscoveredHost) -> None:
            # Промежуточное событие для живого списка; итоговые данные (MAC из ARP-таблицы,
            # hostname после обратного разрешения) приходят в результате сканирования.
            device = enrich_host(
                host,
                oui=self._oui,
                local_ip=request.local_ip,
                gateway=request.gateway,
                local_mac=request.interface.mac_address,
            )
            self.signals.host_found.emit(device)

        try:
            result = self._scanner.scan(
                request,
                progress_callback=self.signals.progress.emit,
                host_callback=on_host,
                cancel_event=self._cancel,
            )
        except Exception as exc:
            logger.exception("Сканирование завершилось ошибкой")
            self._mark_session_failed(session_id, str(exc)[:500])
            self.signals.failed.emit(
                "Не удалось выполнить сканирование. Технические подробности сохранены в журнале."
            )
            return

        devices = tuple(
            enrich_host(
                host,
                oui=self._oui,
                local_ip=request.local_ip,
                gateway=request.gateway,
                local_mac=request.interface.mac_address,
            )
            for host in result.hosts
        )
        completed = result.status == ScanStatus.COMPLETED.value
        finished_wall = utcnow()
        try:
            with self._db.session() as session:
                summary = persist_discovery_hosts(
                    session,
                    devices,
                    interface=request.interface,
                    targets=request.targets,
                    session_id=session_id,
                    reset_new_flags=completed,
                    clear_new_existing=completed,
                    mark_missed=completed and not self._cancel.is_set(),
                    now=finished_wall,
                )
                sessions = ScanSessionRepository(session)
                stored_session = sessions.get(session_id)
                if stored_session is None:
                    raise RuntimeError("Сеанс сканирования исчез из базы данных")
                stored_session.status = result.status
                stored_session.finished_at = finished_wall
                stored_session.total_count = result.total_count
                stored_session.checked_count = result.checked_count
                stored_session.discovered_count = len(devices)
                stored_session.online_count = len(devices)
                stored_session.new_count = summary.created_count
                stored_session.duration_ms = int(
                    max((finished_wall - result.started_at).total_seconds(), 0.0) * 1000
                )
                stored_session.error_message = None
                duration_ms = stored_session.duration_ms or 0
        except Exception:
            logger.exception("Не удалось сохранить результаты сканирования")
            self._mark_session_failed(session_id, "Ошибка сохранения результатов")
            self.signals.failed.emit(
                "Сканирование выполнено, но результаты не удалось сохранить. Подробности сохранены в журнале."
            )
            return

        outcome = ScanOutcome(
            session_id=session_id,
            status=result.status,
            network_range=result.request.range_text,
            interface_name=result.request.interface.name,
            scan_mode=result.request.mode.value,
            started_at=result.started_at,
            finished_at=finished_wall,
            checked_count=result.checked_count,
            total_count=result.total_count,
            discovered_count=len(devices),
            new_count=summary.created_count,
            duration_ms=duration_ms,
            warnings=result.warnings,
            discovered=devices,
            new_device_ids=summary.new_device_ids,
            arp_used=result.arp_used,
            events=summary.events,
        )
        self.signals.finished.emit(outcome)


class ScanningService(QObject):
    running_changed = Signal(bool)
    progress = Signal(object)
    host_found = Signal(object)
    finished = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        *,
        config: AppConfig,
        db: Database,
        scanner: NetworkScanner,
        network_manager: NetworkManager,
        oui: OuiDatabase,
        events: EventManager,
        monitor_busy_check: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__()
        self._config = config
        self._db = db
        self._scanner = scanner
        self._network_manager = network_manager
        self._oui = oui
        self._events = events
        self._monitor_busy_check = monitor_busy_check or (lambda: False)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._worker: _ScanWorker | None = None
        self._cancel_event: threading.Event | None = None
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    def set_monitor_busy_check(self, checker: Callable[[], bool]) -> None:
        self._monitor_busy_check = checker

    def start(self, request: ScanRequest) -> None:
        if self._running:
            raise ScanBusyError("Сканирование уже выполняется")
        if self._monitor_busy_check():
            raise ScanBusyError(
                "Сейчас выполняется цикл мониторинга. Попробуйте начать сканирование через несколько секунд."
            )
        # Повторная проверка на границе выполнения защищает от некорректного запроса.
        self._network_manager.validate_scan_request(request)
        cancel_event = threading.Event()
        worker = _ScanWorker(
            config=self._config,
            db=self._db,
            scanner=self._scanner,
            oui=self._oui,
            request=request,
            cancel_event=cancel_event,
        )
        worker.signals.progress.connect(self.progress)
        worker.signals.host_found.connect(self.host_found)
        worker.signals.finished.connect(self._on_finished)
        worker.signals.failed.connect(self._on_failed)
        self._worker = worker
        self._cancel_event = cancel_event
        self._running = True
        self.running_changed.emit(True)
        self._events.notify_scan_state(True)
        self._pool.start(worker)

    def cancel(self) -> bool:
        if not self._running or self._cancel_event is None:
            return False
        self._cancel_event.set()
        return True

    @Slot(object)
    def _on_finished(self, outcome: ScanOutcome) -> None:
        self._worker = None
        self._cancel_event = None
        self._running = False
        self.running_changed.emit(False)
        self._events.notify_scan_state(False)
        if outcome.events:
            self._events.publish_device_events(outcome.events)
        self._events.notify_history_changed()
        self.finished.emit(outcome)

    @Slot(str)
    def _on_failed(self, message: str) -> None:
        self._worker = None
        self._cancel_event = None
        self._running = False
        self.running_changed.emit(False)
        self._events.notify_scan_state(False)
        self._events.notify_history_changed()
        self.failed.emit(message)

    def shutdown(self, timeout_ms: int = 5000) -> bool:
        if self._cancel_event is not None:
            self._cancel_event.set()
        return bool(self._pool.waitForDone(timeout_ms))


__all__ = [
    "PersistedDiscovery",
    "ScanBusyError",
    "ScanOutcome",
    "ScanningService",
    "enrich_host",
    "persist_discovery_hosts",
]
