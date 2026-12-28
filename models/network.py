"""Модели сетевых интерфейсов и диапазонов сканирования."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass


class RangeValidationError(ValueError):
    """Диапазон сканирования некорректен или недопустим."""


class RangeTooLargeError(RangeValidationError):
    """Диапазон превышает установленный предел количества адресов."""

    def __init__(self, requested: int, limit: int) -> None:
        self.requested = requested
        self.limit = limit
        super().__init__(
            f"Диапазон содержит {requested} адресов, что превышает допустимый предел в {limit}. "
            "Укажите подсеть меньшего размера."
        )


@dataclass(frozen=True, slots=True)
class NetworkInterfaceInfo:
    name: str
    description: str
    mac_address: str | None
    ipv4: str
    netmask: str
    prefix_length: int
    gateway: str | None
    dns_servers: tuple[str, ...]
    is_up: bool
    is_loopback: bool
    is_virtual: bool
    speed_mbps: int | None
    mtu: int | None

    @property
    def network(self) -> ipaddress.IPv4Network:
        return ipaddress.IPv4Network(f"{self.ipv4}/{self.prefix_length}", strict=False)

    @property
    def cidr(self) -> str:
        return str(self.network)

    @property
    def host_count(self) -> int:
        return count_usable_hosts(self.network)

    def contains(self, ip_address: str) -> bool:
        try:
            return ipaddress.IPv4Address(ip_address) in self.network
        except ipaddress.AddressValueError:
            return False


@dataclass(frozen=True, slots=True)
class NetworkInfo:
    interface: NetworkInterfaceInfo
    network: ipaddress.IPv4Network
    gateway: str | None
    dns_servers: tuple[str, ...]

    @property
    def local_ip(self) -> str:
        return self.interface.ipv4

    @property
    def netmask(self) -> str:
        return self.interface.netmask

    @property
    def cidr(self) -> str:
        return str(self.network)

    @property
    def host_count(self) -> int:
        return count_usable_hosts(self.network)


@dataclass(frozen=True, slots=True)
class RangeSpec:
    text: str
    targets: tuple[str, ...]
    warnings: tuple[str, ...]
    network: ipaddress.IPv4Network | None

    @property
    def total(self) -> int:
        return len(self.targets)


def count_usable_hosts(network: ipaddress.IPv4Network) -> int:
    if network.prefixlen >= 31:
        return network.num_addresses
    return max(network.num_addresses - 2, 0)
