"""Общие тестовые двойники и фабрики данных (без реальных сетевых запросов)."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any

import psutil

from app.timeutil import utcnow
from core.probes import ArpUnavailableError
from database.repositories import DiscoveryObservation
from models.device import DeviceStatus, DeviceType
from models.network import NetworkInterfaceInfo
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


def make_interface(
    name: str = "Wi-Fi",
    *,
    ipv4: str = "192.168.10.232",
    prefix: int = 24,
    gateway: str | None = "192.168.10.1",
    dns: tuple[str, ...] = ("192.168.10.1",),
    mac: str | None = "B4:0E:DE:39:1A:70",
    is_up: bool = True,
    is_loopback: bool = False,
    is_virtual: bool = False,
    description: str = "Intel(R) Wi-Fi 6 AX200",
) -> NetworkInterfaceInfo:
    netmask = str(__import__("ipaddress").IPv4Network(f"0.0.0.0/{prefix}").netmask)
    return NetworkInterfaceInfo(
        name=name,
        description=description,
        mac_address=mac,
        ipv4=ipv4,
        netmask=netmask,
        prefix_length=prefix,
        gateway=gateway,
        dns_servers=dns,
        is_up=is_up,
        is_loopback=is_loopback,
        is_virtual=is_virtual,
        speed_mbps=300 if is_up else None,
        mtu=1500,
    )


def make_observation(
    ip_address: str = "192.168.10.1",
    mac_address: str | None = "D4:0D:AB:00:87:1C",
    *,
    vendor: str | None = "Shenzhen Cudy Technology",
    hostname: str | None = "router",
    device_type: DeviceType = DeviceType.ROUTER,
    response_time_ms: float | None = 2.4,
    check_method: str = "arp",
    is_gateway: bool = False,
    is_local: bool = False,
    now: datetime | None = None,
) -> DiscoveryObservation:
    return DiscoveryObservation(
        ip_address=ip_address,
        mac_address=mac_address,
        vendor=vendor,
        hostname=hostname,
        device_type=device_type,
        status=DeviceStatus.ONLINE,
        response_time_ms=response_time_ms,
        check_method=check_method,
        is_gateway=is_gateway,
        is_local=is_local,
        now=now or utcnow(),
    )


def make_request(
    targets: tuple[str, ...] | None = None,
    *,
    interface: NetworkInterfaceInfo | None = None,
    mode: Any = None,
) -> ScanRequest:
    from models.device import ScanMode

    iface = interface or make_interface()
    chosen_mode = mode or ScanMode.FAST
    ips = targets or ("192.168.10.1", "192.168.10.2", "192.168.10.3", "192.168.10.4")
    return ScanRequest(
        interface=iface,
        range_text=f"{ips[0]}-{ips[-1]}" if len(ips) > 1 else ips[0],
        targets=ips,
        mode=chosen_mode,
        local_ip=iface.ipv4,
        gateway=iface.gateway,
    )


class FakeArpProbe:
    def __init__(
        self,
        answers: dict[str, str] | None = None,
        *,
        available: bool = True,
        raise_unavailable: bool = False,
    ) -> None:
        self.answers = answers or {}
        self.available = available
        self.raise_unavailable = raise_unavailable
        self.calls: list[tuple[str, tuple[str, ...], float]] = []
        self.chunks: int = 0

    def is_available(self) -> bool:
        return self.available

    def probe(
        self,
        interface_name: str,
        targets: Any,
        timeout: float,
        cancel_event: Any = None,
    ) -> list[ArpAnswer]:
        self.calls.append((interface_name, tuple(targets), timeout))
        self.chunks += 1
        if self.raise_unavailable or not self.available:
            raise ArpUnavailableError("Npcap отсутствует")
        return [ArpAnswer(ip, mac, 1.5) for ip, mac in sorted(self.answers.items()) if ip in set(targets)]


class FakePingProbe:
    def __init__(
        self,
        reachable: set[str] | None = None,
        *,
        rtt: float = 2.0,
        errors: set[str] | None = None,
        on_probe: Any = None,
    ) -> None:
        self.reachable = set(reachable or set())
        self.rtt = rtt
        self.errors = set(errors or set())
        self.on_probe = on_probe
        self.calls: list[tuple[str, float | None]] = []

    def probe(self, ip_address: str, timeout: float | None = None, cancel_event: Any = None) -> ProbeResult:
        self.calls.append((ip_address, timeout))
        if self.on_probe is not None:
            self.on_probe(ip_address)
        if ip_address in self.errors:
            raise RuntimeError("повреждённый ответ")
        if ip_address in self.reachable:
            return ProbeResult(True, self.rtt, "icmp")
        return ProbeResult(False, None, "icmp")


class FakeTcpProbe:
    def __init__(
        self,
        reachable: set[str] | None = None,
        *,
        open_ports: dict[str, tuple[int, ...]] | None = None,
        errors: set[str] | None = None,
    ) -> None:
        self.reachable = set(reachable or set())
        self.open_ports = dict(open_ports or {})
        self.errors = set(errors or set())
        self.calls: list[tuple[str, tuple[int, ...], float | None]] = []

    def probe_ports(
        self,
        ip_address: str,
        ports: Any,
        timeout: float | None = None,
        cancel_event: Any = None,
    ) -> TcpOutcome:
        self.calls.append((ip_address, tuple(ports), timeout))
        if ip_address in self.errors:
            raise RuntimeError("сбой TCP-зонда")
        if ip_address in self.reachable:
            open_ports = self.open_ports.get(ip_address, ())
            return TcpOutcome(True, tuple(open_ports), 3.5)
        return TcpOutcome(False, (), None)


class FakeArpTable:
    def __init__(self, table: dict[str, str] | None = None, *, error: Exception | None = None) -> None:
        self.table = table or {}
        self.error = error
        self.calls = 0

    def read(self) -> dict[str, str]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return dict(self.table)


class FakeHostnameResolver:
    def __init__(self, names: dict[str, str] | None = None, *, error: bool = False) -> None:
        self.names = names or {}
        self.error = error
        self.calls: list[str] = []

    def lookup(self, ip_address: str, timeout: float = 0.8) -> str | None:
        self.calls.append(ip_address)
        if self.error:
            raise RuntimeError("DNS недоступен")
        return self.names.get(ip_address)


def offline_scan_result(
    request: ScanRequest,
    hosts: tuple[DiscoveredHost, ...],
    *,
    status: str = "completed",
    checked_count: int | None = None,
    warnings: tuple[str, ...] = (),
    arp_used: bool = True,
) -> ScanResult:
    now = utcnow()
    return ScanResult(
        request=request,
        started_at=now,
        finished_at=now,
        status=status,
        checked_count=checked_count if checked_count is not None else request.total,
        total_count=request.total,
        hosts=hosts,
        warnings=warnings,
        arp_used=arp_used,
    )


class FakePingServiceProbe:
    """Зонд для мониторинга: принимает решения по IP и запоминает вызовы."""

    def __init__(self, reachable: set[str] | None = None, rtt: float = 2.5) -> None:
        self.reachable = set(reachable or set())
        self.rtt = rtt
        self.calls: list[str] = []

    def probe(self, ip_address: str, timeout: float | None = None, cancel_event: Any = None) -> ProbeResult:
        self.calls.append(ip_address)
        if ip_address in self.reachable:
            return ProbeResult(True, self.rtt, "icmp")
        return ProbeResult(False, None, "icmp")


class FakeServiceTcpProbe:
    def __init__(
        self, reachable: set[str] | None = None, open_ports: dict[str, tuple[int, ...]] | None = None
    ) -> None:
        self.reachable = set(reachable or set())
        self.open_ports = dict(open_ports or {})
        self.calls: list[str] = []

    def probe_ports(
        self, ip_address: str, ports: Any, timeout: float | None = None, cancel_event: Any = None
    ) -> TcpOutcome:
        self.calls.append(ip_address)
        if ip_address in self.reachable:
            return TcpOutcome(True, tuple(self.open_ports.get(ip_address, ())), 4.0)
        return TcpOutcome(False, (), None)


class FakeScanner:
    """Управляемый сканер для сервисных и UI-тестов."""

    def __init__(self, result_factory: Any = None, *, delay: float = 0.0, arp_available: bool = True) -> None:
        self.result_factory = result_factory
        self.delay = delay
        self.arp_available = arp_available
        self.calls: list[ScanRequest] = []

    def scan(
        self,
        request: ScanRequest,
        *,
        progress_callback: Any = None,
        host_callback: Any = None,
        cancel_event: Any = None,
    ) -> ScanResult:
        self.calls.append(request)
        if progress_callback is not None:
            progress_callback(
                ScanProgress(
                    phase=ScanPhase.PREPARING,
                    phase_label="Подготовка",
                    checked=0,
                    total=request.total,
                    discovered=0,
                    percent=0,
                    elapsed_seconds=0.0,
                    current_target=request.range_text,
                )
            )
        result = (
            self.result_factory(request)
            if self.result_factory is not None
            else offline_scan_result(request, ())
        )
        if host_callback is not None:
            for host in result.hosts:
                host_callback(host)
        if progress_callback is not None:
            progress_callback(
                ScanProgress(
                    phase=ScanPhase.DONE,
                    phase_label="Завершено",
                    checked=result.checked_count,
                    total=result.total_count,
                    discovered=len(result.hosts),
                    percent=100,
                    elapsed_seconds=0.1,
                    current_target=request.range_text,
                )
            )
        return result


class StaticProvider:
    def __init__(self, interfaces: list[NetworkInterfaceInfo] | None = None) -> None:
        self.interfaces = list(interfaces) if interfaces is not None else [make_interface()]
        self.force_calls = 0

    def list_interfaces(self, *, force: bool = False) -> list[NetworkInterfaceInfo]:
        if force:
            self.force_calls += 1
        return list(self.interfaces)


def make_config_loader(configs: dict[str, Any]) -> Any:
    def loader() -> dict[str, Any]:
        return dict(configs)

    return loader


def make_addrs_entries(ip: str, netmask: str, mac: str, *, up: bool = True) -> tuple[list[Any], Any]:
    entries = [
        SimpleNamespace(family=psutil.AF_LINK, address=mac, netmask=None, broadcast=None, ptp=None),
        SimpleNamespace(family=2, address=ip, netmask=netmask, broadcast=None, ptp=None),
    ]
    stat = SimpleNamespace(isup=up, speed=300, mtu=1500)
    return entries, stat
