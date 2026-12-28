"""Тесты валидации и нормализации пользовательского ввода."""

from __future__ import annotations

import pytest

from core.validators import (
    normalize_domain,
    normalize_mac,
    normalize_tags,
    sanitize_notes,
    sanitize_single_line,
    validate_ipv4,
    validate_port,
    validate_tcp_target,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("d4-0d-ab-00-87-1c", "D4:0D:AB:00:87:1C"),
        ("D4:0D:AB:00:87:1C", "D4:0D:AB:00:87:1C"),
        ("d40d.ab00.871c", "D4:0D:AB:00:87:1C"),
        ("  b4 0e de 39 1a 70 ", "B4:0E:DE:39:1A:70"),
        ("", None),
        ("   ", None),
        (None, None),
    ],
)
def test_normalize_mac_valid(raw: str | None, expected: str | None) -> None:
    assert normalize_mac(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "D4:0D:AB:00:87",
        "D4:0D:AB:00:87:1C:00",
        "ZZ:0D:AB:00:87:1C",
        "00:00:00:00:00:00",
        "FF:FF:FF:FF:FF:FF",
        "D4-0D-AB",
    ],
)
def test_normalize_mac_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_mac(raw)


def test_validate_ipv4() -> None:
    assert validate_ipv4(" 192.168.010.1 ".replace("010", "10")) == "192.168.10.1"
    for bad in ("", "256.1.1.1", "192.168.1", "192.168.1.1/24", "example.com", "192.168.1.1; calc"):
        with pytest.raises(ValueError):
            validate_ipv4(bad)


def test_validate_port() -> None:
    assert validate_port("443") == 443
    assert validate_port(1) == 1
    assert validate_port(65535) == 65535
    for bad in ("0", "65536", "-1", "abc", "80.5", "", True, False):
        with pytest.raises(ValueError):
            validate_port(bad)


def test_normalize_domain() -> None:
    assert normalize_domain(" Example.COM. ") == "example.com"
    assert normalize_domain("пример.рф") == "xn--e1afmkfd.xn--p1ai"
    assert normalize_domain("sub-domain.example.co.uk") == "sub-domain.example.co.uk"
    for bad in (
        "",
        "localhost",
        "192.168.1.1",
        "bad domain.com",
        "-bad.com",
        "bad-.com",
        "a..b",
        "http://example.com",
        "exa_mple.com",
        "a" * 64 + ".com",
    ):
        with pytest.raises(ValueError):
            normalize_domain(bad)


def test_validate_tcp_target() -> None:
    assert validate_tcp_target("192.168.1.10") == ("ip", "192.168.1.10")
    assert validate_tcp_target("Example.com") == ("domain", "example.com")
    with pytest.raises(ValueError):
        validate_tcp_target("bad host!")


def test_sanitizers_remove_control_characters_and_limit_length() -> None:
    assert sanitize_single_line("  Имя\x00  с\tпробелами  ", 100) == "Имя с пробелами"
    assert sanitize_single_line("x" * 200, 10) == "x" * 10
    assert sanitize_single_line("   ", 10) == ""
    with pytest.raises(ValueError):
        sanitize_single_line("   ", 10, allow_empty=False)
    notes = sanitize_notes("Строка 1\r\nСтрока 2\x07" + "я" * 2100)
    assert "Строка 1\nСтрока 2" in notes
    assert "\x07" not in notes
    assert len(notes) <= 2000


def test_normalize_tags_deduplicates_and_limits() -> None:
    assert normalize_tags(" работа, Дом; работа ,  , .тег. ") == ["работа", "Дом", "тег"]
    assert normalize_tags(["a", "A", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l"]) == [
        "a",
        "b",
        "c",
        "d",
        "e",
        "f",
        "g",
        "h",
        "i",
        "j",
    ]
    long_tags = normalize_tags(["x" * 50])
    assert len(long_tags[0]) <= 24
    assert normalize_tags("") == []
