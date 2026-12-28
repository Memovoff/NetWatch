"""Фоновое выполнение диагностических проверок и сохранение их результатов."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from app.config import AppConfig
from app.constants import (
    DEFAULT_DNS_CHECK_DOMAIN,
    DIAGNOSTIC_TCP_PORTS,
    TCP_SERVICE_NAMES,
)
from app.timeutil import utcnow
from core.event_manager import EventManager
from core.network_diagnostics import DiagnosticResult, NetworkDiagnostics
from core.probes import (
    ReverseDnsResolver,
    TcpConnectProbe,
    tcp_connections_are_intercepted,
)
from core.validators import (
    normalize_domain,
    validate_ipv4,
    validate_port,
    validate_tcp_target,
)
from database.connection import Database
from database.models import DeviceEvent
from database.repositories import DeviceRepository, DiagnosticRepository
from models.device import DiagnosticCheckType, DiagnosticStatus
from models.scan_result import ProbeResult, TcpOutcome

logger = logging.getLogger(__name__)


class DiagnosticsBusyError(RuntimeError):
    """Диагностическая операция уже выполняется."""


@dataclass(frozen=True, slots=True)
class DiagnosticBatchOutcome:
    group_id: str
    results: tuple[DiagnosticResult, ...]


@dataclass(frozen=True, slots=True)
class OpenService:
    port: int
    name: str


@dataclass(frozen=True, slots=True)
class DeviceDiagnosticsOutcome:
    device_id: int
    checked_at: datetime
    ping: ProbeResult
    tcp_reachable: bool
    reachable: bool
    response_time_ms: float | None
    check_method: str
    open_services: tuple[OpenService, ...]
    reverse_hostname: str | None
    tcp_intercepted: bool = False
    events: tuple[DeviceEvent, ...] = ()


class _ChecksWorkerSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)


class _ChecksWorker(QRunnable):
    def __init__(
        self,
        *,
        db: Database,
        tasks: Sequence[Callable[[], DiagnosticResult]],
        group_id: str,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.signals = _ChecksWorkerSignals()
        self._db = db
        self._tasks = list(tasks)
        self._group_id = group_id

    @Slot()
    def run(self) -> None:
        try:
            results = tuple(task() for task in self._tasks)
            with self._db.session() as session:
                DiagnosticRepository(session).add_many(self._group_id, results, utcnow())
        except Exception:
            logger.exception("Diagnostics batch failed")
            self.signals.failed.emit(
                "Не удалось выполнить диагностическую проверку. Подробности сохранены в журнале."
            )
            return
        self.signals.finished.emit(DiagnosticBatchOutcome(group_id=self._group_id, results=results))


class _DeviceWorkerSignals(QObject):
    finished = Signal(object)
    failed = Signal(int, str)


class _DeviceDiagnosisWorker(QRunnable):
    def __init__(
        self,
        *,
        config: AppConfig,
        db: Database,
        diagnostics: NetworkDiagnostics,
        device_id: int,
        ip_address: str,
        reverse_resolver: ReverseDnsResolver,
        tcp_probe: TcpConnectProbe,
        proxy_detector: Callable[[], bool],
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.signals = _DeviceWorkerSignals()
        self._config = config
        self._db = db
        self._diagnostics = diagnostics
        self._device_id = device_id
        self._ip = ip_address
        self._reverse = reverse_resolver
        self._tcp_probe = tcp_probe
        self._proxy_detector = proxy_detector

    @Slot()
    def run(self) -> None:
        try:
            ping_started = time.perf_counter()
            ping_probe = self._diagnostics.probe_host(self._ip)
            ping_duration = max(1, round((time.perf_counter() - ping_started) * 1000))
            ping_result = self._diagnostics.host_result_from_probe(self._ip, ping_probe, ping_duration)
            reverse_name = self._reverse.lookup(self._ip, timeout=0.8)
            tcp_intercepted = self._proxy_detector()
            if tcp_intercepted:
                tcp_outcome = TcpOutcome(False, (), None)
            else:
                tcp_outcome = self._tcp_probe.probe_ports(
                    self._ip, DIAGNOSTIC_TCP_PORTS, self._config.scan_tcp_timeout
                )
            open_services = tuple(
                OpenService(port=port, name=TCP_SERVICE_NAMES.get(port, f"TCP/{port}"))
                for port in tcp_outcome.open_ports
            )
            tcp_reachable = tcp_outcome.reachable and not tcp_intercepted
            reachable = ping_probe.reachable or tcp_reachable
            response_time = (
                ping_probe.response_time_ms
                if ping_probe.reachable
                else (tcp_outcome.response_time_ms if tcp_reachable else None)
            )
            method = "icmp" if ping_probe.reachable else ("tcp" if tcp_reachable else "icmp")
            checked_at = utcnow()
            saved_results: list[DiagnosticResult] = [ping_result]
            for service in open_services:
                saved_results.append(
                    DiagnosticResult(
                        check_type=DiagnosticCheckType.TCP_CONNECT.value,
                        target=f"{self._ip}:{service.port}",
                        status=DiagnosticStatus.SUCCESS.value,
                        duration_ms=ping_result.duration_ms,
                        summary=f"TCP-порт {service.port} открыт · {service.name}",
                        explanation="Порт принял TCP-соединение при диагностике устройства.",
                        possible_cause=None,
                    )
                )
            events: tuple[DeviceEvent, ...] = ()
            with self._db.session() as session:
                repo = DeviceRepository(session)
                applied = repo.apply_check_result(
                    self._device_id,
                    reachable=reachable,
                    response_time_ms=response_time,
                    check_method=method,
                    now=checked_at,
                    failure_threshold=self._config.monitor_failure_threshold,
                )
                if applied is not None:
                    events = applied.events
                if reverse_name:
                    repo.set_hostname_if_missing(self._device_id, reverse_name, checked_at)
                DiagnosticRepository(session).add_many(str(uuid.uuid4()), saved_results, checked_at)
        except Exception:
            logger.exception("Device diagnostics failed")
            self.signals.failed.emit(
                self._device_id,
                "Не удалось выполнить диагностику устройства. Подробности сохранены в журнале.",
            )
            return
        self.signals.finished.emit(
            DeviceDiagnosticsOutcome(
                device_id=self._device_id,
                checked_at=checked_at,
                ping=ping_probe,
                tcp_reachable=tcp_reachable,
                reachable=reachable,
                response_time_ms=response_time,
                check_method=method,
                open_services=open_services,
                reverse_hostname=reverse_name,
                tcp_intercepted=tcp_intercepted,
                events=events,
            )
        )


class DiagnosticsService(QObject):
    busy_changed = Signal(bool)
    checks_finished = Signal(object)
    checks_failed = Signal(str)
    device_finished = Signal(object)
    device_failed = Signal(int, str)

    def __init__(
        self,
        *,
        config: AppConfig,
        db: Database,
        diagnostics: NetworkDiagnostics,
        events: EventManager,
        reverse_resolver: ReverseDnsResolver | None = None,
        tcp_probe: TcpConnectProbe | None = None,
        proxy_detector: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__()
        self._config = config
        self._db = db
        self._diagnostics = diagnostics
        self._events = events
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._busy = False
        self._worker: QRunnable | None = None
        self._reverse = reverse_resolver or ReverseDnsResolver()
        self._tcp_probe = tcp_probe or TcpConnectProbe(config.scan_tcp_timeout)
        self._proxy_detector = proxy_detector or tcp_connections_are_intercepted

    @property
    def is_busy(self) -> bool:
        return self._busy

    def _ensure_free(self) -> None:
        if self._busy:
            raise DiagnosticsBusyError("Дождитесь завершения текущей диагностической проверки")

    def _start_checks(self, tasks: Sequence[Callable[[], DiagnosticResult]]) -> None:
        self._ensure_free()
        group_id = str(uuid.uuid4())
        worker = _ChecksWorker(db=self._db, tasks=tasks, group_id=group_id)
        worker.signals.finished.connect(self._on_checks_finished)
        worker.signals.failed.connect(self._on_checks_failed)
        self._worker = worker
        self._busy = True
        self.busy_changed.emit(True)
        self._pool.start(worker)

    def check_gateway(self, gateway: str | None) -> None:
        if gateway:
            validate_ipv4(gateway)
        self._start_checks([lambda: self._diagnostics.check_gateway(gateway)])

    def check_host(self, ip_address: str) -> None:
        ip = validate_ipv4(ip_address)
        self._start_checks([lambda: self._diagnostics.check_host(ip)])

    def check_dns_servers(self, servers: Sequence[str]) -> None:
        normalized = tuple(validate_ipv4(server) for server in servers if server.strip())
        self._start_checks([lambda: self._diagnostics.check_dns_servers(normalized)])

    def resolve_domain(self, domain: str) -> None:
        normalized = normalize_domain(domain)
        self._start_checks([lambda: self._diagnostics.resolve_domain(normalized)])

    def check_tcp(self, host: str, port: int | str) -> None:
        validate_tcp_target(host)
        cleaned_port = validate_port(port)
        stripped_host = host.strip()
        self._start_checks([lambda: self._diagnostics.check_tcp(stripped_host, cleaned_port)])

    def run_all(self, gateway: str | None, dns_servers: Sequence[str]) -> None:
        if gateway:
            validate_ipv4(gateway)
        normalized_servers = tuple(validate_ipv4(server) for server in dns_servers if server.strip())
        domain = DEFAULT_DNS_CHECK_DOMAIN
        self._start_checks(
            [
                lambda: self._diagnostics.check_gateway(gateway),
                lambda: self._diagnostics.check_dns_servers(normalized_servers),
                lambda: self._diagnostics.resolve_domain(domain),
            ]
        )

    def diagnose_device(self, device_id: int, ip_address: str) -> None:
        self._ensure_free()
        ip = validate_ipv4(ip_address)
        worker = _DeviceDiagnosisWorker(
            config=self._config,
            db=self._db,
            diagnostics=self._diagnostics,
            device_id=device_id,
            ip_address=ip,
            reverse_resolver=self._reverse,
            tcp_probe=self._tcp_probe,
            proxy_detector=self._proxy_detector,
        )
        worker.signals.finished.connect(self._on_device_finished)
        worker.signals.failed.connect(self._on_device_failed)
        self._worker = worker
        self._busy = True
        self.busy_changed.emit(True)
        self._pool.start(worker)

    def _finish_busy(self) -> None:
        self._worker = None
        self._busy = False
        self.busy_changed.emit(False)

    @Slot(object)
    def _on_checks_finished(self, batch: DiagnosticBatchOutcome) -> None:
        self._finish_busy()
        self._events.notify_diagnostics_changed()
        self.checks_finished.emit(batch)

    @Slot(str)
    def _on_checks_failed(self, message: str) -> None:
        self._finish_busy()
        self.checks_failed.emit(message)

    @Slot(object)
    def _on_device_finished(self, outcome: DeviceDiagnosticsOutcome) -> None:
        self._finish_busy()
        self._events.notify_diagnostics_changed()
        if outcome.events:
            self._events.publish_device_events(outcome.events)
        else:
            self._events.notify_devices_changed()
        self.device_finished.emit(outcome)

    @Slot(int, str)
    def _on_device_failed(self, device_id: int, message: str) -> None:
        self._finish_busy()
        self.device_failed.emit(device_id, message)

    def shutdown(self, timeout_ms: int = 15000) -> bool:
        # Последовательный пакет проверок ограничен тайм-аутами (DNS 3 с, TCP 2 с на сервер,
        # разрешение домена 3 с), поэтому ждём дольше, чтобы не освободить БД под работающим воркером.
        return bool(self._pool.waitForDone(timeout_ms))


__all__ = [
    "DeviceDiagnosticsOutcome",
    "DiagnosticBatchOutcome",
    "DiagnosticsBusyError",
    "DiagnosticsService",
    "OpenService",
]
