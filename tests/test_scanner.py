"""Тесты зондов и оркестратора сканирования (только изолированные тестовые двойники)."""

from __future__ import annotations

import errno
import subprocess
import threading

import pytest

from app.constants import SCAN_TCP_PORTS
from core.probes import (
    ArpUnavailableError,
    ScapyArpProbe,
    SystemArpTableReader,
    SystemPingProbe,
    TcpConnectProbe,
    WindowsSendArpProbe,
    clear_tcp_proxy_cache,
    decode_console_output,
    parse_arp_table_output,
    parse_ping_rtt_ms,
    tcp_connections_are_intercepted,
)
from core.scanner import NetworkScanner
from models.device import ScanMode, ScanStatus
from models.scan_result import ProbeResult, ScanPhase, ScanProgress
from tests.helpers import (
    FakeArpProbe,
    FakeArpTable,
    FakeHostnameResolver,
    FakePingProbe,
    FakeTcpProbe,
    make_interface,
    make_request,
)


# ------------------------------------------------------------------ probe helpers
def test_parse_ping_rtt_ms_supports_english_and_russian_outputs() -> None:
    assert parse_ping_rtt_ms("Reply from 192.168.1.1: bytes=32 time=4ms TTL=64") == 4.0
    assert parse_ping_rtt_ms("Reply from 192.168.1.1: bytes=32 time<1ms TTL=64") == 1.0
    assert parse_ping_rtt_ms("Ответ от 192.168.1.1: число байт=32 время=12мс TTL=64") == 12.0
    assert parse_ping_rtt_ms("time=2,5 ms") == 2.5
    assert parse_ping_rtt_ms("TTL=64 bytes=32") is None
    assert parse_ping_rtt_ms("") is None


def test_parse_arp_table_output_windows_and_posix() -> None:
    windows = """
Интерфейс: 192.168.10.232 --- 0x8
  Адрес в сети      Физический адрес      Тип
  192.168.10.1          d4-0d-ab-00-87-1c     динамический
  192.168.10.255        ff-ff-ff-ff-ff-ff     статический
  224.0.0.22            01-00-5e-00-00-16     статический
  192.168.10.50         01-00-5e-00-00-fb     статический
  bad-ip                aa-bb-cc-dd-ee-ff     динамический
"""
    parsed = parse_arp_table_output(windows)
    assert parsed == {"192.168.10.1": "D4:0D:AB:00:87:1C"}
    posix = "? (192.168.1.1) at b4:0e:de:39:1a:70 [ether] on eth0\n? (192.168.1.2) at <incomplete> on eth0"
    assert parse_arp_table_output(posix) == {"192.168.1.1": "B4:0E:DE:39:1A:70"}
    assert parse_arp_table_output("") == {}


def test_decode_console_output_handles_empty_and_bytes() -> None:
    assert decode_console_output(b"") == ""
    assert "Reply" in decode_console_output(b"Reply from host")


def test_system_ping_probe_builds_safe_commands_and_parses_result() -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout=b"Reply: time=4ms TTL=64", stderr=b"")

    probe = SystemPingProbe(timeout=0.5, ping_executable="ping", platform="win32", runner=runner)
    result = probe.probe("192.168.1.1")
    assert result == ProbeResult(True, 4.0, "icmp")
    command, kwargs = calls[0]
    assert command == ["ping", "-n", "1", "-w", "500", "-4", "192.168.1.1"]
    assert kwargs["shell"] is False
    assert kwargs["check"] is False
    assert kwargs["timeout"] == 2.0
    assert "creationflags" in kwargs

    linux_calls: list[list[str]] = []

    def linux_runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        linux_calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=b"64 bytes from host: time=1.25 ms", stderr=b"")

    linux_probe = SystemPingProbe(timeout=0.5, ping_executable="ping", platform="linux", runner=linux_runner)
    assert linux_probe.probe("10.0.0.1", timeout=0.5).response_time_ms == 1.2
    assert linux_calls[0] == ["ping", "-c", "1", "-W", "1", "10.0.0.1"]


def test_system_ping_probe_handles_failures_timeouts_and_cancel() -> None:
    def failing(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(command, 1, stdout=b"Request timed out", stderr=b"")

    probe = SystemPingProbe(timeout=0.2, ping_executable="ping", platform="win32", runner=failing)
    assert probe.probe("192.168.1.2") == ProbeResult(False, None, "icmp")

    def timing_out(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(command, 1.0)

    timed = SystemPingProbe(timeout=0.2, ping_executable="ping", platform="win32", runner=timing_out)
    result = timed.probe("192.168.1.3")
    assert not result.reachable and result.error == "timeout"

    def missing(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise FileNotFoundError("ping not found")

    broken = SystemPingProbe(timeout=0.2, ping_executable="ping", platform="win32", runner=missing)
    assert not broken.probe("192.168.1.4").reachable

    cancel_event = threading.Event()
    cancel_event.set()
    called = {"runner": False}

    def never(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        called["runner"] = True
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

    canceled = SystemPingProbe(timeout=0.2, ping_executable="ping", platform="win32", runner=never)
    res = canceled.probe("192.168.1.5", cancel_event=cancel_event)
    assert not res.reachable and res.error == "cancelled"
    assert called["runner"] is False
    with pytest.raises(ValueError):
        probe.probe("not-an-ip")


def test_arp_table_reader_uses_fixed_command_and_handles_errors(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        captured["command"] = command
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(
            command, 0, stdout=b"  192.168.1.1          b4-0e-de-39-1a-70     dynamic\n", stderr=b""
        )

    monkeypatch.setattr("core.probes.subprocess.run", fake_run)
    reader = SystemArpTableReader(arp_executable="arp")
    assert reader.read() == {"192.168.1.1": "B4:0E:DE:39:1A:70"}
    assert captured["command"] == ["arp", "-a"]
    assert captured["kwargs"]["shell"] is False  # type: ignore[index]

    def failing(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise OSError("arp missing")

    monkeypatch.setattr("core.probes.subprocess.run", failing)
    assert SystemArpTableReader().read() == {}


def test_scapy_probe_refuses_without_availability_and_handles_empty_targets() -> None:
    probe = ScapyArpProbe()
    assert probe.probe("Wi-Fi", [], 0.1) == []
    probe.is_available = lambda: False  # type: ignore[method-assign]
    with pytest.raises(ArpUnavailableError):
        probe.probe("Wi-Fi", ["192.168.1.1"], 0.1)


class _FakeSocket:
    def __init__(self, codes: dict[int, int], log: list[int]) -> None:
        self._codes = codes
        self._log = log
        self._port = 0

    def __enter__(self) -> _FakeSocket:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def settimeout(self, timeout: float) -> None:
        self.timeout = timeout

    def connect_ex(self, address: tuple[str, int]) -> int:
        self._port = address[1]
        self._log.append(self._port)
        return self._codes.get(self._port, errno.ETIMEDOUT)


def test_tcp_probe_open_refused_timeout_and_cancel(monkeypatch) -> None:
    log: list[int] = []
    codes = {80: 0, 443: errno.ECONNREFUSED, 22: errno.ETIMEDOUT, 445: errno.EHOSTUNREACH}
    monkeypatch.setattr("core.probes.socket.socket", lambda *_a, **_k: _FakeSocket(codes, log))
    probe = TcpConnectProbe(timeout=0.1)
    outcome = probe.probe_ports("192.168.1.10", [80, 443, 22, 445])
    assert outcome.reachable is True
    assert outcome.open_ports == (80,)
    assert outcome.response_time_ms is not None and outcome.response_time_ms >= 0
    assert log == [80, 443, 22, 445]

    # Отказ (RST) тоже доказывает доступность узла, даже если открытых портов нет.
    log.clear()
    refused_only = TcpConnectProbe(timeout=0.1).probe_ports("192.168.1.10", [443, 22])
    assert refused_only.reachable is True and refused_only.open_ports == ()

    log.clear()
    none_reachable = TcpConnectProbe(timeout=0.1).probe_ports("192.168.1.10", [22, 445])
    assert none_reachable.reachable is False and none_reachable.open_ports == ()

    log.clear()
    cancel = threading.Event()
    cancel.set()
    canceled = TcpConnectProbe(timeout=0.1).probe_ports("192.168.1.10", [80, 443], cancel_event=cancel)
    assert canceled.reachable is False and log == []


def test_tcp_probe_handles_socket_errors(monkeypatch) -> None:
    class _BrokenSocket(_FakeSocket):
        def connect_ex(self, address: tuple[str, int]) -> int:
            raise OSError(errno.ENETUNREACH, "network unreachable")

    monkeypatch.setattr("core.probes.socket.socket", lambda *_a, **_k: _BrokenSocket({}, []))
    outcome = TcpConnectProbe(timeout=0.1).probe_ports("192.168.1.10", [80, 443])
    assert outcome.reachable is False


# --------------------------------------------------------------------- scanner
def _scanner(config, **kwargs) -> NetworkScanner:
    defaults = {
        "arp_probe": FakeArpProbe(),
        "ping_probe": FakePingProbe(),
        "tcp_probe": FakeTcpProbe(),
        "arp_table_reader": FakeArpTable(),
        "hostname_resolver": FakeHostnameResolver(),
        # Тесты не должны зависеть от реального прокси и Windows SendARP.
        "tcp_intercepted_check": lambda: False,
        "arp_candidate_verifier": lambda _targets: {},
    }
    defaults.update(kwargs)
    return NetworkScanner(config, **defaults)


def test_fast_scan_uses_real_arp_answers_only(config) -> None:
    targets = ("192.168.10.1", "192.168.10.2", "192.168.10.3", "192.168.10.4", "192.168.10.5", "192.168.10.6")
    arp = FakeArpProbe(
        {"192.168.10.1": "D4:0D:AB:00:87:1C", "192.168.10.4": "B4-0E-DE-39-1A-70"},
        available=True,
    )
    ping = FakePingProbe({"192.168.10.2", "192.168.10.5"})
    tcp = FakeTcpProbe({"192.168.10.3"})
    table = FakeArpTable({"192.168.10.9": "AA:BB:CC:DD:EE:FF"})
    resolver = FakeHostnameResolver({"192.168.10.1": "router.lan", "192.168.10.4": "pc.lan"})
    scanner = _scanner(
        config,
        arp_probe=arp,
        ping_probe=ping,
        tcp_probe=tcp,
        arp_table_reader=table,
        hostname_resolver=resolver,
    )
    progress: list[ScanProgress] = []
    found = []
    result = scanner.scan(
        make_request(targets, mode=ScanMode.FAST),
        progress_callback=progress.append,
        host_callback=found.append,
    )
    assert result.status == ScanStatus.COMPLETED.value
    assert result.arp_used is True and result.warnings == ()
    assert result.checked_count == 6 and result.total_count == 6
    assert [(host.ip_address, host.mac_address, host.discovery_method) for host in result.hosts] == [
        ("192.168.10.1", "D4:0D:AB:00:87:1C", "arp"),
        ("192.168.10.4", "B4:0E:DE:39:1A:70", "arp"),
    ]
    assert [host.hostname for host in result.hosts] == ["router.lan", "pc.lan"]
    assert ping.calls == [] and tcp.calls == []
    assert [len(call[1]) for call in arp.calls] == [4, 2]
    assert all(call[0] == "Wi-Fi" and call[2] == config.scan_arp_timeout for call in arp.calls)
    assert table.calls == 1 and sorted(resolver.calls) == ["192.168.10.1", "192.168.10.4"]
    assert len(found) == 2
    assert progress[-1].phase == ScanPhase.DONE and progress[-1].percent == 100
    percents = [item.percent for item in progress]
    assert percents == sorted(percents)
    assert progress[0].phase == ScanPhase.PREPARING


def test_fast_scan_falls_back_to_icmp_without_arp_and_enriches_from_arp_table(config) -> None:
    targets = ("192.168.10.1", "192.168.10.2", "192.168.10.3")
    arp = FakeArpProbe(available=False)
    ping = FakePingProbe({"192.168.10.1", "192.168.10.3"})
    table = FakeArpTable({"192.168.10.1": "d4-0d-ab-00-87-1c"})
    scanner = _scanner(
        config,
        arp_probe=arp,
        ping_probe=ping,
        tcp_probe=FakeTcpProbe(),
        arp_table_reader=table,
        arp_available=lambda: False,
    )
    result = scanner.scan(make_request(targets, mode=ScanMode.FAST))
    assert result.status == ScanStatus.COMPLETED.value
    assert result.arp_used is False
    assert any("ARP-сканирование недоступно" in warning for warning in result.warnings)
    assert arp.calls == []
    assert sorted(call[0] for call in ping.calls) == list(targets)
    assert [(host.ip_address, host.mac_address, host.hostname) for host in result.hosts] == [
        ("192.168.10.1", "D4:0D:AB:00:87:1C", None),
        ("192.168.10.3", None, None),
    ]
    assert table.calls == 1


def test_arp_failure_mid_scan_falls_back_for_remaining_targets(config) -> None:
    targets = ("192.168.10.1", "192.168.10.2", "192.168.10.3", "192.168.10.4", "192.168.10.5")
    arp = FakeArpProbe(available=True, raise_unavailable=True)
    ping = FakePingProbe(set(targets))
    scanner = _scanner(config, arp_probe=arp, ping_probe=ping)
    result = scanner.scan(make_request(targets, mode=ScanMode.FAST))
    assert result.status == ScanStatus.COMPLETED.value
    assert result.arp_used is False
    assert any("ARP-зонд недоступен" in warning for warning in result.warnings)
    assert {host.ip_address for host in result.hosts} == set(targets)
    assert all(host.discovery_method == "icmp" for host in result.hosts)
    assert len(arp.calls) == 1
    assert len(ping.calls) == len(targets)


def test_extended_scan_combines_arp_icmp_tcp_and_skips_resolved_hosts(config) -> None:
    targets = ("192.168.10.1", "192.168.10.2", "192.168.10.3", "192.168.10.4")
    arp = FakeArpProbe({"192.168.10.1": "D4:0D:AB:00:87:1C"}, available=True)
    ping = FakePingProbe({"192.168.10.2", "10.0.0.9"})
    ping.errors.add("192.168.10.4")
    tcp = FakeTcpProbe(
        {"192.168.10.3", "192.168.10.4"},
        open_ports={"192.168.10.3": (80, 443)},
        errors={"192.168.10.4"},
    )
    scanner = _scanner(config, arp_probe=arp, ping_probe=ping, tcp_probe=tcp)
    result = scanner.scan(make_request(targets, mode=ScanMode.EXTENDED))
    assert result.status == ScanStatus.COMPLETED.value
    by_ip = {host.ip_address: host for host in result.hosts}
    assert by_ip["192.168.10.1"].discovery_method == "arp"
    assert by_ip["192.168.10.2"].discovery_method == "icmp"
    assert by_ip["192.168.10.3"].discovery_method == "tcp"
    assert by_ip["192.168.10.3"].open_ports == (80, 443)
    assert "192.168.10.4" not in by_ip
    assert sorted(call[0] for call in ping.calls) == ["192.168.10.2", "192.168.10.3", "192.168.10.4"]
    assert sorted(call[0] for call in tcp.calls) == ["192.168.10.3", "192.168.10.4"]
    # Ограниченный список портов и тайм-аут из конфигурации.
    assert all(call[1] == SCAN_TCP_PORTS for call in tcp.calls)
    assert all(len(call[1]) <= 8 for call in tcp.calls)
    assert all(call[2] == config.scan_tcp_timeout for call in tcp.calls)
    assert arp.chunks == 1


def test_extended_scan_outside_local_subnet_does_not_call_arp(config) -> None:
    interface = make_interface()
    targets = ("10.0.0.1", "10.0.0.2")
    arp = FakeArpProbe({"10.0.0.1": "AA:BB:CC:DD:EE:FF"}, available=True)
    ping = FakePingProbe({"10.0.0.2"})
    scanner = _scanner(config, arp_probe=arp, ping_probe=ping)
    request = make_request(targets, interface=interface, mode=ScanMode.EXTENDED)
    result = scanner.scan(request)
    assert arp.calls == []
    assert result.arp_used is False
    assert [(host.ip_address, host.discovery_method) for host in result.hosts] == [("10.0.0.2", "icmp")]


def test_hostname_and_arp_table_failures_do_not_abort_scan(config) -> None:
    targets = ("192.168.10.1",)
    scanner = _scanner(
        config,
        arp_probe=FakeArpProbe(available=False),
        ping_probe=FakePingProbe({"192.168.10.1"}),
        arp_table_reader=FakeArpTable(error=OSError("arp failed")),
        hostname_resolver=FakeHostnameResolver(error=True),
        arp_available=lambda: False,
    )
    result = scanner.scan(make_request(targets, mode=ScanMode.FAST))
    assert result.status == ScanStatus.COMPLETED.value
    assert len(result.hosts) == 1 and result.hosts[0].hostname is None


def test_scan_cancellation_keeps_partial_results_and_stops_early(config) -> None:
    targets = tuple(f"192.168.10.{index}" for index in range(1, 9))
    arp = FakeArpProbe(dict.fromkeys(targets[:4], "D4:0D:AB:00:87:1C"), available=True)
    ping = FakePingProbe()
    cancel = threading.Event()
    progress: list[ScanProgress] = []

    def on_progress(item: ScanProgress) -> None:
        progress.append(item)
        if item.checked >= 4 and item.phase == ScanPhase.ARP and not cancel.is_set():
            cancel.set()

    scanner = _scanner(config, arp_probe=arp, ping_probe=ping)
    result = scanner.scan(
        make_request(targets, mode=ScanMode.FAST), progress_callback=on_progress, cancel_event=cancel
    )
    assert result.status == ScanStatus.CANCELLED.value
    assert result.checked_count == 4 and result.total_count == 8
    assert {host.ip_address for host in result.hosts} == set(targets[:4])
    assert len(arp.calls) == 1
    assert ping.calls == []
    assert progress[-1].phase == ScanPhase.DONE and progress[-1].percent == 50


def test_pre_cancelled_scan_returns_cancelled_without_probe_calls(config) -> None:
    cancel = threading.Event()
    cancel.set()
    arp = FakeArpProbe({"192.168.10.1": "D4:0D:AB:00:87:1C"})
    ping = FakePingProbe({"192.168.10.1"})
    scanner = _scanner(config, arp_probe=arp, ping_probe=ping, arp_available=lambda: False)
    result = scanner.scan(
        make_request(("192.168.10.1", "192.168.10.2"), mode=ScanMode.FAST), cancel_event=cancel
    )
    assert result.status == ScanStatus.CANCELLED.value
    assert result.hosts == () and result.checked_count == 0
    assert arp.calls == [] and ping.calls == []


def test_scan_with_no_responses_completes_with_empty_result(config) -> None:
    scanner = _scanner(
        config,
        arp_probe=FakeArpProbe(available=True),
        ping_probe=FakePingProbe(),
        tcp_probe=FakeTcpProbe(),
    )
    result = scanner.scan(make_request(("192.168.10.1", "192.168.10.2"), mode=ScanMode.EXTENDED))
    assert result.status == ScanStatus.COMPLETED.value
    assert result.hosts == ()
    assert result.checked_count == 2


def test_scan_empty_targets_is_rejected(config) -> None:
    scanner = _scanner(config)
    request = make_request(("192.168.10.1",))
    object.__setattr__(request, "targets", ())
    with pytest.raises(ValueError):
        scanner.scan(request)


def test_arp_probe_property_reports_availability(config) -> None:
    assert _scanner(config, arp_available=lambda: True).arp_available is True
    assert _scanner(config, arp_available=lambda: False).arp_available is False
    assert _scanner(config, arp_available=lambda: (_ for _ in ()).throw(OSError("x"))).arp_available is False


# ------------------------------------------------------ proxy/VPN TCP guard
def test_tcp_proxy_detection_caches_and_can_be_forced(monkeypatch) -> None:
    calls: list[tuple[str, int, float]] = []

    def fake_connect(ip: str, port: int, timeout: float) -> int:
        calls.append((ip, port, timeout))
        return 0 if ip == "192.0.2.1" else errno.ETIMEDOUT

    monkeypatch.setattr("core.probes.tcp_connect_once", fake_connect)
    clear_tcp_proxy_cache()
    try:
        assert tcp_connections_are_intercepted() is True
        assert calls == [("192.0.2.1", 80, 0.3)]
        calls.clear()
        # Повторный вызов в пределах TTL не выполняет новых подключений.
        assert tcp_connections_are_intercepted() is True
        assert calls == []
        # force=True игнорирует кэш; при отсутствии перехвата проверяются оба адреса TEST-NET.
        monkeypatch.setattr("core.probes.tcp_connect_once", lambda ip, port, timeout: errno.ETIMEDOUT)
        assert tcp_connections_are_intercepted(force=True) is False
        assert calls == []
        clear_tcp_proxy_cache()
        assert tcp_connections_are_intercepted() is False
    finally:
        clear_tcp_proxy_cache()


def test_scan_marks_tcp_disabled_when_proxy_check_triggers_during_scan(config, monkeypatch) -> None:
    calls: list[tuple[str, int, float]] = []

    def fake_connect(ip: str, port: int, timeout: float) -> int:
        calls.append((ip, port, timeout))
        return 0 if ip == "192.0.2.1" else errno.ETIMEDOUT

    monkeypatch.setattr("core.probes.tcp_connect_once", fake_connect)
    clear_tcp_proxy_cache()
    try:
        tcp = FakeTcpProbe({"192.168.10.2"}, open_ports={"192.168.10.2": (80, 443)})
        scanner = _scanner(
            config,
            arp_probe=FakeArpProbe(available=False),
            ping_probe=FakePingProbe({"192.168.10.1"}),
            tcp_probe=tcp,
            arp_available=lambda: False,
            tcp_intercepted_check=None,
        )
        scanner._tcp_intercepted_check = tcp_connections_are_intercepted
        result = scanner.scan(make_request(("192.168.10.1", "192.168.10.2"), mode=ScanMode.EXTENDED))
        assert tcp.calls == []
        assert [(host.ip_address, host.discovery_method) for host in result.hosts] == [
            ("192.168.10.1", "icmp")
        ]
        assert any("прокси/VPN" in warning for warning in result.warnings)
        assert calls and calls[0][0] == "192.0.2.1"
    finally:
        clear_tcp_proxy_cache()


def test_extended_scan_skips_tcp_when_proxy_detected(config) -> None:
    targets = ("192.168.10.1", "192.168.10.2", "192.168.10.3")
    tcp = FakeTcpProbe({"192.168.10.2", "192.168.10.3"}, open_ports={"192.168.10.2": (80, 443)})
    scanner = _scanner(
        config,
        arp_probe=FakeArpProbe(available=False),
        ping_probe=FakePingProbe({"192.168.10.1"}),
        tcp_probe=tcp,
        arp_available=lambda: False,
        tcp_intercepted_check=lambda: True,
    )
    result = scanner.scan(make_request(targets, mode=ScanMode.EXTENDED))
    assert result.status == ScanStatus.COMPLETED.value
    assert [(host.ip_address, host.discovery_method) for host in result.hosts] == [("192.168.10.1", "icmp")]
    assert tcp.calls == []
    assert any("TCP-проверки отключены" in warning for warning in result.warnings)
    assert any("прокси/VPN" in warning for warning in result.warnings)
    assert result.arp_used is False


# ------------------------------------------------- ARP-table candidate discovery
def test_windows_sendarp_probe_verifies_candidates_and_filters_invalid() -> None:
    calls: list[str] = []

    def resolver(ip: str) -> tuple[int, str | None]:
        calls.append(ip)
        if ip == "192.168.10.5":
            return 0, "aa-bb-cc-dd-ee-05"
        if ip == "192.168.10.6":
            return 67, None
        if ip == "192.168.11.7":
            return 0, "01:00:5e:00:00:fb"  # multicast-бит — не MAC устройства
        if ip == "192.168.11.8":
            return 0, "not-a-mac"
        return 67, None

    probe = WindowsSendArpProbe(resolver=resolver)
    assert probe.is_available() is True
    assert probe.verify(
        [
            "192.168.10.5",
            "192.168.10.5",
            "bad-ip",
            "10.0.0.1",
            "192.168.10.6",
            "192.168.11.7",
            "192.168.11.8",
        ]
    ) == {"192.168.10.5": "AA:BB:CC:DD:EE:05"}
    assert sorted(calls) == [
        "10.0.0.1",
        "192.168.10.5",
        "192.168.10.6",
        "192.168.11.7",
        "192.168.11.8",
    ]
    assert probe.verify([]) == {}

    def flaky(ip: str) -> tuple[int, str | None]:
        if ip == "192.168.11.9":
            raise OSError("SendARP failed")
        return 0, "AA:BB:CC:DD:EE:0A"

    fallback = WindowsSendArpProbe(resolver=flaky)
    assert fallback.verify(["192.168.11.9", "192.168.11.10"]) == {"192.168.11.10": "AA:BB:CC:DD:EE:0A"}
    cancelled = threading.Event()
    cancelled.set()
    assert fallback.verify(["192.168.11.10"], cancel_event=cancelled) == {}

    unavailable = WindowsSendArpProbe()
    unavailable._iphlpapi = None
    assert unavailable.is_available() is False
    assert unavailable.verify(["192.168.11.10"]) == {}


def test_fast_icmp_fallback_adds_verified_arp_table_devices(config) -> None:
    targets = ("192.168.10.1", "192.168.10.2", "192.168.10.3", "192.168.10.4")
    table = FakeArpTable(
        {
            "192.168.10.1": "d4-0d-ab-00-87-1c",
            "192.168.10.2": "aa-bb-cc-dd-ee-02",
            "192.168.10.3": "aa-bb-cc-dd-ee-03",
            "192.168.10.99": "aa-bb-cc-dd-ee-99",
        }
    )
    verified_calls: list[tuple[str, ...]] = []

    def verifier(items) -> dict[str, str]:
        verified_calls.append(tuple(items))
        return {
            "192.168.10.2": "aa-bb-cc-dd-ee-02",
            "192.168.10.99": "aa-bb-cc-dd-ee-99",  # вне диапазона — должен игнорироваться
        }

    resolver = FakeHostnameResolver({"192.168.10.2": "phone.lan"})
    scanner = _scanner(
        config,
        arp_probe=FakeArpProbe(available=False),
        ping_probe=FakePingProbe({"192.168.10.1"}),
        arp_table_reader=table,
        arp_candidate_verifier=verifier,
        hostname_resolver=resolver,
        arp_available=lambda: False,
    )
    result = scanner.scan(make_request(targets, mode=ScanMode.FAST))
    assert result.status == ScanStatus.COMPLETED.value
    assert verified_calls == [("192.168.10.2", "192.168.10.3")]
    by_ip = {host.ip_address: host for host in result.hosts}
    assert set(by_ip) == {"192.168.10.1", "192.168.10.2"}
    assert by_ip["192.168.10.1"].discovery_method == "icmp"
    assert by_ip["192.168.10.1"].mac_address == "D4:0D:AB:00:87:1C"
    phone = by_ip["192.168.10.2"]
    assert phone.discovery_method == "arp" and phone.mac_address == "AA:BB:CC:DD:EE:02"
    assert phone.response_time_ms is None and phone.hostname == "phone.lan"
    assert table.calls == 1
    assert sorted(resolver.calls) == ["192.168.10.1", "192.168.10.2"]


def test_arp_candidates_rejected_or_failing_verifier_are_not_added(config) -> None:
    targets = ("192.168.10.1", "192.168.10.2")
    table = FakeArpTable({"192.168.10.1": "D4:0D:AB:00:87:1C", "192.168.10.2": "AA:BB:CC:DD:EE:02"})
    rejected = _scanner(
        config,
        arp_probe=FakeArpProbe(available=False),
        ping_probe=FakePingProbe({"192.168.10.1"}),
        arp_table_reader=table,
        arp_available=lambda: False,
        arp_candidate_verifier=lambda _items: {},
    )
    result = rejected.scan(make_request(targets, mode=ScanMode.FAST))
    assert [host.ip_address for host in result.hosts] == ["192.168.10.1"]

    def broken(_items):
        raise OSError("SendARP failed")

    failing = _scanner(
        config,
        arp_probe=FakeArpProbe(available=False),
        ping_probe=FakePingProbe({"192.168.10.1"}),
        arp_table_reader=FakeArpTable(table.table),
        arp_available=lambda: False,
        arp_candidate_verifier=broken,
    )
    result2 = failing.scan(make_request(targets, mode=ScanMode.FAST))
    assert result2.status == ScanStatus.COMPLETED.value
    assert [host.ip_address for host in result2.hosts] == ["192.168.10.1"]


def test_arp_table_extra_entries_ignored_when_arp_probe_works(config) -> None:
    verifier_calls: list[tuple[str, ...]] = []
    scanner = _scanner(
        config,
        arp_probe=FakeArpProbe({"192.168.10.1": "D4:0D:AB:00:87:1C"}, available=True),
        arp_table_reader=FakeArpTable({"192.168.10.2": "AA:BB:CC:DD:EE:02"}),
        arp_candidate_verifier=lambda items: verifier_calls.append(tuple(items)) or {},
    )
    result = scanner.scan(make_request(("192.168.10.1", "192.168.10.2"), mode=ScanMode.FAST))
    assert result.arp_used is True
    assert [host.ip_address for host in result.hosts] == ["192.168.10.1"]
    assert verifier_calls == []


def test_arp_candidate_verification_is_capped(config) -> None:
    targets = tuple(f"192.168.10.{index}" for index in range(1, 61))
    table = FakeArpTable({ip: f"AA:BB:CC:DD:EE:{index:02X}" for index, ip in enumerate(targets, start=1)})
    verified_calls: list[tuple[str, ...]] = []

    def verifier(items) -> dict[str, str]:
        verified_calls.append(tuple(items))
        return {}

    scanner = _scanner(
        config,
        arp_probe=FakeArpProbe(available=False),
        ping_probe=FakePingProbe(),
        arp_table_reader=table,
        arp_available=lambda: False,
        arp_candidate_verifier=verifier,
    )
    scanner.scan(make_request(targets, mode=ScanMode.FAST))
    assert len(verified_calls) == 1
    assert len(verified_calls[0]) == 48
    assert verified_calls[0][0] == "192.168.10.1" and verified_calls[0][-1] == "192.168.10.48"
