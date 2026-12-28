"""Определение сетевых интерфейсов, адресов, шлюзов и DNS-серверов."""

from __future__ import annotations

import ipaddress
import re
import socket
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from core.validators import normalize_mac, validate_ipv4
from models.network import NetworkInterfaceInfo

_IS_WINDOWS = sys.platform == "win32"
_REGISTRY_INTERFACES = r"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces"
_REGISTRY_CONNECTIONS = (
    r"SYSTEM\CurrentControlSet\Control\Network"
    r"\{4D36E972-E325-11CE-BFC1-08002BE10318}"
)
_REGISTRY_VALUE_NAMES = (
    "DhcpIPAddress",
    "IPAddress",
    "DhcpDefaultGateway",
    "DefaultGateway",
    "DhcpNameServer",
    "NameServer",
)

_VIRTUAL_WORDS = {
    "tun",
    "vpn",
    "wsl",
    "teredo",
    "isatap",
    "vethernet",
    "wireguard",
    "tailscale",
    "zerotier",
    "loopback",
    "virtual",
    "pseudo",
    "npcap",
    "wintun",
}
_VIRTUAL_SUBSTRINGS = (
    "wi-fi direct",
    "wan miniport",
    "hyper-v",
    "tap-windows",
    "virtualbox",
    "vmware",
    "sockstunnel",
    "tunnel",
    "tunneling",
    "bluetooth device",
    "виртуальн",
    "туннел",
)


@dataclass(frozen=True, slots=True)
class AdapterConfig:
    gateway: str | None
    dns_servers: tuple[str, ...]
    description: str = ""


def _as_values(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if item is not None]
    return []


def _parse_ip_list(value: object) -> list[str]:
    """Разбирает строку/мультистроку реестра с IPv4-адресами (через запятую или пробел)."""
    result: list[str] = []
    for item in _as_values(value):
        for token in re.split(r"[\s,;]+", item.strip()):
            if not token:
                continue
            try:
                ip = validate_ipv4(token)
            except ValueError:
                continue
            # Сравнение со значением из реестра, а не привязка сокета к интерфейсу.
            if ip == "0.0.0.0" or ip in result:  # noqa: S104  # nosec B104
                continue
            result.append(ip)
    return result


def _first_nonempty(values: Mapping[str, object], names: tuple[str, ...]) -> object:
    for name in names:
        parsed = _parse_ip_list(values.get(name))
        if parsed:
            return parsed[0] if name.endswith("IPAddress") else parsed
    return []


def parse_registry_values(values: Mapping[str, object], description: str = "") -> dict[str, AdapterConfig]:
    """Преобразует значения ветки реестра TCP/IP для одного интерфейса в конфигурацию.

    Для DHCP-адресации Windows хранит актуальные значения в Dhcp*-параметрах, для статической —
    в IPAddress/DefaultGateway/NameServer. Поддерживаются оба варианта.
    """
    dhcp_ip = _parse_ip_list(values.get("DhcpIPAddress"))
    static_ips = _parse_ip_list(values.get("IPAddress"))
    addresses = dhcp_ip or static_ips
    gateways = _parse_ip_list(values.get("DhcpDefaultGateway")) or _parse_ip_list(
        values.get("DefaultGateway")
    )
    dns_servers = _parse_ip_list(values.get("DhcpNameServer")) or _parse_ip_list(values.get("NameServer"))
    if not addresses:
        return {}
    gateway = gateways[0] if gateways else None
    configs: dict[str, AdapterConfig] = {}
    for address in addresses:
        configs[address] = AdapterConfig(
            gateway=gateway,
            dns_servers=tuple(dns_servers),
            description=description,
        )
    return configs


def _windows_connection_name(winreg_module: Any, interface_guid: str) -> str:
    try:
        key_path = rf"{_REGISTRY_CONNECTIONS}\{interface_guid}\Connection"
        with winreg_module.OpenKey(winreg_module.HKEY_LOCAL_MACHINE, key_path) as key:
            name, _kind = winreg_module.QueryValueEx(key, "Name")
            return str(name).strip()
    except OSError:
        return ""


def _load_windows_adapter_configs() -> dict[str, AdapterConfig]:
    """Быстрое чтение параметров IPv4 из реестра Windows (без запуска PowerShell)."""
    try:
        import winreg
    except ImportError:  # не Windows
        return {}
    configs: dict[str, AdapterConfig] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _REGISTRY_INTERFACES) as root:
            index = 0
            while True:
                try:
                    interface_guid = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                values: dict[str, object] = {}
                try:
                    with winreg.OpenKey(root, interface_guid) as key:
                        for value_name in _REGISTRY_VALUE_NAMES:
                            try:
                                values[value_name], _kind = winreg.QueryValueEx(key, value_name)
                            except OSError:
                                continue
                except OSError:
                    continue
                description = _windows_connection_name(winreg, interface_guid)
                configs.update(parse_registry_values(values, description))
    except OSError:
        return {}
    return configs


def is_virtual_adapter(name: str, description: str) -> bool:
    text = f"{name} {description}".casefold()
    # Microsoft Wi-Fi Direct / WAN Miniport адаптеры получают имена вида «...* 1».
    if "*" in name or any(marker in text for marker in _VIRTUAL_SUBSTRINGS):
        return True
    tokens = set(re.findall(r"[a-z0-9]+", text))
    return bool(tokens & _VIRTUAL_WORDS) or any(token.endswith("tunnel") for token in tokens)


def _load_posix_adapter_configs() -> dict[str, AdapterConfig]:
    dns_servers: list[str] = []
    resolv_conf = Path("/etc/resolv.conf")
    try:
        lines = resolv_conf.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "nameserver":
            try:
                server = validate_ipv4(parts[1])
            except ValueError:
                continue
            if server not in dns_servers:
                dns_servers.append(server)
    gateways: dict[str, str] = {}
    route_file = Path("/proc/net/route")
    try:
        route_lines = route_file.read_text(encoding="utf-8", errors="replace").splitlines()[1:]
    except OSError:
        route_lines = []
    best_metric: dict[str, int] = {}
    for line in route_lines:
        columns = line.split()
        if len(columns) < 8:
            continue
        iface, destination, gateway_hex, flags, _ref, _use, metric, mask = columns[:8]
        if destination != "00000000" or mask != "00000000":
            continue
        try:
            flags_value = int(flags, 16)
            if not flags_value & 0x2:
                continue
            gateway_ip = socket.inet_ntoa(bytes.fromhex(gateway_hex)[::-1])
            gateway_ip = validate_ipv4(gateway_ip)
            metric_value = int(metric)
        except (ValueError, OSError):
            continue
        if iface not in best_metric or metric_value < best_metric[iface]:
            best_metric[iface] = metric_value
            gateways[iface] = gateway_ip
    addresses = psutil.net_if_addrs()
    configs: dict[str, AdapterConfig] = {}
    for name, entries in addresses.items():
        for entry in entries:
            if entry.family == socket.AF_INET:
                configs[entry.address] = AdapterConfig(
                    gateway=gateways.get(name),
                    dns_servers=tuple(dns_servers),
                    description=name,
                )
    return configs


class NetworkInterfaceProvider:
    def __init__(
        self,
        *,
        cache_ttl: float = 15.0,
        config_loader: Callable[[], dict[str, AdapterConfig]] | None = None,
        addrs_loader: Callable[[], dict[str, list[Any]]] | None = None,
        stats_loader: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._cache_ttl = cache_ttl
        if config_loader is not None:
            self._config_loader = config_loader
        elif _IS_WINDOWS:
            self._config_loader = _load_windows_adapter_configs
        else:
            self._config_loader = _load_posix_adapter_configs
        self._addrs_loader = addrs_loader or psutil.net_if_addrs
        self._stats_loader = stats_loader or psutil.net_if_stats
        self._lock = threading.Lock()
        self._cached: list[NetworkInterfaceInfo] = []
        self._cached_at = 0.0

    def list_interfaces(self, *, force: bool = False) -> list[NetworkInterfaceInfo]:
        with self._lock:
            now = time.monotonic()
            if not force and self._cached and now - self._cached_at < self._cache_ttl:
                return list(self._cached)
            interfaces = self._discover()
            self._cached = interfaces
            self._cached_at = now
            return list(interfaces)

    def _discover(self) -> list[NetworkInterfaceInfo]:
        try:
            configs = self._config_loader()
        except (OSError, ValueError):
            configs = {}
        try:
            addresses = self._addrs_loader()
            stats = self._stats_loader()
        except (OSError, psutil.Error):
            return []

        result: list[NetworkInterfaceInfo] = []
        for name, entries in addresses.items():
            ipv4_entry = next((entry for entry in entries if entry.family == socket.AF_INET), None)
            if ipv4_entry is None:
                continue
            try:
                ipv4 = validate_ipv4(str(ipv4_entry.address))
                netmask = str(ipv4_entry.netmask or "255.255.255.255")
                prefix = ipaddress.IPv4Network(f"0.0.0.0/{netmask}").prefixlen
            except ValueError:
                continue
            link_entry = next((entry for entry in entries if entry.family == psutil.AF_LINK), None)
            try:
                mac = normalize_mac(str(link_entry.address)) if link_entry is not None else None
            except ValueError:
                mac = None
            config = configs.get(ipv4, AdapterConfig(gateway=None, dns_servers=(), description=""))
            stat = stats.get(name)
            is_up = bool(stat.isup) if stat is not None else False
            speed = None
            speed_value = getattr(stat, "speed", None) if stat is not None else None
            if isinstance(speed_value, (int, float)) and speed_value > 0:
                speed = int(speed_value)
            mtu_value = getattr(stat, "mtu", None) if stat is not None else None
            mtu = int(mtu_value) if isinstance(mtu_value, int) and mtu_value > 0 else None
            description = config.description or name
            lower_name = name.casefold()
            is_loopback = ipaddress.IPv4Address(ipv4).is_loopback or "loopback" in lower_name
            is_virtual = is_virtual_adapter(name, config.description)
            result.append(
                NetworkInterfaceInfo(
                    name=name,
                    description=description,
                    mac_address=mac,
                    ipv4=ipv4,
                    netmask=netmask,
                    prefix_length=prefix,
                    gateway=config.gateway,
                    dns_servers=config.dns_servers,
                    is_up=is_up,
                    is_loopback=is_loopback,
                    is_virtual=is_virtual,
                    speed_mbps=speed,
                    mtu=mtu,
                )
            )
        return result


__all__ = [
    "AdapterConfig",
    "NetworkInterfaceProvider",
    "is_virtual_adapter",
    "parse_registry_values",
]
