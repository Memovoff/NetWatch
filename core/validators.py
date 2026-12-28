"""Проверка и нормализация пользовательского ввода."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable

_MAC_CLEAN_RE = re.compile(r"[\s:.\-]")
_HEX_RE = re.compile(r"^[0-9A-F]+$")
_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MAX_TAGS = 10
_MAX_TAG_LENGTH = 24


def normalize_mac(value: str | None) -> str | None:
    """Приводит MAC к виду AA:BB:CC:DD:EE:FF. Пустое значение возвращает None."""
    if value is None:
        return None
    cleaned = _MAC_CLEAN_RE.sub("", value.strip()).upper()
    if not cleaned:
        return None
    if len(cleaned) != 12 or not _HEX_RE.match(cleaned):
        raise ValueError("Некорректный MAC-адрес")
    if cleaned in {"000000000000", "FFFFFFFFFFFF"}:
        raise ValueError("Некорректный MAC-адрес")
    return ":".join(cleaned[index : index + 2] for index in range(0, 12, 2))


def validate_ipv4(value: str) -> str:
    """Возвращает каноническую запись IPv4-адреса или выбрасывает ValueError."""
    text = value.strip()
    if not text:
        raise ValueError("Введите IPv4-адрес")
    try:
        return str(ipaddress.IPv4Address(text))
    except ipaddress.AddressValueError as exc:
        raise ValueError("Некорректный IPv4-адрес") from exc


def validate_port(value: int | str) -> int:
    if isinstance(value, bool):
        raise ValueError("Некорректный порт")
    text = str(value).strip()
    if not text.isdigit():
        raise ValueError("Порт должен быть целым числом от 1 до 65535")
    port = int(text)
    if not 1 <= port <= 65535:
        raise ValueError("Порт должен быть целым числом от 1 до 65535")
    return port


def normalize_domain(value: str) -> str:
    """Проверяет доменное имя и возвращает ASCII-представление в нижнем регистре."""
    text = value.strip().rstrip(".")
    if not text:
        raise ValueError("Введите доменное имя")
    if len(text) > 253 or any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise ValueError("Некорректное доменное имя")
    try:
        ipaddress.IPv4Address(text)
    except ipaddress.AddressValueError:
        pass
    else:
        raise ValueError("Укажите доменное имя, а не IP-адрес")
    if ":" in text or "/" in text or "@" in text:
        raise ValueError("Некорректное доменное имя")
    try:
        ascii_name = text.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError("Некорректное доменное имя") from exc
    if len(ascii_name) > 253:
        raise ValueError("Слишком длинное доменное имя")
    labels = ascii_name.split(".")
    if len(labels) < 2 or any(not _DOMAIN_LABEL_RE.match(label) for label in labels):
        raise ValueError("Некорректное доменное имя")
    if labels[-1].isdigit():
        raise ValueError("Некорректное доменное имя")
    return ascii_name


def validate_tcp_target(value: str) -> tuple[str, str]:
    """Принимает IPv4 или домен. Возвращает ('ip', адрес) либо ('domain', ascii-имя)."""
    text = value.strip()
    try:
        return "ip", str(ipaddress.IPv4Address(text))
    except ipaddress.AddressValueError:
        return "domain", normalize_domain(text)


def sanitize_single_line(value: str, max_length: int, *, allow_empty: bool = True) -> str:
    cleaned = " ".join(_CONTROL_RE.sub("", value).split())
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip()
    if not cleaned and not allow_empty:
        raise ValueError("Значение не может быть пустым")
    return cleaned


def sanitize_notes(value: str, max_length: int = 2000) -> str:
    cleaned = _CONTROL_RE.sub("", value.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip()
    return cleaned


def normalize_tags(raw: str | Iterable[str]) -> list[str]:
    parts = re.split(r"[,;\n]", raw) if isinstance(raw, str) else list(raw)
    result: list[str] = []
    seen: set[str] = set()
    for part in parts:
        cleaned = sanitize_single_line(str(part), _MAX_TAG_LENGTH).strip(" .-_")
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
        if len(result) >= _MAX_TAGS:
            break
    return result
