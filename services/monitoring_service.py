"""Периодический мониторинг доступности и автообнаружение новых устройств."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal, Slot

from app.config import AppConfig
from app.constants import (
    MONITOR_DISCOVERY_HOST_LIMIT,
    MONITOR_DISCOVERY_PERIOD_SECONDS,
    MONITOR_INTERVAL_CHOICES,
    MONITOR_TCP_PORTS,
    TCP_MONITOR_TIMEOUT,
)
from app.timeutil import utcnow
from core.event_manager import EventManager
from core.network_manager import NetworkManager
from core.oui_database import OuiDatabase
from core.probes import SystemPingProbe, TcpConnectProbe, tcp_connections_are_intercepted
from core.scanner import NetworkScanner
from database.connection import Database
from database.models import DeviceEvent
from database.repositories import (
    DeviceRepository,
    ScanSessionRepository,
)
from models.device import DeviceStatus, ScanMode, ScanStatus
from models.network import RangeValidationError
from models.scan_result import ProbeResult, TcpOutcome
from services.scanning_service import enrich_host, persist_discovery_hosts

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MonitorCycleOutcome:
    started_at: datetime
    finished_at: datetime
    duration_ms: int
    checked_count: int
    online_count: int
    unreachable_count: int
    offline_count: int
    new_count: int
    performed_discovery: bool
    warnings: tuple[str, ...]
    events: tuple[DeviceEvent, ...] = ()


def _check_one_host(
    ip_address: str,
    ping_probe: SystemPingProbe,
    tcp_probe: TcpConnectProbe,
    ping_timeout: float,
    cancel_event: threading.Event,
    allow_tcp: bool = True,
) -> tuple[bool, float | None, str] | None:
    if cancel_event.is_set():
        return None
    try:
        ping_result: ProbeResult = ping_probe.probe(ip_address, ping_timeout, cancel_event)
    except Exception as exc:  # граница обработки ответа зонда
        logger.debug("Monitoring ping failed for %s: %s", ip_address, exc)
        ping_result = ProbeResult(False, None, "icmp")
    if ping_result.reachable:
        return True, ping_result.response_time_ms, "icmp"
    if cancel_event.is_set():
        return None
    if not allow_tcp:
        return False, None, "icmp"
    try:
        tcp_result: TcpOutcome = tcp_probe.probe_ports(
            ip_address, MONITOR_TCP_PORTS, TCP_MONITOR_TIMEOUT, cancel_event
        )
    except Exception as exc:  # граница обработки ответа зонда
        logger.debug("Monitoring TCP probe failed for %s: %s", ip_address, exc)
        tcp_result = TcpOutcome(False, (), None)
    if tcp_result.reachable:
        return True, tcp_result.response_time_ms, "tcp"
    return False, None, "icmp+tcp"


def run_monitor_cycle(
    *,
    config: AppConfig,
    db: Database,
    scanner: NetworkScanner,
    oui: OuiDatabase,
    network_manager: NetworkManager,
    ping_probe: SystemPingProbe,
    tcp_probe: TcpConnectProbe,
    cancel_event: threading.Event,
    discovery_due: bool,
    tcp_intercepted_check: Callable[[], bool] | None = None,
) -> MonitorCycleOutcome:
    started_wall = utcnow()
    started = time.perf_counter()
    warnings: list[str] = []
    events: list[DeviceEvent] = []
    detector = tcp_intercepted_check or tcp_connections_are_intercepted
    try:
        tcp_intercepted = bool(detector())
    except Exception as exc:  # детектор прокси не должен срывать цикл мониторинга
        logger.debug("TCP interception check failed: %s", exc)
        tcp_intercepted = False
    allow_tcp = not tcp_intercepted
    if tcp_intercepted:
        warnings.append(
            "TCP-проверки отключены: обнаружен прозрачный прокси/VPN, который принимает "
            "соединения к произвольным адресам и делает TCP-результаты недостоверными."
        )

    with db.session() as session:
        snapshot = [
            (device.id, device.ip_address)
            for device in DeviceRepository(session).list_all()
            if not cancel_event.is_set()
        ]

    check_results: dict[int, tuple[bool, float | None, str]] = {}
    if snapshot and not cancel_event.is_set():
        workers = max(1, min(config.monitor_workers, len(snapshot)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="netwatch-monitor") as executor:
            futures = {
                executor.submit(
                    _check_one_host,
                    ip,
                    ping_probe,
                    tcp_probe,
                    config.scan_ping_timeout,
                    cancel_event,
                    allow_tcp,
                ): device_id
                for device_id, ip in snapshot
            }
            for future in as_completed(futures):
                if cancel_event.is_set():
                    continue
                device_id = futures[future]
                try:
                    result = future.result()
                except Exception as exc:  # граница обработки ответа зонда
                    logger.debug("Monitoring worker failure: %s", exc)
                    continue
                if result is not None:
                    check_results[device_id] = result

    counts = {DeviceStatus.ONLINE.value: 0, DeviceStatus.UNREACHABLE.value: 0, DeviceStatus.OFFLINE.value: 0}
    if check_results:
        checked_at = utcnow()
        with db.session() as session:
            repo = DeviceRepository(session)
            for device_id, (reachable, rtt, method) in check_results.items():
                applied = repo.apply_check_result(
                    device_id,
                    reachable=reachable,
                    response_time_ms=rtt,
                    check_method=method,
                    now=checked_at,
                    failure_threshold=config.monitor_failure_threshold,
                )
                if applied is None:
                    continue
                counts[applied.device.status] = counts.get(applied.device.status, 0) + 1
                events.extend(applied.events)

    performed_discovery = False
    new_count = 0
    if discovery_due and not cancel_event.is_set():
        try:
            with db.session() as session:
                latest = ScanSessionRepository(session).latest_completed()
                discovery_source = (
                    (latest.network_range, latest.interface_name) if latest is not None else None
                )
            if discovery_source is None:
                warnings.append("Автообнаружение пропущено: ещё не было завершённых сканирований.")
            else:
                range_text, interface_name = discovery_source
                limit = min(MONITOR_DISCOVERY_HOST_LIMIT, config.scan_max_hosts)
                try:
                    spec = network_manager.parse_range(range_text, mode=ScanMode.EXTENDED, max_hosts=limit)
                except RangeValidationError as exc:
                    warnings.append(
                        "Автообнаружение пропущено: диапазон последнего сканирования "
                        f"не подходит для периодической проверки ({exc})."
                    )
                else:
                    interface = network_manager.find_interface(interface_name, force=True)
                    if interface is None or not interface.is_up:
                        warnings.append(
                            f"Автообнаружение пропущено: интерфейс «{interface_name}» недоступен."
                        )
                    else:
                        local_only = all(interface.contains(ip) for ip in spec.targets)
                        mode = ScanMode.FAST if local_only else ScanMode.EXTENDED
                        try:
                            request = network_manager.build_scan_request(
                                interface, range_text, mode, max_hosts=limit
                            )
                        except RangeValidationError as exc:
                            warnings.append(f"Автообнаружение пропущено: {exc}")
                        else:
                            scan_result = scanner.scan(request, cancel_event=cancel_event)
                            if cancel_event.is_set() or scan_result.status != ScanStatus.COMPLETED.value:
                                warnings.append("Автообнаружение прервано.")
                            else:
                                devices = tuple(
                                    enrich_host(
                                        host,
                                        oui=oui,
                                        local_ip=request.local_ip,
                                        gateway=request.gateway,
                                        local_mac=request.interface.mac_address,
                                    )
                                    for host in scan_result.hosts
                                )
                                persisted_at = utcnow()
                                with db.session() as session:
                                    persisted = persist_discovery_hosts(
                                        session,
                                        devices,
                                        interface=request.interface,
                                        targets=request.targets,
                                        session_id=None,
                                        reset_new_flags=False,
                                        clear_new_existing=False,
                                        mark_missed=False,
                                        now=persisted_at,
                                    )
                                events.extend(persisted.events)
                                new_count = persisted.created_count
                                performed_discovery = True
        except Exception as exc:  # автообнаружение не должно отменять результаты проверок
            logger.exception("Automatic discovery cycle failed")
            warnings.append(f"Автообнаружение не выполнено: {exc.__class__.__name__}.")

    finished_wall = utcnow()
    return MonitorCycleOutcome(
        started_at=started_wall,
        finished_at=finished_wall,
        duration_ms=int(max(time.perf_counter() - started, 0.0) * 1000),
        checked_count=sum(counts.values()),
        online_count=counts[DeviceStatus.ONLINE.value],
        unreachable_count=counts[DeviceStatus.UNREACHABLE.value],
        offline_count=counts[DeviceStatus.OFFLINE.value],
        new_count=new_count,
        performed_discovery=performed_discovery,
        warnings=tuple(warnings),
        events=tuple(events),
    )


class _MonitorWorkerSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)


class _MonitorWorker(QRunnable):
    def __init__(
        self,
        *,
        config: AppConfig,
        db: Database,
        scanner: NetworkScanner,
        oui: OuiDatabase,
        network_manager: NetworkManager,
        ping_probe: SystemPingProbe,
        tcp_probe: TcpConnectProbe,
        cancel_event: threading.Event,
        discovery_due: bool,
        tcp_intercepted_check: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.signals = _MonitorWorkerSignals()
        self._config = config
        self._db = db
        self._scanner = scanner
        self._oui = oui
        self._network_manager = network_manager
        self._ping_probe = ping_probe
        self._tcp_probe = tcp_probe
        self._cancel = cancel_event
        self._discovery_due = discovery_due
        self._tcp_intercepted_check = tcp_intercepted_check

    @Slot()
    def run(self) -> None:
        try:
            outcome = run_monitor_cycle(
                config=self._config,
                db=self._db,
                scanner=self._scanner,
                oui=self._oui,
                network_manager=self._network_manager,
                ping_probe=self._ping_probe,
                tcp_probe=self._tcp_probe,
                cancel_event=self._cancel,
                discovery_due=self._discovery_due,
                tcp_intercepted_check=self._tcp_intercepted_check,
            )
        except Exception:
            logger.exception("Monitoring cycle failed")
            self.signals.failed.emit(
                "Не удалось выполнить цикл мониторинга. Технические подробности сохранены в журнале."
            )
            return
        self.signals.finished.emit(outcome)


class MonitoringService(QObject):
    enabled_changed = Signal(bool)
    busy_changed = Signal(bool)
    cycle_finished = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        *,
        config: AppConfig,
        db: Database,
        scanner: NetworkScanner,
        oui: OuiDatabase,
        network_manager: NetworkManager,
        events: EventManager,
        scan_busy_check: Callable[[], bool] | None = None,
        ping_probe: SystemPingProbe | None = None,
        tcp_probe: TcpConnectProbe | None = None,
        tcp_intercepted_check: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__()
        self._config = config
        self._db = db
        self._scanner = scanner
        self._oui = oui
        self._network_manager = network_manager
        self._events = events
        self._scan_busy_check = scan_busy_check
        self._ping_probe = ping_probe or SystemPingProbe(config.scan_ping_timeout)
        self._tcp_probe = tcp_probe or TcpConnectProbe(TCP_MONITOR_TIMEOUT)
        self._tcp_intercepted_check = tcp_intercepted_check or tcp_connections_are_intercepted
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_timeout)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._enabled = False
        self._interval_seconds = 30
        self._discover_new = True
        self._first_tick = True
        self._busy = False
        self._worker: _MonitorWorker | None = None
        self._cancel_event: threading.Event | None = None
        self._last_discovery_at = time.monotonic()

    @property
    def is_enabled(self) -> bool:
        return self._enabled

    @property
    def is_busy(self) -> bool:
        return self._busy

    @property
    def interval_seconds(self) -> int:
        return self._interval_seconds

    def _scan_is_running(self) -> bool:
        checker = self._scan_busy_check
        if callable(checker):
            return bool(checker())
        return False

    def configure(self, *, enabled: bool, interval_seconds: int, discover_new: bool) -> None:
        if interval_seconds not in MONITOR_INTERVAL_CHOICES:
            raise ValueError("Недопустимый интервал мониторинга")
        previous_enabled = self._enabled
        self._interval_seconds = int(interval_seconds)
        self._discover_new = bool(discover_new)
        self._enabled = bool(enabled)
        if self._enabled:
            if not self._timer.isActive() or previous_enabled != self._enabled:
                self._first_tick = True
                self._timer.start(700)
            else:
                self._timer.setInterval(self._interval_seconds * 1000)
        else:
            self._timer.stop()
            if self._cancel_event is not None:
                self._cancel_event.set()
        if previous_enabled != self._enabled:
            self.enabled_changed.emit(self._enabled)
            self._events.notify_monitoring_state(self._enabled)

    def request_cycle_now(self) -> None:
        if self._enabled:
            self._on_timeout()

    @Slot()
    def _on_timeout(self) -> None:
        if not self._enabled or self._busy:
            return
        if self._first_tick:
            self._first_tick = False
            self._timer.setInterval(self._interval_seconds * 1000)
        if self._scan_is_running():
            return
        discovery_due = (
            self._discover_new
            and time.monotonic() - self._last_discovery_at >= MONITOR_DISCOVERY_PERIOD_SECONDS
        )
        cancel_event = threading.Event()
        worker = _MonitorWorker(
            config=self._config,
            db=self._db,
            scanner=self._scanner,
            oui=self._oui,
            network_manager=self._network_manager,
            ping_probe=self._ping_probe,
            tcp_probe=self._tcp_probe,
            cancel_event=cancel_event,
            discovery_due=discovery_due,
            tcp_intercepted_check=self._tcp_intercepted_check,
        )
        worker.signals.finished.connect(self._on_worker_finished)
        worker.signals.failed.connect(self._on_worker_failed)
        self._worker = worker
        self._cancel_event = cancel_event
        self._busy = True
        self.busy_changed.emit(True)
        self._pool.start(worker)

    @Slot(object)
    def _on_worker_finished(self, outcome: MonitorCycleOutcome) -> None:
        self._worker = None
        self._cancel_event = None
        self._busy = False
        self.busy_changed.emit(False)
        if outcome.performed_discovery:
            self._last_discovery_at = time.monotonic()
        if outcome.events:
            self._events.publish_device_events(outcome.events)
        self.cycle_finished.emit(outcome)

    @Slot(str)
    def _on_worker_failed(self, message: str) -> None:
        self._worker = None
        self._cancel_event = None
        self._busy = False
        self.busy_changed.emit(False)
        self.failed.emit(message)

    def shutdown(self, timeout_ms: int = 5000) -> bool:
        self._enabled = False
        self._timer.stop()
        if self._cancel_event is not None:
            self._cancel_event.set()
        return bool(self._pool.waitForDone(timeout_ms))


__all__ = ["MonitorCycleOutcome", "MonitoringService", "run_monitor_cycle"]
