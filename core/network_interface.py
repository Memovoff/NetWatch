"""Определение сетевых интерфейсов, адресов, шлюзов и DNS-серверов."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import subprocess  # nosec B404
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from core.validators import normalize_mac, validate_ipv4
from models.network import NetworkInterfaceInfo

_IS_WINDOWS = sys.platform == "win32"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_PS_CONFIG_SCRIPT = (
    "$ErrorActionPreference='SilentlyContinue';"
    "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
    "$items = @(Get-NetIPConfiguration -All | ForEach-Object {"
    "[pscustomobject]@{"
    "ipv4=@($_.IPv4Address | ForEach-Object { $_.IPAddress });"
    "gateway=@($_.IPv4DefaultGateway | ForEach-Object { $_.NextHop });"
    "dns=@($_.DNSServer | ForEach-Object { $_.ServerAddresses } | "
    "Where-Object { $_ -match '^\\d{1,3}(\\.\\d{1,3}){3}$' });"
    "description=[string]$_.InterfaceDescription"
    "}});"
    "ConvertTo-Json -InputObject $items -Depth 5 -Compress"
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


def _clean_optional_ipv4(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        ip = validate_ipv4(value)
    except ValueError:
        return None
    # Это сравнение строки с адресом «без шлюза», а не привязка сокета.
    return None if ip == "0.0.0.0" else ip  # noqa: S104  # nosec B104


def parse_windows_adapter_json(payload: str) -> dict[str, AdapterConfig]:
    """Разбирает JSON от Get-NetIPConfiguration и индексирует конфигурацию по IPv4."""
    text = payload.strip().lstrip("\ufeff")
    if not text:
        return {}
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        return {}
    entries = raw if isinstance(raw, list) else [raw]
    configs: dict[str, AdapterConfig] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_ipv4 = entry.get("ipv4") or []
        if isinstance(raw_ipv4, str):
            raw_ipv4 = [raw_ipv4]
        raw_gateway = entry.get("gateway") or []
        if isinstance(raw_gateway, str):
            raw_gateway = [raw_gateway]
        raw_dns = entry.get("dns") or []
        if isinstance(raw_dns, str):
            raw_dns = [raw_dns]
        gateway: str | None = None
        for candidate in raw_gateway:
            gateway = _clean_optional_ipv4(candidate)
            if gateway:
                break
        dns_servers: list[str] = []
        for candidate in raw_dns:
            cleaned = _clean_optional_ipv4(candidate)
            if cleaned and cleaned not in dns_servers:
                dns_servers.append(cleaned)
        description = str(entry.get("description") or "").strip()
        for candidate in raw_ipv4:
            if not isinstance(candidate, str):
                continue
            try:
                ip = validate_ipv4(candidate)
            except ValueError:
                continue
            configs[ip] = AdapterConfig(
                gateway=gateway, dns_servers=tuple(dns_servers), description=description
            )
    return configs


def is_virtual_adapter(name: str, description: str) -> bool:
    text = f"{name} {description}".casefold()
    if any(marker in text for marker in _VIRTUAL_SUBSTRINGS):
        return True
    tokens = set(re.findall(r"[a-z0-9]+", text))
    return bool(tokens & _VIRTUAL_WORDS) or any(token.endswith("tunnel") for token in tokens)


def _load_windows_adapter_configs() -> dict[str, AdapterConfig]:
    powershell = "powershell.exe"
    try:
        # Команда фиксирована в коде; пользовательский ввод в неё не попадает.
        completed = subprocess.run(  # noqa: S603  # nosec B603
            [powershell, "-NoProfile", "-NonInteractive", "-Command", _PS_CONFIG_SCRIPT],
            shell=False,
            capture_output=True,
            timeout=10.0,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if completed.returncode != 0:
        return {}
    output = completed.stdout.decode("utf-8", errors="replace")
    return parse_windows_adapter_json(output)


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
        cache_ttl: float = 5.0,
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
        except (OSError, subprocess.SubprocessError, ValueError):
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
    "parse_windows_adapter_json",
]
