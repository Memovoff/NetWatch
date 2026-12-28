"""Модели сканирования и результатов обнаружения."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from models.device import DeviceType, ScanMode
from models.network import NetworkInterfaceInfo


class ScanPhase(StrEnum):
    PREPARING = "preparing"
    ARP = "arp"
    ICMP = "icmp"
    TCP = "tcp"
    HOSTNAMES = "hostnames"
    DONE = "done"


@dataclass(frozen=True, slots=True)
class ProbeResult:
    reachable: bool
    response_time_ms: float | None
    method: str
    error: str | None = None


@dataclass(frozen=True, slots=True)
class ArpAnswer:
    ip_address: str
    mac_address: str
    response_time_ms: float | None = None


@dataclass(frozen=True, slots=True)
class TcpOutcome:
    reachable: bool
    open_ports: tuple[int, ...]
    response_time_ms: float | None


@dataclass(frozen=True, slots=True)
class DiscoveredHost:
    ip_address: str
    mac_address: str | None
    response_time_ms: float | None
    discovery_method: str
    open_ports: tuple[int, ...] = ()
    hostname: str | None = None


@dataclass(frozen=True, slots=True)
class DiscoveredDevice:
    host: DiscoveredHost
    vendor: str | None
    device_type: DeviceType
    is_local: bool = False
    is_gateway: bool = False


@dataclass(frozen=True, slots=True)
class ScanRequest:
    interface: NetworkInterfaceInfo
    range_text: str
    targets: tuple[str, ...]
    mode: ScanMode
    local_ip: str
    gateway: str | None

    @property
    def total(self) -> int:
        return len(self.targets)


@dataclass(frozen=True, slots=True)
class ScanProgress:
    phase: ScanPhase
    phase_label: str
    checked: int
    total: int
    discovered: int
    percent: int
    elapsed_seconds: float
    current_target: str


@dataclass(frozen=True, slots=True)
class ScanResult:
    request: ScanRequest
    started_at: datetime
    finished_at: datetime
    status: str
    checked_count: int
    total_count: int
    hosts: tuple[DiscoveredHost, ...]
    warnings: tuple[str, ...]
    arp_used: bool
