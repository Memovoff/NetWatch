"""Общие константы приложения."""

from __future__ import annotations

import sys
from pathlib import Path

APP_NAME = "NetWatch"
APP_VERSION = "1.0.0"
APP_TAGLINE = "Мониторинг и диагностика локальной сети"
ORGANIZATION_NAME = "NetWatch"

DB_FILENAME = "netwatch.db"
LOG_FILENAME = "netwatch.log"
OUI_RESOURCE_NAME = "oui.csv"

# Жёсткие ограничения безопасности сканирования.
MAX_SCAN_HOSTS = 1024
WARN_SCAN_HOSTS = 256
MONITOR_DISCOVERY_HOST_LIMIT = 256
ARP_RESPONSE_TIMEOUT = 1.0
ICMP_RESPONSE_TIMEOUT = 0.7
TCP_SCAN_TIMEOUT = 0.25
TCP_MONITOR_TIMEOUT = 0.12
MAX_PARALLEL_PROBES = 32

# Ограниченные списки общеизвестных портов. Приложение не выполняет
# подбор паролей, эксплуатацию уязвимостей или сбор содержимого трафика.
SCAN_TCP_PORTS: tuple[int, ...] = (80, 443, 22, 445, 3389, 8080)
MONITOR_TCP_PORTS: tuple[int, ...] = (80, 443, 445, 22)
DIAGNOSTIC_TCP_PORTS: tuple[int, ...] = (22, 53, 80, 139, 443, 445, 515, 631, 3389, 8080, 8008, 9100)
MAX_TCP_PORTS = 16

MONITOR_INTERVAL_CHOICES: tuple[int, ...] = (5, 10, 30, 60, 300)
MONITOR_DISCOVERY_PERIOD_SECONDS = 30.0

DEFAULT_DNS_CHECK_DOMAIN = "example.com"

STATUS_LABELS: dict[str, str] = {
    "online": "Доступно",
    "unreachable": "Не отвечает",
    "offline": "Недоступно",
    "unknown": "Не проверялось",
}

TYPE_LABELS: dict[str, str] = {
    "router": "Роутер",
    "computer": "Компьютер",
    "smartphone": "Смартфон",
    "printer": "Принтер",
    "smart_tv": "Смарт-ТВ",
    "iot": "IoT-устройство",
    "unknown": "Не определено",
}

SCAN_MODE_LABELS: dict[str, str] = {
    "fast": "Быстрое (ARP)",
    "extended": "Расширенное (ARP + ICMP + TCP)",
}

SCAN_STATUS_LABELS: dict[str, str] = {
    "running": "Выполняется",
    "completed": "Завершено",
    "cancelled": "Остановлено",
    "failed": "Ошибка",
    "interrupted": "Прервано",
}

DIAGNOSTIC_STATUS_LABELS: dict[str, str] = {
    "success": "Успешно",
    "warning": "Предупреждение",
    "failed": "Ошибка",
}

EVENT_TYPE_LABELS: dict[str, str] = {
    "device_discovered": "Обнаружено устройство",
    "device_online": "Доступность восстановлена",
    "device_unreachable": "Устройство не отвечает",
    "device_offline": "Устройство недоступно",
    "device_ip_changed": "Изменение IP-адреса",
    "device_mac_changed": "Изменение MAC-адреса",
    "device_user_updated": "Изменены данные устройства",
}

EVENT_GROUPS: dict[str, str] = {
    "appearance": "Появление и изменения",
    "availability": "Доступность",
    "user": "Пользовательские изменения",
}

EVENT_TYPE_TO_GROUP: dict[str, str] = {
    "device_discovered": "appearance",
    "device_ip_changed": "appearance",
    "device_mac_changed": "appearance",
    "device_online": "availability",
    "device_unreachable": "availability",
    "device_offline": "availability",
    "device_user_updated": "user",
}

DIAGNOSTIC_CHECK_LABELS: dict[str, str] = {
    "gateway_ping": "Доступность шлюза",
    "host_ping": "Проверка узла (ICMP)",
    "dns_servers": "Проверка DNS-серверов",
    "dns_resolve": "Разрешение доменного имени",
    "tcp_connect": "TCP-подключение",
}

TCP_SERVICE_NAMES: dict[int, str] = {
    22: "SSH",
    53: "DNS",
    80: "HTTP",
    139: "NetBIOS",
    443: "HTTPS",
    445: "SMB",
    515: "LPD (печать)",
    631: "IPP (печать)",
    3389: "RDP",
    8080: "HTTP (альтернативный)",
    8008: "HTTP (Smart TV)",
    9100: "JetDirect (печать)",
}


def resource_root() -> Path:
    """Каталог ресурсов в режиме разработки и в сборке PyInstaller."""
    bundled = getattr(sys, "_MEIPASS", None)
    if bundled:
        return Path(bundled) / "resources"
    return Path(__file__).resolve().parent.parent / "resources"
