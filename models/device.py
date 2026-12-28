"""Доменные перечисления NetWatch."""

from __future__ import annotations

from enum import StrEnum


class DeviceType(StrEnum):
    ROUTER = "router"
    COMPUTER = "computer"
    SMARTPHONE = "smartphone"
    PRINTER = "printer"
    SMART_TV = "smart_tv"
    IOT = "iot"
    UNKNOWN = "unknown"


class DeviceStatus(StrEnum):
    ONLINE = "online"
    # Устройство не ответило на очередную проверку, но ещё не признано недоступным.
    UNREACHABLE = "unreachable"
    OFFLINE = "offline"
    UNKNOWN = "unknown"


class EventType(StrEnum):
    DEVICE_DISCOVERED = "device_discovered"
    DEVICE_ONLINE = "device_online"
    DEVICE_UNREACHABLE = "device_unreachable"
    DEVICE_OFFLINE = "device_offline"
    DEVICE_IP_CHANGED = "device_ip_changed"
    DEVICE_MAC_CHANGED = "device_mac_changed"
    DEVICE_USER_UPDATED = "device_user_updated"


class ScanStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


class ScanMode(StrEnum):
    FAST = "fast"
    EXTENDED = "extended"


class DiagnosticStatus(StrEnum):
    SUCCESS = "success"
    WARNING = "warning"
    FAILED = "failed"


class DiagnosticCheckType(StrEnum):
    GATEWAY = "gateway_ping"
    PING = "host_ping"
    DNS_SERVERS = "dns_servers"
    DNS_RESOLVE = "dns_resolve"
    TCP_CONNECT = "tcp_connect"


DEVICE_TYPES: tuple[DeviceType, ...] = tuple(DeviceType)
DEVICE_STATUSES: tuple[DeviceStatus, ...] = tuple(DeviceStatus)
