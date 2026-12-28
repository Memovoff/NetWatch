"""Тесты диагностических проверок сети (без реальных сетевых запросов)."""

from __future__ import annotations

import errno
import socket
import time

import pytest

from core.network_diagnostics import NetworkDiagnostics
from models.device import DiagnosticCheckType, DiagnosticStatus
from models.scan_result import ProbeResult


class _Ping:
    def __init__(
        self, reachable: set[str] | None = None, *, error: str | None = None, rtt: float = 4.25
    ) -> None:
        self.reachable = reachable or set()
        self.error = error
        self.rtt = rtt
        self.calls: list[tuple[str, float | None]] = []

    def probe(self, ip_address: str, timeout: float | None = None, cancel_event=None) -> ProbeResult:
        self.calls.append((ip_address, timeout))
        if ip_address in self.reachable:
            return ProbeResult(True, self.rtt, "icmp")
        return ProbeResult(False, None, "icmp", self.error)


class _Connector:
    def __init__(self, codes: dict[tuple[str, int], int]) -> None:
        self.codes = codes
        self.calls: list[tuple[str, int, float]] = []

    def __call__(self, ip: str, port: int, timeout: float) -> int:
        self.calls.append((ip, port, timeout))
        return self.codes.get((ip, port), errno.ETIMEDOUT)


def _resolver_factory(addresses: list[tuple], *, error: Exception | None = None, delay: float = 0.0):
    calls: list[tuple] = []

    def resolver(domain: str, port: int, family: int, socktype: int):
        calls.append((domain, port, family, socktype))
        if delay:
            time.sleep(delay)
        if error is not None:
            raise error
        return addresses

    resolver.calls = calls  # type: ignore[attr-defined]
    return resolver


def _getaddrinfo_results(*ips: str) -> list[tuple]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ips]


def test_gateway_check_handles_missing_gateway_success_and_failure() -> None:
    ping = _Ping({"192.168.1.1"})
    diagnostics = NetworkDiagnostics(ping_probe=ping, ping_timeout=0.2)
    missing = diagnostics.check_gateway(None)
    assert missing.status == DiagnosticStatus.WARNING.value
    assert missing.target == "—" and missing.duration_ms == 0
    assert ping.calls == []
    ok = diagnostics.check_gateway("192.168.1.1")
    assert ok.check_type == DiagnosticCheckType.GATEWAY.value
    assert ok.status == DiagnosticStatus.SUCCESS.value
    assert "4,2" in ok.summary or "4.2" in ok.summary
    assert ok.possible_cause is None and ok.duration_ms >= 0
    assert ping.calls[0][0] == "192.168.1.1"
    failed = diagnostics.check_gateway("192.168.1.254")
    assert failed.status == DiagnosticStatus.FAILED.value
    assert "не ответил" in failed.summary
    # Формулировка не делает категоричного вывода о неисправности.
    assert "не обязательно означает" in failed.explanation
    assert failed.possible_cause and "блокирует ICMP" in failed.possible_cause


def test_host_check_validates_input_and_reports_timeout_error() -> None:
    diagnostics = NetworkDiagnostics(ping_probe=_Ping(), ping_timeout=0.2)
    with pytest.raises(ValueError):
        diagnostics.check_host("999.1.1.1")
    timed_out = NetworkDiagnostics(ping_probe=_Ping(error="timeout"), ping_timeout=0.2).check_host("10.0.0.5")
    assert timed_out.status == DiagnosticStatus.FAILED.value
    assert "не завершилась" in timed_out.explanation
    assert timed_out.possible_cause is not None
    ok = NetworkDiagnostics(ping_probe=_Ping({"10.0.0.5"}, rtt=1.0)).check_host("10.0.0.5")
    assert ok.status == DiagnosticStatus.SUCCESS.value and ok.target == "10.0.0.5"


def test_probe_host_and_host_result_from_probe_share_icmp_result() -> None:
    diagnostics = NetworkDiagnostics(ping_probe=_Ping({"192.168.1.10"}), ping_timeout=0.2)
    probe = diagnostics.probe_host("192.168.1.10")
    assert probe.reachable and probe.response_time_ms == 4.25
    described = diagnostics.host_result_from_probe("192.168.1.10", probe, 17)
    assert described.status == DiagnosticStatus.SUCCESS.value and described.duration_ms == 17
    described_fail = diagnostics.host_result_from_probe("192.168.1.11", ProbeResult(False, None, "icmp"), 210)
    assert described_fail.status == DiagnosticStatus.FAILED.value
    with pytest.raises(ValueError):
        diagnostics.probe_host("bad")


def test_dns_servers_check_variants() -> None:
    connector = _Connector({("1.1.1.1", 53): 0, ("8.8.8.8", 53): 0})
    diagnostics = NetworkDiagnostics(connector=connector, tcp_timeout=0.2, proxy_detector=lambda: False)
    none = diagnostics.check_dns_servers([])
    assert none.status == DiagnosticStatus.WARNING.value and none.target == "—"
    assert connector.calls == []
    invalid = diagnostics.check_dns_servers(["not-ip", "999.1.1.1"])
    assert invalid.status == DiagnosticStatus.WARNING.value
    all_ok = diagnostics.check_dns_servers(["1.1.1.1", "8.8.8.8", "1.1.1.1"])
    assert all_ok.status == DiagnosticStatus.SUCCESS.value
    assert "2 из 2" in all_ok.summary and all_ok.target == "1.1.1.1, 8.8.8.8"
    assert all(call[1] == 53 for call in connector.calls)
    partial = diagnostics.check_dns_servers(["1.1.1.1", "9.9.9.9"])
    assert partial.status == DiagnosticStatus.WARNING.value
    assert "1 из 2" in partial.summary
    assert "9.9.9.9" in partial.explanation
    assert partial.possible_cause is not None
    failed = diagnostics.check_dns_servers(["9.9.9.9"])
    assert failed.status == DiagnosticStatus.FAILED.value
    assert "не ответили" in failed.summary
    assert "не доказывает" in failed.explanation


def test_domain_resolution_success_failure_and_timeout() -> None:
    resolver = _resolver_factory(_getaddrinfo_results("93.184.216.34", "93.184.216.34", "93.184.216.35"))
    ok = NetworkDiagnostics(resolver=resolver, dns_timeout=0.5).resolve_domain("Example.COM.")
    assert ok.check_type == DiagnosticCheckType.DNS_RESOLVE.value
    assert ok.target == "example.com"
    assert ok.status == DiagnosticStatus.SUCCESS.value
    assert "93.184.216.34" in ok.summary
    assert "93.184.216.35" in ok.explanation and "93.184.216.34" in ok.explanation
    assert resolver.calls == [("example.com", 443, socket.AF_INET, socket.SOCK_STREAM)]  # type: ignore[attr-defined]

    failing = NetworkDiagnostics(
        resolver=_resolver_factory([], error=socket.gaierror("name not known")), dns_timeout=0.5
    ).resolve_domain("missing.example")
    assert failing.status == DiagnosticStatus.FAILED.value
    assert "Не удалось разрешить" in failing.summary
    assert "name not known" in failing.explanation
    assert failing.possible_cause is not None

    empty = NetworkDiagnostics(resolver=_resolver_factory([]), dns_timeout=0.5).resolve_domain(
        "empty.example"
    )
    assert empty.status == DiagnosticStatus.FAILED.value

    slow = NetworkDiagnostics(
        resolver=_resolver_factory(_getaddrinfo_results("1.2.3.4"), delay=0.3), dns_timeout=0.05
    )
    timed = slow.resolve_domain("slow.example", timeout=0.02)
    assert timed.status == DiagnosticStatus.FAILED.value
    assert "время ожидания" in timed.summary
    assert timed.possible_cause is not None


def test_domain_resolution_length_limit_and_invalid_domains() -> None:
    many = _resolver_factory(_getaddrinfo_results(*[f"10.0.0.{index}" for index in range(1, 8)]))
    result = NetworkDiagnostics(resolver=many, dns_timeout=0.5).resolve_domain("many.example")
    assert result.status == DiagnosticStatus.SUCCESS.value
    assert "…" in result.explanation
    diagnostics = NetworkDiagnostics(resolver=_resolver_factory([]))
    for bad in ("", "192.168.1.1", "bad domain", "-bad.example"):
        with pytest.raises(ValueError):
            diagnostics.resolve_domain(bad)


def test_tcp_check_success_refused_timeout_other_and_domain() -> None:
    codes = {
        ("192.168.1.10", 443): 0,
        ("192.168.1.10", 80): errno.ECONNREFUSED,
        ("192.168.1.10", 22): errno.ETIMEDOUT,
        ("192.168.1.10", 8080): errno.EHOSTUNREACH,
        ("192.168.1.10", 9000): 12345,
    }
    connector = _Connector(codes)
    diagnostics = NetworkDiagnostics(connector=connector, tcp_timeout=0.4, proxy_detector=lambda: False)
    ok = diagnostics.check_tcp("192.168.1.10", "443")
    assert ok.status == DiagnosticStatus.SUCCESS.value and ok.target == "192.168.1.10:443"
    assert connector.calls[0] == ("192.168.1.10", 443, 0.4)
    refused = diagnostics.check_tcp("192.168.1.10", 80)
    assert refused.status == DiagnosticStatus.FAILED.value and "отклонено" in refused.summary
    timed = diagnostics.check_tcp("192.168.1.10", 22)
    assert timed.status == DiagnosticStatus.FAILED.value and "Нет ответа" in timed.summary
    other = diagnostics.check_tcp("192.168.1.10", 9000)
    assert "код 12345" in other.summary and other.possible_cause is not None

    resolver = _resolver_factory(_getaddrinfo_results("192.168.1.10"))
    by_name = NetworkDiagnostics(
        connector=connector,
        resolver=resolver,
        tcp_timeout=0.4,
        dns_timeout=0.5,
        proxy_detector=lambda: False,
    )
    resolved = by_name.check_tcp("example.com", 443)
    assert resolved.status == DiagnosticStatus.SUCCESS.value and resolved.target == "example.com:443"
    assert resolver.calls[0][0] == "example.com"  # type: ignore[attr-defined]
    unresolved = NetworkDiagnostics(
        connector=connector,
        resolver=_resolver_factory([], error=socket.gaierror("fail")),
        dns_timeout=0.5,
        proxy_detector=lambda: False,
    ).check_tcp("missing.example", 443)
    assert unresolved.status == DiagnosticStatus.FAILED.value and "разрешить" in unresolved.summary
    for bad_host, bad_port in (
        ("192.168.1.10", "0"),
        ("bad host", "80"),
        ("192.168.1.10", "70000"),
        ("", "80"),
    ):
        with pytest.raises(ValueError):
            diagnostics.check_tcp(bad_host, bad_port)


def test_proxy_interception_turns_tcp_and_dns_checks_into_warnings() -> None:
    connector = _Connector({("1.1.1.1", 53): 0, ("192.168.1.10", 443): 0})
    resolver = _resolver_factory(_getaddrinfo_results("192.168.1.10"))
    diagnostics = NetworkDiagnostics(
        connector=connector,
        resolver=resolver,
        tcp_timeout=0.2,
        dns_timeout=0.5,
        proxy_detector=lambda: True,
    )
    tcp = diagnostics.check_tcp("192.168.1.10", "443")
    assert tcp.status == DiagnosticStatus.WARNING.value
    assert tcp.target == "192.168.1.10:443"
    assert "прокси/VPN" in tcp.summary
    assert tcp.possible_cause and "прокси" in tcp.possible_cause
    dns = diagnostics.check_dns_servers(["1.1.1.1"])
    assert dns.status == DiagnosticStatus.WARNING.value
    assert "прокси/VPN" in dns.summary
    assert dns.target == "1.1.1.1"
    # Ни TCP-подключения, ни DNS-запросы не выполняются при обнаруженном перехвате.
    assert connector.calls == []
    assert resolver.calls == []  # type: ignore[attr-defined]
    # ICMP-проверки не зависят от перехвата TCP и продолжают работать.
    ping = NetworkDiagnostics(ping_probe=_Ping({"192.168.1.10"}), proxy_detector=lambda: True)
    assert ping.check_host("192.168.1.10").status == DiagnosticStatus.SUCCESS.value
