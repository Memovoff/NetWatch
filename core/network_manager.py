"""Определение основной сети, выбор интерфейса и проверка диапазонов сканирования."""

from __future__ import annotations

import ipaddress
import re

from app.constants import MAX_SCAN_HOSTS, WARN_SCAN_HOSTS
from core.network_interface import NetworkInterfaceProvider
from core.validators import validate_ipv4
from models.device import ScanMode
from models.network import (
    NetworkInterfaceInfo,
    RangeSpec,
    RangeTooLargeError,
    RangeValidationError,
    count_usable_hosts,
)
from models.scan_result import ScanRequest

_FORBIDDEN_NETWORKS = (
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("224.0.0.0/4"),
    ipaddress.IPv4Network("240.0.0.0/4"),
)
_PREFIX_RE = re.compile(r"^\d{1,2}$")


def interface_score(interface: NetworkInterfaceInfo) -> float:
    """Эвристика выбора домашнего интерфейса: физический LAN/Wi-Fi важнее VPN и туннелей."""
    if not interface.is_up or interface.is_loopback:
        return -1000.0
    score = 0.0
    address = ipaddress.IPv4Address(interface.ipv4)
    if address.is_private and not address.is_link_local:
        score += 50.0
    if address.is_link_local:
        score -= 10.0
    if interface.gateway and not interface.is_loopback:
        score += 30.0
    if not interface.is_virtual:
        score += 40.0
    else:
        score -= 20.0
    if interface.gateway and ipaddress.IPv4Address(interface.gateway).is_private:
        score += 10.0
    if interface.prefix_length <= 30:
        score += 2.0
    return score


class NetworkManager:
    def __init__(
        self,
        provider: NetworkInterfaceProvider,
        *,
        max_hosts: int = MAX_SCAN_HOSTS,
        warn_hosts: int = WARN_SCAN_HOSTS,
    ) -> None:
        self._provider = provider
        self._max_hosts = max_hosts
        self._warn_hosts = warn_hosts

    @property
    def max_hosts(self) -> int:
        return self._max_hosts

    def list_interfaces(self, *, force: bool = False) -> list[NetworkInterfaceInfo]:
        interfaces = [
            item for item in self._provider.list_interfaces(force=force) if not item.is_loopback and item.ipv4
        ]
        interfaces.sort(key=lambda item: (-interface_score(item), not item.is_up, item.name.casefold()))
        return interfaces

    def primary_interface(self, *, force: bool = False) -> NetworkInterfaceInfo | None:
        for interface in self.list_interfaces(force=force):
            if interface.is_up:
                return interface
        return None

    def find_interface(self, name: str, *, force: bool = False) -> NetworkInterfaceInfo | None:
        return next((item for item in self.list_interfaces(force=force) if item.name == name), None)

    def parse_range(
        self,
        text: str,
        *,
        interface: NetworkInterfaceInfo | None = None,
        mode: ScanMode = ScanMode.EXTENDED,
        max_hosts: int | None = None,
    ) -> RangeSpec:
        limit = max_hosts if max_hosts is not None else self._max_hosts
        raw = text.strip()
        if not raw:
            raise RangeValidationError("Укажите диапазон сканирования")
        if len(raw) > 64 or any(ord(ch) < 32 for ch in raw):
            raise RangeValidationError("Некорректная запись диапазона")

        warnings: list[str] = []
        network: ipaddress.IPv4Network | None = None
        if "/" in raw:
            targets, range_text, network = self._parse_cidr(raw, limit)
        elif "-" in raw:
            targets, range_text = self._parse_explicit_range(raw, limit)
        else:
            targets, range_text = self._parse_single(raw)

        total = len(targets)
        if total > limit:
            raise RangeTooLargeError(total, limit)
        if total > self._warn_hosts:
            warnings.append(
                f"Диапазон содержит {total} адресов. Сканирование может занять продолжительное время."
            )

        first_ip = ipaddress.IPv4Address(targets[0])
        last_ip = ipaddress.IPv4Address(targets[-1])
        if not first_ip.is_private or not last_ip.is_private:
            warnings.append(
                "Диапазон не относится к частным сетям. Убедитесь, что у вас есть разрешение "
                "на сканирование этих адресов."
            )
        if first_ip.is_link_local or last_ip.is_link_local:
            warnings.append(
                "Диапазон включает link-local адреса (169.254.0.0/16), которые обычно "
                "не образуют локальную сеть."
            )

        if interface is not None and mode == ScanMode.FAST:
            outside = sum(1 for target in targets if not interface.contains(target))
            if outside:
                raise RangeValidationError(
                    "Быстрое ARP-сканирование работает только в пределах локальной подсети "
                    f"{interface.cidr}. Выберите расширенное сканирование для других диапазонов."
                )
        return RangeSpec(
            text=range_text,
            targets=tuple(targets),
            warnings=tuple(warnings),
            network=network,
        )

    def _validate_network_forbidden(self, network: ipaddress.IPv4Network) -> None:
        if network.is_loopback or any(network.overlaps(forbidden) for forbidden in _FORBIDDEN_NETWORKS):
            raise RangeValidationError(
                "Диапазон содержит служебные, loopback, multicast или зарезервированные адреса"
            )

    def _parse_cidr(self, raw: str, limit: int) -> tuple[list[str], str, ipaddress.IPv4Network]:
        parts = raw.split("/")
        if len(parts) != 2 or not _PREFIX_RE.match(parts[1]):
            raise RangeValidationError("Некорректная запись CIDR. Пример: 192.168.1.0/24")
        try:
            address = ipaddress.IPv4Address(validate_ipv4(parts[0]))
            prefix = int(parts[1])
            if not 0 <= prefix <= 32:
                raise ValueError
            network = ipaddress.IPv4Network(f"{address}/{prefix}", strict=False)
        except ValueError as exc:
            raise RangeValidationError("Некорректная запись CIDR. Пример: 192.168.1.0/24") from exc
        count = count_usable_hosts(network)
        if count < 1:
            raise RangeValidationError("В указанной подсети нет адресов для сканирования")
        if count > limit:
            raise RangeTooLargeError(count, limit)
        self._validate_network_forbidden(network)
        targets = [str(host) for host in network.hosts()]
        return targets, str(network), network

    def _parse_explicit_range(self, raw: str, limit: int) -> tuple[list[str], str]:
        parts = raw.split("-")
        if len(parts) != 2:
            raise RangeValidationError("Некорректный диапазон. Пример: 192.168.1.10-192.168.1.50")
        try:
            start = ipaddress.IPv4Address(validate_ipv4(parts[0]))
            end = ipaddress.IPv4Address(validate_ipv4(parts[1]))
        except ValueError as exc:
            raise RangeValidationError("Некорректный диапазон. Пример: 192.168.1.10-192.168.1.50") from exc
        if int(start) > int(end):
            raise RangeValidationError("Начальный адрес диапазона больше конечного")
        count = int(end) - int(start) + 1
        if count > limit:
            raise RangeTooLargeError(count, limit)
        start_int, end_int = int(start), int(end)
        for forbidden in _FORBIDDEN_NETWORKS:
            if start_int <= int(forbidden.broadcast_address) and end_int >= int(forbidden.network_address):
                raise RangeValidationError(
                    "Диапазон содержит служебные, loopback, multicast или зарезервированные адреса"
                )
        targets = [str(ipaddress.IPv4Address(value)) for value in range(start_int, end_int + 1)]
        return targets, f"{start}-{end}"

    def _parse_single(self, raw: str) -> tuple[list[str], str]:
        try:
            ip = validate_ipv4(raw)
        except ValueError as exc:
            raise RangeValidationError(
                "Некорректный диапазон. Укажите CIDR (192.168.1.0/24), интервал "
                "(192.168.1.10-192.168.1.50) или один IPv4-адрес."
            ) from exc
        address = ipaddress.IPv4Address(ip)
        for forbidden in _FORBIDDEN_NETWORKS:
            if address in forbidden:
                raise RangeValidationError(
                    "Адрес является служебным, loopback, multicast или зарезервированным"
                )
        return [ip], ip

    def build_scan_request(
        self,
        interface: NetworkInterfaceInfo,
        range_text: str,
        mode: ScanMode,
        *,
        max_hosts: int | None = None,
    ) -> ScanRequest:
        if not interface.is_up:
            raise RangeValidationError("Выбранный сетевой интерфейс не активен")
        spec = self.parse_range(range_text, interface=interface, mode=mode, max_hosts=max_hosts)
        return ScanRequest(
            interface=interface,
            range_text=spec.text,
            targets=spec.targets,
            mode=mode,
            local_ip=interface.ipv4,
            gateway=interface.gateway,
        )

    def validate_scan_request(self, request: ScanRequest, *, max_hosts: int | None = None) -> None:
        limit = max_hosts if max_hosts is not None else self._max_hosts
        if not isinstance(request.mode, ScanMode):
            raise RangeValidationError("Неизвестный режим сканирования")
        if not request.interface.is_up:
            raise RangeValidationError("Выбранный сетевой интерфейс не активен")
        if not 1 <= len(request.targets) <= limit:
            raise RangeValidationError("Недопустимое количество адресов в запросе сканирования")
        if len(set(request.targets)) != len(request.targets):
            raise RangeValidationError("Диапазон содержит повторяющиеся адреса")
        validate_ipv4(request.local_ip)
        if request.gateway is not None:
            validate_ipv4(request.gateway)
        spec = self.parse_range(
            request.range_text,
            interface=request.interface,
            mode=request.mode,
            max_hosts=limit,
        )
        if tuple(spec.targets) != tuple(request.targets):
            raise RangeValidationError("Список адресов не соответствует указанному диапазону")
