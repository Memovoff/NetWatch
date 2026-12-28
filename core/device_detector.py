"""Эвристическое определение типа устройства по реальным доступным признакам."""

from __future__ import annotations

import re
from collections.abc import Iterable

from models.device import DeviceType


def _has(text: str, keywords: Iterable[str]) -> bool:
    if not text:
        return False
    for keyword in keywords:
        escaped = re.escape(keyword.casefold())
        if re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", text.casefold()):
            return True
    return False


_ROUTER_HOST_WORDS = (
    "router",
    "gateway",
    "keenetic",
    "mikrotik",
    "routerboard",
    "openwrt",
    "fritz",
    "archer",
    "gpon",
    "ont",
    "роутер",
    "шлюз",
)
_ROUTER_VENDOR_WORDS = (
    "mikrotik",
    "routerboard",
    "keenetic",
    "ubiquiti",
    "cisco",
    "juniper",
    "aruba",
    "netgear",
    "zyxel",
    "tp-link",
    "d-link",
    "mercusys",
    "tenda",
    "eltex",
    "extreme networks",
)
_PRINTER_PORTS = {515, 631, 9100}
_PRINTER_HOST_WORDS = ("printer", "print", "mfp", "принтер", "печать")
_PRINTER_VENDOR_WORDS = (
    "hewlett",
    "hp",
    "canon",
    "epson",
    "brother",
    "xerox",
    "kyocera",
    "lexmark",
    "ricoh",
    "pantum",
    "konica",
    "minolta",
)
_SMARTPHONE_HOST_WORDS = (
    "iphone",
    "ipad",
    "ipod",
    "galaxy",
    "pixel",
    "smartphone",
    "redmi",
    "oneplus",
    "poco",
    "mate",
    "honor",
    "android",
    "смартфон",
)
_SMARTPHONE_PORTS = {62078}
_TV_PORTS = {8008, 8009}
_TV_HOST_WORDS = (
    "tv",
    "bravia",
    "webos",
    "tizen",
    "androidtv",
    "googletv",
    "roku",
    "chromecast",
    "firetv",
    "appletv",
    "телевизор",
)
_TV_VENDOR_WORDS = (
    "vizio",
    "roku",
    "hisense",
    "tcl",
    "vestel",
    "skyworth",
    "changhong",
    "philips lighting",
)
_COMPUTER_VENDOR_WORDS = (
    "intel",
    "asustek",
    "asustek computer",
    "asrock",
    "gigabyte",
    "micro-star",
    "msi",
    "lenovo",
    "dell",
    "acer",
    "hewlett",
    "hp",
    "microsoft",
    "framework",
    "raspberry pi",
    "apple",
)
_COMPUTER_HOST_WORDS = (
    "desktop",
    "laptop",
    "pc",
    "windows",
    "macbook",
    "imac",
    "macmini",
    "linux",
    "ubuntu",
    "debian",
    "fedora",
    "workstation",
    "notebook",
    "компьютер",
    "ноутбук",
)
_COMPUTER_PORTS = {22, 139, 445, 3389, 5900}
_IOT_VENDOR_WORDS = (
    "espressif",
    "tuya",
    "itead",
    "sonoff",
    "shelly",
    "signify",
    "philips hue",
    "lifx",
    "ecobee",
    "nest labs",
    "aqara",
    "lumi united",
    "dresden elektronik",
    "shenzhen sonoff",
)
_IOT_HOST_WORDS = (
    "esp8266",
    "esp32",
    "shelly",
    "tasmota",
    "esphome",
    "tuya",
    "sonoff",
    "hue",
    "sensor",
    "iot",
    "smart-home",
    "smart home",
    "камера",
    "датчик",
)
# Эти вендоры сами по себе не доказывают тип: Apple, Samsung, LG, Sony, Xiaomi, Huawei
# выпускают устройства нескольких категорий. Для них нужны порты или имя хоста.
_AMBIGUOUS_COMPUTER_VENDORS = ("apple",)


def infer_device_type(
    *,
    ip_address: str,
    gateway: str | None = None,
    vendor: str | None = None,
    hostname: str | None = None,
    open_ports: Iterable[int] = (),
    is_local: bool = False,
) -> DeviceType:
    ports = set(open_ports)
    vendor_text = (vendor or "").casefold()
    host_text = (hostname or "").casefold()

    if is_local:
        return DeviceType.COMPUTER
    if gateway and ip_address == gateway:
        return DeviceType.ROUTER
    if _has(host_text, _ROUTER_HOST_WORDS) or _has(vendor_text, _ROUTER_VENDOR_WORDS):
        return DeviceType.ROUTER

    if ports & _PRINTER_PORTS or _has(host_text, _PRINTER_HOST_WORDS):
        return DeviceType.PRINTER
    if _has(vendor_text, _PRINTER_VENDOR_WORDS):
        return DeviceType.PRINTER

    if ports & _SMARTPHONE_PORTS:
        return DeviceType.SMARTPHONE
    if _has(host_text, _SMARTPHONE_HOST_WORDS):
        return DeviceType.SMARTPHONE

    if ports & _TV_PORTS or _has(host_text, _TV_HOST_WORDS):
        return DeviceType.SMART_TV
    if _has(vendor_text, _TV_VENDOR_WORDS):
        return DeviceType.SMART_TV

    if _has(host_text, _COMPUTER_HOST_WORDS) or ports & _COMPUTER_PORTS:
        return DeviceType.COMPUTER
    if _has(vendor_text, _COMPUTER_VENDOR_WORDS) and not _has(vendor_text, _AMBIGUOUS_COMPUTER_VENDORS):
        return DeviceType.COMPUTER
    if _has(vendor_text, _AMBIGUOUS_COMPUTER_VENDORS) and (
        "mac" in host_text or _has(host_text, ("macbook", "imac", "macmini"))
    ):
        return DeviceType.COMPUTER

    if _has(vendor_text, _IOT_VENDOR_WORDS) or _has(host_text, _IOT_HOST_WORDS):
        return DeviceType.IOT
    return DeviceType.UNKNOWN
