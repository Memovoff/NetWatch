"""Оркестрация безопасного сканирования: ARP, ICMP, ограниченный TCP, имена и MAC."""

from __future__ import annotations

import ipaddress
import logging
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from datetime import datetime
from typing import Protocol

from app.config import AppConfig
from app.constants import SCAN_TCP_PORTS
from app.timeutil import utcnow
from core.probes import (
    ArpUnavailableError,
    ReverseDnsResolver,
    ScapyArpProbe,
    SystemArpTableReader,
    SystemPingProbe,
    TcpConnectProbe,
    WindowsSendArpProbe,
    tcp_connections_are_intercepted,
)
from core.validators import normalize_mac, sanitize_single_line
from models.device import ScanMode, ScanStatus
from models.scan_result import (
    ArpAnswer,
    DiscoveredHost,
    ProbeResult,
    ScanPhase,
    ScanProgress,
    ScanRequest,
    ScanResult,
    TcpOutcome,
)

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[ScanProgress], None]
HostCallback = Callable[[DiscoveredHost], None]

_PHASE_LABELS: dict[ScanPhase, str] = {
    ScanPhase.PREPARING: "Подготовка",
    ScanPhase.ARP: "ARP-опрос",
    ScanPhase.ICMP: "ICMP-проверка",
    ScanPhase.TCP: "TCP-проверки",
    ScanPhase.HOSTNAMES: "Определение имён устройств",
    ScanPhase.DONE: "Завершено",
}
_MAX_HOSTNAME_LOOKUPS = 64
_MAX_ARP_CANDIDATES = 48


class ArpProbeLike(Protocol):
    def probe(
        self,
        interface_name: str,
        targets: Sequence[str],
        timeout: float,
        cancel_event: threading.Event | None = None,
    ) -> list[ArpAnswer]: ...


class PingProbeLike(Protocol):
    def probe(
        self,
        ip_address: str,
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ProbeResult: ...


class TcpProbeLike(Protocol):
    def probe_ports(
        self,
        ip_address: str,
        ports: Sequence[int],
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> TcpOutcome: ...


class ArpTableReaderLike(Protocol):
    def read(self) -> dict[str, str]: ...


class HostnameResolverLike(Protocol):
    def lookup(self, ip_address: str, timeout: float = 0.8) -> str | None: ...


class NetworkScanner:
    def __init__(
        self,
        config: AppConfig,
        *,
        arp_probe: ArpProbeLike | None = None,
        ping_probe: PingProbeLike | None = None,
        tcp_probe: TcpProbeLike | None = None,
        arp_table_reader: ArpTableReaderLike | None = None,
        hostname_resolver: HostnameResolverLike | None = None,
        arp_available: Callable[[], bool] | None = None,
        tcp_intercepted_check: Callable[[], bool] | None = None,
        arp_candidate_verifier: Callable[[Sequence[str]], dict[str, str]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self._config = config
        self._arp_probe = arp_probe if arp_probe is not None else ScapyArpProbe()
        self._ping_probe = ping_probe if ping_probe is not None else SystemPingProbe(config.scan_ping_timeout)
        self._tcp_probe = tcp_probe if tcp_probe is not None else TcpConnectProbe(config.scan_tcp_timeout)
        self._arp_table_reader = arp_table_reader if arp_table_reader is not None else SystemArpTableReader()
        self._hostname_resolver = hostname_resolver if hostname_resolver is not None else ReverseDnsResolver()
        if arp_available is not None:
            self._arp_available = arp_available
        else:
            checker = getattr(self._arp_probe, "is_available", None)
            self._arp_available = checker if callable(checker) else (lambda: True)
        self._tcp_intercepted_check = tcp_intercepted_check or tcp_connections_are_intercepted
        self._arp_candidate_verifier = arp_candidate_verifier or self._verify_arp_candidates
        self._clock = clock
        self._now = now

    @staticmethod
    def _verify_arp_candidates(targets: Sequence[str]) -> dict[str, str]:
        probe = WindowsSendArpProbe()
        if not probe.is_available():
            return {}
        return probe.verify(targets)

    @property
    def arp_available(self) -> bool:
        try:
            return bool(self._arp_available())
        except OSError:
            return False

    def _emit(
        self,
        callback: ProgressCallback | None,
        *,
        phase: ScanPhase,
        checked: int,
        total: int,
        discovered: int,
        percent: int,
        started: float,
        current_target: str,
    ) -> None:
        if callback is None:
            return
        callback(
            ScanProgress(
                phase=phase,
                phase_label=_PHASE_LABELS[phase],
                checked=checked,
                total=total,
                discovered=discovered,
                percent=max(0, min(100, percent)),
                elapsed_seconds=round(max(self._clock() - started, 0.0), 1),
                current_target=current_target,
            )
        )

    def _read_arp_table(self) -> dict[str, str]:
        try:
            table = self._arp_table_reader.read()
        except Exception as exc:  # ARP-таблица — необязательное обогащение
            logger.debug("ARP table read failed: %s", exc)
            return {}
        return {str(ip): str(mac) for ip, mac in table.items()}

    def scan(
        self,
        request: ScanRequest,
        *,
        progress_callback: ProgressCallback | None = None,
        host_callback: HostCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ScanResult:
        started_at = self._now()
        started = self._clock()
        cancel = cancel_event or threading.Event()
        targets = list(request.targets)
        total = len(targets)
        if total == 0:
            raise ValueError("Список адресов для сканирования пуст")
        target_set = set(targets)
        warnings: list[str] = []
        discovered: dict[str, DiscoveredHost] = {}

        use_arp = bool(self._arp_available())
        use_icmp = request.mode == ScanMode.EXTENDED
        use_tcp = False
        if request.mode == ScanMode.FAST and not use_arp:
            use_icmp = True
            warnings.append(
                "ARP-сканирование недоступно (Npcap не установлен или нет прав на raw-сокеты). "
                "Использовано ICMP-обнаружение и системная ARP-таблица: устройства, ответившие "
                "только на ARP, добавляются после точечной проверки."
            )
        elif request.mode == ScanMode.EXTENDED and not use_arp:
            warnings.append(
                "ARP-сканирование недоступно (Npcap не установлен или нет прав на raw-сокеты). "
                "Обнаружение выполняется через ICMP, ограниченные TCP-проверки и системную "
                "ARP-таблицу."
            )
        if request.mode == ScanMode.EXTENDED:
            if self._tcp_intercepted_check():
                warnings.append(
                    "TCP-проверки отключены: обнаружен прозрачный прокси/VPN, который принимает "
                    "соединения к произвольным адресам и делает TCP-результаты недостоверными."
                )
            else:
                use_tcp = True
        arp_used = False
        checked = 0
        chunk_size = max(4, self._config.scan_chunk_size)

        def add_host(host: DiscoveredHost) -> None:
            if host.ip_address in target_set and host.ip_address not in discovered:
                discovered[host.ip_address] = host
                if host_callback is not None:
                    host_callback(host)

        self._emit(
            progress_callback,
            phase=ScanPhase.PREPARING,
            checked=0,
            total=total,
            discovered=0,
            percent=0,
            started=started,
            current_target=request.range_text,
        )

        with ThreadPoolExecutor(
            max_workers=self._config.scan_workers, thread_name_prefix="netwatch-probe"
        ) as executor:
            for offset in range(0, total, chunk_size):
                if cancel.is_set():
                    break
                chunk = targets[offset : offset + chunk_size]
                chunk_label = chunk[0] if len(chunk) == 1 else f"{chunk[0]} – {chunk[-1]}"
                base = int(checked / total * 100)

                if use_arp:
                    local_targets = [ip for ip in chunk if request.interface.contains(ip)]
                    if local_targets:
                        self._emit(
                            progress_callback,
                            phase=ScanPhase.ARP,
                            checked=checked,
                            total=total,
                            discovered=len(discovered),
                            percent=base + int(len(chunk) / total * 30),
                            started=started,
                            current_target=chunk_label,
                        )
                        try:
                            answers = self._arp_probe.probe(
                                request.interface.name,
                                local_targets,
                                self._config.scan_arp_timeout,
                                cancel,
                            )
                        except ArpUnavailableError as exc:
                            use_arp = False
                            warning = (
                                f"ARP-зонд недоступен: {exc}. "
                                "Обнаружение продолжено через ICMP и TCP-проверки."
                            )
                            if warning not in warnings:
                                warnings.append(warning)
                            logger.warning("ARP probe unavailable during scan: %s", exc)
                        else:
                            arp_used = True
                            local_set = set(local_targets)
                            for answer in answers:
                                if cancel.is_set():
                                    break
                                if answer.ip_address not in local_set:
                                    continue
                                try:
                                    mac = normalize_mac(answer.mac_address)
                                except ValueError:
                                    mac = None
                                if mac is None:
                                    continue
                                add_host(
                                    DiscoveredHost(
                                        ip_address=answer.ip_address,
                                        mac_address=mac,
                                        response_time_ms=answer.response_time_ms,
                                        discovery_method="arp",
                                    )
                                )
                        if not use_arp and request.mode == ScanMode.FAST:
                            use_icmp = True

                if cancel.is_set():
                    break

                pending = [ip for ip in chunk if ip not in discovered]
                if use_icmp and pending:
                    self._emit(
                        progress_callback,
                        phase=ScanPhase.ICMP,
                        checked=checked,
                        total=total,
                        discovered=len(discovered),
                        percent=base + int(len(chunk) / total * 25),
                        started=started,
                        current_target=chunk_label,
                    )
                    ping_futures = {
                        executor.submit(
                            self._ping_probe.probe, ip, self._config.scan_ping_timeout, cancel
                        ): ip
                        for ip in pending
                    }
                    for ping_future in as_completed(ping_futures):
                        ip = ping_futures[ping_future]
                        try:
                            result = ping_future.result()
                        except Exception as exc:  # граница обработки ответов зонда
                            logger.debug("ICMP probe failed for %s: %s", ip, exc)
                            continue
                        if cancel.is_set():
                            continue
                        if result.reachable:
                            add_host(
                                DiscoveredHost(
                                    ip_address=ip,
                                    mac_address=None,
                                    response_time_ms=result.response_time_ms,
                                    discovery_method=result.method or "icmp",
                                )
                            )

                if cancel.is_set():
                    break

                pending = [ip for ip in chunk if ip not in discovered]
                if use_tcp and pending:
                    self._emit(
                        progress_callback,
                        phase=ScanPhase.TCP,
                        checked=checked,
                        total=total,
                        discovered=len(discovered),
                        percent=base + int(len(chunk) / total * 55),
                        started=started,
                        current_target=chunk_label,
                    )
                    tcp_futures = {
                        executor.submit(
                            self._tcp_probe.probe_ports,
                            ip,
                            SCAN_TCP_PORTS,
                            self._config.scan_tcp_timeout,
                            cancel,
                        ): ip
                        for ip in pending
                    }
                    for tcp_future in as_completed(tcp_futures):
                        ip = tcp_futures[tcp_future]
                        try:
                            outcome = tcp_future.result()
                        except Exception as exc:  # граница обработки ответов зонда
                            logger.debug("TCP probe failed for %s: %s", ip, exc)
                            continue
                        if cancel.is_set():
                            continue
                        if outcome.reachable:
                            add_host(
                                DiscoveredHost(
                                    ip_address=ip,
                                    mac_address=None,
                                    response_time_ms=outcome.response_time_ms,
                                    discovery_method="tcp",
                                    open_ports=outcome.open_ports,
                                )
                            )

                if cancel.is_set():
                    break
                checked += len(chunk)
                self._emit(
                    progress_callback,
                    phase=ScanPhase.TCP if use_tcp else (ScanPhase.ARP if arp_used else ScanPhase.ICMP),
                    checked=checked,
                    total=total,
                    discovered=len(discovered),
                    percent=min(99, int(checked / total * 100)) if checked < total else 98,
                    started=started,
                    current_target=chunk_label,
                )

            if not cancel.is_set():
                arp_table = self._read_arp_table()
                missing_mac = any(host.mac_address is None for host in discovered.values())
                if missing_mac and not arp_table and not cancel.wait(0.2):
                    # Даём ОС время обновить ARP-кэш после ICMP-ответов, затем читаем ещё раз.
                    arp_table = self._read_arp_table()
                for ip, host in list(discovered.items()):
                    if host.mac_address is None and ip in arp_table:
                        try:
                            discovered[ip] = replace(host, mac_address=normalize_mac(arp_table[ip]))
                        except ValueError:
                            continue
                if not arp_used and not cancel.is_set():
                    # ICMP-зонд заставляет ОС разрешить IP в ARP, поэтому устройства, игнорирующие
                    # ICMP (телефоны, ТВ, IoT), могут присутствовать в системной ARP-таблице.
                    # Кандидатов из таблицы точечно подтверждаем через SendARP.
                    candidates: list[str] = []
                    for ip in targets:
                        if ip in discovered or ip not in arp_table:
                            continue
                        if not request.interface.contains(ip):
                            # ARP-таблица относится только к локальному L2-сегменту.
                            continue
                        try:
                            if normalize_mac(arp_table[ip]) is not None:
                                candidates.append(ip)
                        except ValueError:
                            continue
                    if candidates:
                        try:
                            verified = self._arp_candidate_verifier(candidates[:_MAX_ARP_CANDIDATES])
                        except Exception as exc:  # проверка кандидатов необязательна
                            logger.debug("ARP candidate verification failed: %s", exc)
                            verified = {}
                        for ip, mac_text in verified.items():
                            if ip not in target_set or ip in discovered or cancel.is_set():
                                continue
                            try:
                                mac = normalize_mac(mac_text)
                            except ValueError:
                                continue
                            if mac is None:
                                continue
                            add_host(
                                DiscoveredHost(
                                    ip_address=ip,
                                    mac_address=mac,
                                    response_time_ms=None,
                                    discovery_method="arp",
                                )
                            )

            if discovered and not cancel.is_set():
                self._emit(
                    progress_callback,
                    phase=ScanPhase.HOSTNAMES,
                    checked=checked,
                    total=total,
                    discovered=len(discovered),
                    percent=99,
                    started=started,
                    current_target="Обратное разрешение имён",
                )
                lookup_ips = list(discovered)[:_MAX_HOSTNAME_LOOKUPS]
                hostname_futures = {
                    executor.submit(self._hostname_resolver.lookup, ip, 0.8): ip for ip in lookup_ips
                }
                for hostname_future in as_completed(hostname_futures):
                    ip = hostname_futures[hostname_future]
                    try:
                        hostname = hostname_future.result()
                    except Exception as exc:  # граница обработки DNS-ответов
                        logger.debug("Reverse DNS failed for %s: %s", ip, exc)
                        continue
                    if cancel.is_set():
                        continue
                    cleaned = sanitize_single_line(hostname or "", 255).rstrip(".")
                    if cleaned and cleaned != ip:
                        discovered[ip] = replace(discovered[ip], hostname=cleaned)

        cancelled = cancel.is_set()
        status = ScanStatus.CANCELLED.value if cancelled else ScanStatus.COMPLETED.value
        hosts = tuple(
            discovered[ip] for ip in sorted(discovered, key=lambda value: int(ipaddress.IPv4Address(value)))
        )
        finished_at = self._now()
        self._emit(
            progress_callback,
            phase=ScanPhase.DONE,
            checked=checked,
            total=total,
            discovered=len(hosts),
            percent=int(checked / total * 100) if cancelled else 100,
            started=started,
            current_target=request.range_text,
        )
        logger.info(
            "Scan %s: range=%s mode=%s checked=%s/%s discovered=%s arp=%s",
            status,
            request.range_text,
            request.mode.value,
            checked,
            total,
            len(hosts),
            arp_used,
        )
        return ScanResult(
            request=request,
            started_at=started_at,
            finished_at=finished_at,
            status=status,
            checked_count=checked,
            total_count=total,
            hosts=hosts,
            warnings=tuple(warnings),
            arp_used=arp_used,
        )
