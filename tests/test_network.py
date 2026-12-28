"""Тесты интерфейсов, диапазонов, OUI, топологии и вспомогательных разборов."""

from __future__ import annotations

import socket
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from app.config import AppConfig
from app.constants import MAX_TCP_PORTS
from core.network_interface import (
    AdapterConfig,
    NetworkInterfaceProvider,
    is_virtual_adapter,
    parse_registry_values,
)
from core.network_manager import NetworkManager, interface_score
from core.oui_database import OuiDatabase
from core.topology_manager import TopologyNodeSpec, compute_topology_layout
from models.device import ScanMode
from models.network import RangeTooLargeError, RangeValidationError
from models.scan_result import ScanRequest
from tests.helpers import make_interface


def _static_provider(
    interfaces: list[tuple[str, str, int, str | None, bool, bool, str, str, tuple[str, ...]]],
):
    """(name, ip, prefix, gateway, up, virtual, mac, label, dns) -> StaticProvider."""
    items = [
        make_interface(
            name,
            ipv4=ip,
            prefix=prefix,
            gateway=gateway,
            is_up=up,
            is_virtual=virtual,
            mac=mac,
            description=label,
            dns=dns,
        )
        for name, ip, prefix, gateway, up, virtual, mac, label, dns in interfaces
    ]

    class _Provider:
        def list_interfaces(self, *, force: bool = False):
            return list(items)

    return _Provider()


# --------------------------------------------------------------------- provider
def test_registry_adapter_config_parsing_handles_dhcp_static_and_empty_values() -> None:
    dhcp = parse_registry_values(
        {
            "DhcpIPAddress": "192.168.10.232",
            "IPAddress": ["169.254.1.1"],
            "DhcpDefaultGateway": ["192.168.10.1", "0.0.0.0"],
            "DhcpNameServer": "192.168.10.1 8.8.8.8",
            "NameServer": "",
        },
        "Intel Wi-Fi",
    )
    assert set(dhcp) == {"192.168.10.232"}
    assert dhcp["192.168.10.232"].gateway == "192.168.10.1"
    assert dhcp["192.168.10.232"].dns_servers == ("192.168.10.1", "8.8.8.8")
    assert dhcp["192.168.10.232"].description == "Intel Wi-Fi"

    static = parse_registry_values(
        {
            "DhcpIPAddress": "0.0.0.0",
            "IPAddress": ["10.0.0.5", "10.0.0.6"],
            "DefaultGateway": ["10.0.0.1", ""],
            "NameServer": "1.1.1.1, fec0::1",
        },
        "Ethernet",
    )
    assert set(static) == {"10.0.0.5", "10.0.0.6"}
    assert static["10.0.0.5"].gateway == "10.0.0.1"
    assert static["10.0.0.5"].dns_servers == ("1.1.1.1",)

    no_gateway = parse_registry_values({"IPAddress": "192.168.1.5", "DefaultGateway": ["", "0.0.0.0"]})
    assert no_gateway["192.168.1.5"].gateway is None
    assert no_gateway["192.168.1.5"].dns_servers == ()
    assert parse_registry_values({}) == {}
    assert parse_registry_values({"DhcpIPAddress": "not-an-ip"}) == {}
    # Ветка только с DNS-сервером (без IPv4-адреса) не создаёт фиктивный интерфейс.
    assert parse_registry_values({"NameServer": "10.6.7.2"}) == {}


@pytest.mark.parametrize(
    ("name", "description", "expected"),
    [
        ("Беспроводная сеть", "Intel(R) Wi-Fi 6 AX200", False),
        ("Ethernet", "Realtek PCIe GbE Family Controller", False),
        ("happ-default-tun", "SocksTunnel Tunnel", True),
        ("vEthernet (WSL)", "Hyper-V Virtual Ethernet Adapter", True),
        ("VPN", "WireGuard Tunnel", True),
        ("Беспроводная сеть 2", "Microsoft Wi-Fi Direct Virtual Adapter", True),
        ("Подключение по локальной сети* 1", "Microsoft Wi-Fi Direct Virtual Adapter #2", True),
        ("Ethernet 2", "Realtek USB GbE Family Controller", False),
        ("Tailscale", "", True),
        ("Local Area Connection", "TAP-Windows Adapter V9", True),
        ("Bluetooth", "Bluetooth Device (Personal Area Network)", True),
    ],
)
def test_virtual_adapter_detection(name: str, description: str, expected: bool) -> None:
    assert is_virtual_adapter(name, description) is expected


def test_interface_provider_combines_psutil_and_adapter_configs() -> None:
    _ip_entries, _ip_stat = [], []
    addrs = {
        "Wi-Fi": [
            SimpleNamespace(family=psutil.AF_LINK, address="B4-0E-DE-39-1A-70", netmask=None),
            SimpleNamespace(family=socket.AF_INET, address="192.168.10.232", netmask="255.255.255.0"),
        ],
        "tun0": [
            SimpleNamespace(family=psutil.AF_LINK, address="00-11-22-33-44-55", netmask=None),
            SimpleNamespace(family=socket.AF_INET, address="10.6.7.1", netmask="255.255.255.252"),
        ],
        "Wi-Fi Direct": [
            SimpleNamespace(family=psutil.AF_LINK, address="B6-0E-DE-39-1A-70", netmask=None),
            SimpleNamespace(family=socket.AF_INET, address="169.254.125.112", netmask="255.255.0.0"),
        ],
        "Bad": [
            SimpleNamespace(family=socket.AF_INET, address="not-an-ip", netmask="255.0.0.0"),
        ],
        "IPv6 only": [
            SimpleNamespace(family=socket.AF_LINK, address="00-11-22-33-44-66", netmask=None),
        ],
    }
    stats = {
        "Wi-Fi": SimpleNamespace(isup=True, speed=300, mtu=1500),
        "tun0": SimpleNamespace(isup=True, speed=100000, mtu=65535),
        "Wi-Fi Direct": SimpleNamespace(isup=False, speed=0, mtu=1500),
    }
    configs = {
        "192.168.10.232": AdapterConfig("192.168.10.1", ("192.168.10.1",), "Intel(R) Wi-Fi 6 AX200"),
        "10.6.7.1": AdapterConfig("10.6.7.2", ("10.6.7.2",), "SocksTunnel Tunnel"),
    }
    calls = {"config": 0}
    provider = NetworkInterfaceProvider(
        cache_ttl=0.0,
        config_loader=lambda: calls.__setitem__("config", calls["config"] + 1) or configs,
        addrs_loader=lambda: addrs,
        stats_loader=lambda: stats,
    )
    interfaces = {item.name: item for item in provider.list_interfaces(force=True)}
    assert "IPv6 only" not in interfaces
    assert "Bad" not in interfaces
    wifi = interfaces["Wi-Fi"]
    assert wifi.ipv4 == "192.168.10.232"
    assert wifi.prefix_length == 24
    assert wifi.netmask == "255.255.255.0"
    assert wifi.mac_address == "B4:0E:DE:39:1A:70"
    assert wifi.gateway == "192.168.10.1"
    assert wifi.dns_servers == ("192.168.10.1",)
    assert wifi.description == "Intel(R) Wi-Fi 6 AX200"
    assert wifi.is_up and not wifi.is_virtual and not wifi.is_loopback
    assert wifi.speed_mbps == 300 and wifi.mtu == 1500
    assert wifi.cidr == "192.168.10.0/24"
    assert wifi.contains("192.168.10.1") and not wifi.contains("192.168.11.1")
    tunnel = interfaces["tun0"]
    assert tunnel.is_virtual and tunnel.prefix_length == 30
    direct = interfaces["Wi-Fi Direct"]
    assert not direct.is_up and direct.is_virtual


def test_interface_provider_caches_results() -> None:
    calls = {"addrs": 0}

    def addrs_loader():
        calls["addrs"] += 1
        entries, _ = (
            [
                SimpleNamespace(family=psutil.AF_LINK, address="B4-0E-DE-39-1A-70", netmask=None),
                SimpleNamespace(family=socket.AF_INET, address="192.168.1.5", netmask="255.255.255.0"),
            ],
            None,
        )
        return {"Ethernet": entries}

    def stats_loader():
        return {"Ethernet": SimpleNamespace(isup=True, speed=1000, mtu=1500)}

    provider = NetworkInterfaceProvider(
        cache_ttl=60.0,
        config_loader=dict,
        addrs_loader=addrs_loader,
        stats_loader=stats_loader,
    )
    first = provider.list_interfaces()
    second = provider.list_interfaces()
    third = provider.list_interfaces(force=True)
    assert [item.ipv4 for item in first] == ["192.168.1.5"]
    assert second == first
    assert third == first
    assert calls["addrs"] == 2


# ------------------------------------------------------------------ network manager
def test_primary_interface_prefers_physical_network_over_tunnel() -> None:
    provider = _static_provider(
        [
            ("tun0", "10.6.7.1", 30, "10.6.7.2", True, True, None, "SocksTunnel Tunnel", ("10.6.7.2",)),
            (
                "Wi-Fi",
                "192.168.10.232",
                24,
                "192.168.10.1",
                True,
                False,
                "B4:0E:DE:39:1A:70",
                "Intel Wi-Fi",
                ("192.168.10.1",),
            ),
            ("Wi-Fi Direct", "169.254.125.112", 16, None, False, True, None, "Microsoft Wi-Fi Direct", ()),
        ]
    )
    manager = NetworkManager(provider)
    interfaces = manager.list_interfaces()
    assert [item.name for item in interfaces][:2] == ["Wi-Fi", "tun0"]
    assert manager.primary_interface().name == "Wi-Fi"
    assert interface_score(interfaces[0]) > interface_score(interfaces[1]) > interface_score(interfaces[2])
    assert manager.find_interface("Wi-Fi").ipv4 == "192.168.10.232"
    assert manager.find_interface("missing") is None


def test_primary_interface_returns_none_when_nothing_is_up() -> None:
    provider = _static_provider(
        [("Ethernet", "192.168.1.5", 24, "192.168.1.1", False, False, None, "Realtek", ())]
    )
    assert NetworkManager(provider).primary_interface() is None


def test_network_manager_parse_cidr_and_ranges() -> None:
    interface = make_interface()
    manager = NetworkManager(_static_provider([]), max_hosts=1024)
    spec = manager.parse_range("192.168.10.0/30", interface=interface, mode=ScanMode.FAST)
    assert spec.targets == ("192.168.10.1", "192.168.10.2")
    assert spec.text == "192.168.10.0/30"
    assert spec.network is not None and spec.network.prefixlen == 30
    assert manager.parse_range("192.168.10.0/31").targets == ("192.168.10.0", "192.168.10.1")
    assert manager.parse_range("192.168.10.7/32").targets == ("192.168.10.7",)
    normalized = manager.parse_range("192.168.10.5/24")
    assert normalized.text == "192.168.10.0/24" and normalized.total == 254
    explicit = manager.parse_range("192.168.10.10-192.168.10.12", interface=interface)
    assert explicit.targets == ("192.168.10.10", "192.168.10.11", "192.168.10.12")
    assert explicit.text == "192.168.10.10-192.168.10.12"
    single = manager.parse_range("192.168.10.9")
    assert single.targets == ("192.168.10.9",) and single.text == "192.168.10.9"


def test_parse_range_limits_and_warnings() -> None:
    interface = make_interface()
    manager = NetworkManager(_static_provider([]), max_hosts=1024)
    spec = manager.parse_range("192.168.8.0/23", interface=interface)
    assert spec.total == 510
    assert any("510" in warning for warning in spec.warnings)
    with pytest.raises(RangeTooLargeError) as exc_info:
        manager.parse_range("192.168.0.0/21")
    assert exc_info.value.requested == 2046 and exc_info.value.limit == 1024
    with pytest.raises(RangeTooLargeError):
        manager.parse_range("10.0.0.1-10.0.4.255")
    small = NetworkManager(_static_provider([]), max_hosts=10)
    with pytest.raises(RangeTooLargeError):
        small.parse_range("192.168.1.0/28")
    public = manager.parse_range("8.8.8.0/30")
    assert any("разрешение" in warning for warning in public.warnings)
    link_local = manager.parse_range("169.254.10.0/30")
    assert any("link-local" in warning for warning in link_local.warnings)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "abc",
        "192.168.1.1; calc",
        "192.168.1.300",
        "192.168.1.0/33",
        "192.168.1.0/",
        "192.168.1.0/24/24",
        "192.168.1.0/-1",
        "192.168.1.20-192.168.1.10",
        "192.168.1.1-192.168.1.2-192.168.1.3",
        "192.168.1.1\x00",
        "a" * 80,
    ],
)
def test_parse_range_rejects_malformed_input(text: str) -> None:
    manager = NetworkManager(_static_provider([]))
    with pytest.raises(RangeValidationError):
        manager.parse_range(text)


@pytest.mark.parametrize(
    "text",
    [
        "127.0.0.1",
        "127.0.0.0/24",
        "224.0.0.1",
        "224.0.0.0/24",
        "239.1.1.0/24",
        "0.0.0.0",
        "0.1.2.3",
        "0.0.0.0/24",
        "240.0.0.1",
        "255.255.255.255",
        "126.255.255.254-127.0.0.2",
    ],
)
def test_parse_range_rejects_service_ranges(text: str) -> None:
    manager = NetworkManager(_static_provider([]))
    with pytest.raises(RangeValidationError):
        manager.parse_range(text)


def test_fast_mode_only_within_local_subnet() -> None:
    interface = make_interface()
    manager = NetworkManager(_static_provider([]))
    with pytest.raises(RangeValidationError) as exc_info:
        manager.parse_range("10.0.0.0/30", interface=interface, mode=ScanMode.FAST)
    assert "локальной подсети" in str(exc_info.value)
    extended = manager.parse_range("10.0.0.0/30", interface=interface, mode=ScanMode.EXTENDED)
    assert extended.total == 2
    assert (
        manager.parse_range("192.168.10.10-192.168.10.20", interface=interface, mode=ScanMode.FAST).total
        == 11
    )


def test_build_and_validate_scan_request() -> None:
    interface = make_interface()
    manager = NetworkManager(_static_provider([]), max_hosts=1024)
    request = manager.build_scan_request(interface, "192.168.10.0/30", ScanMode.FAST)
    assert request.total == 2 and request.local_ip == interface.ipv4 and request.gateway == interface.gateway
    manager.validate_scan_request(request)
    down = make_interface(is_up=False)
    with pytest.raises(RangeValidationError):
        manager.build_scan_request(down, "192.168.10.0/30", ScanMode.FAST)
    # Подмена списка адресов после валидации должна обнаруживаться.
    crafted = ScanRequest(
        interface=interface,
        range_text=request.range_text,
        targets=("192.168.10.1", "192.168.10.99"),
        mode=request.mode,
        local_ip=request.local_ip,
        gateway=request.gateway,
    )
    with pytest.raises(RangeValidationError):
        manager.validate_scan_request(crafted)
    duplicates = ScanRequest(
        interface=interface,
        range_text="192.168.10.1-192.168.10.2",
        targets=("192.168.10.1", "192.168.10.1"),
        mode=ScanMode.FAST,
        local_ip=request.local_ip,
        gateway=request.gateway,
    )
    with pytest.raises(RangeValidationError):
        manager.validate_scan_request(duplicates)
    too_many = ScanRequest(
        interface=interface,
        range_text="192.168.10.1-192.168.10.4",
        targets=("192.168.10.1", "192.168.10.2", "192.168.10.3", "192.168.10.4"),
        mode=ScanMode.FAST,
        local_ip=request.local_ip,
        gateway=request.gateway,
    )
    with pytest.raises(RangeValidationError):
        manager.validate_scan_request(too_many, max_hosts=3)
    assert too_many.total == 4
    bad_mode = ScanRequest(
        interface=interface,
        range_text="192.168.10.1",
        targets=("192.168.10.1",),
        mode="turbo",  # type: ignore[arg-type]
        local_ip=request.local_ip,
        gateway=request.gateway,
    )
    with pytest.raises(RangeValidationError):
        manager.validate_scan_request(bad_mode)


# ------------------------------------------------------------------------- OUI
def test_oui_database_canonical_and_ieee_formats(tmp_path: Path) -> None:
    canonical = tmp_path / "oui.csv"
    canonical.write_text(
        'assignment,organization_name\nD40DAB,Shenzhen Cudy Technology\nB40EDE,"Intel Corporate, Inc."\n',
        encoding="utf-8",
    )
    oui = OuiDatabase.load(canonical)
    assert len(oui) == 2
    assert oui.lookup("D4-0D-AB-00-87-1C") == "Shenzhen Cudy Technology"
    assert oui.lookup("b4:0e:de:39:1a:70") == "Intel Corporate, Inc."
    assert oui.lookup("00:00:00:00:00:01") is None
    assert oui.lookup("DA:A1:19:52:7C:0E") == "Локально управляемый адрес"
    assert oui.lookup("01:00:5E:00:00:01") is None
    assert oui.lookup("not-a-mac") is None
    assert oui.lookup(None) is None
    ieee = tmp_path / "ieee.csv"
    ieee.write_text(
        "Registry,Assignment,Organization Name,Organization Address\n"
        'MA-L,001122,"Test Vendor, LLC","Somewhere"\n',
        encoding="utf-8-sig",
    )
    ieee_db = OuiDatabase.load(ieee)
    assert ieee_db.lookup("00:11:22:33:44:55") == "Test Vendor, LLC"
    bad = tmp_path / "bad.csv"
    bad.write_text("foo,bar\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError):
        OuiDatabase.load(bad)


def test_oui_database_packaged_resource_is_real_and_complete() -> None:
    path = AppConfig().oui_database_path
    assert path.exists(), "Ресурс resources/databases/oui.csv должен поставляться с проектом"
    oui = OuiDatabase.load(path)
    assert len(oui) > 30_000
    assert oui.lookup("D4:0D:AB:00:87:1C") is not None
    assert oui.lookup("B4:0E:DE:39:1A:70") is not None


def test_update_oui_script_parsers_and_https_validation(tmp_path: Path, monkeypatch) -> None:
    from scripts import update_oui as script

    nmap = "# comment\n\n000000 Xerox\nD40DAB Shenzhen Cudy Technology\nINVALID line\nB40EDE\n"
    parsed = script.parse_nmap_prefixes(nmap)
    assert parsed == {"000000": "Xerox", "D40DAB": "Shenzhen Cudy Technology"}
    ieee_text = 'Registry,Assignment,Organization Name\nMA-L,001122,"Vendor, Inc."\n'
    assert script.parse_ieee_csv(ieee_text) == {"001122": "Vendor, Inc."}
    output = tmp_path / "out.csv"
    script.write_database({"001122": "Vendor, Inc.", "D40DAB": "Cudy"}, output)
    loaded = OuiDatabase.load(output)
    assert len(loaded) == 2
    with pytest.raises(ValueError):
        script.fetch_text("http://example.com/oui.csv")
    with pytest.raises(ValueError):
        script.fetch_text("file:///etc/passwd")
    # Слишком маленький набор данных не должен затирать базу.
    monkeypatch.setattr(script, "fetch_text", lambda _url: "000000 Xerox\n")
    with pytest.raises(ValueError):
        script.update_oui("nmap", output, url="https://example.invalid/oui")
    assert len(OuiDatabase.load(output)) == 2
    # Успешное обновление с достаточным объёмом данных (порог 1000 записей).
    big = "\n".join(f"{index:06X} Vendor {index}" for index in range(1100))
    monkeypatch.setattr(script, "fetch_text", lambda _url: big)
    assert script.update_oui("nmap", output, url="https://example.invalid/oui") == 1100
    assert len(OuiDatabase.load(output)) == 1100


# -------------------------------------------------------------------- topology
def _specs(count: int, *, gateway: bool = True) -> list[TopologyNodeSpec]:
    specs: list[TopologyNodeSpec] = []
    start = 1 if gateway else 0
    if gateway:
        specs.append(TopologyNodeSpec(0, "192.168.10.1", "router", "router", "online", True))
    for index in range(start, count):
        specs.append(
            TopologyNodeSpec(
                index,
                f"192.168.10.{index + 10}",
                f"device-{index}",
                "computer" if index % 2 else "unknown",
                "offline" if index % 7 == 0 else "online",
            )
        )
    return specs


@pytest.mark.parametrize("count", [1, 2, 8, 15, 31, 50])
def test_topology_layout_places_all_nodes_without_overlap(count: int) -> None:
    specs = _specs(count)
    layout = compute_topology_layout(specs)
    assert layout.gateway_device_id == 0
    assert layout.positions[0] == (0.0, 0.0)
    assert set(layout.positions) == {spec.device_id for spec in specs}
    assert len(set(layout.positions.values())) == len(layout.positions)
    assert layout.width > 0 and layout.height > 0
    if count > 1:
        radii = [
            (layout.positions[spec.device_id][0] ** 2 + layout.positions[spec.device_id][1] ** 2) ** 0.5
            for spec in specs[1:]
        ]
        assert len({round(radius, 3) for radius in radii}) >= 1
        # Ближайшие узлы не должны сливаться в одну точку.
        points = list(layout.positions.values())
        for index, (x1, y1) in enumerate(points):
            for x2, y2 in points[index + 1 :]:
                assert ((x1 - x2) ** 2 + (y1 - y2) ** 2) ** 0.5 > 70.0


def test_topology_layout_is_deterministic_and_handles_missing_gateway() -> None:
    specs = _specs(10, gateway=False)
    first = compute_topology_layout(specs)
    second = compute_topology_layout(list(reversed(specs)))
    assert first.gateway_device_id is None
    assert first.positions == second.positions
    assert compute_topology_layout([]).positions == {}
    with_gateway = compute_topology_layout(_specs(10))
    # Узлы одной подсети не помещаются вплотную к шлюзу.
    for device_id, (x, y) in with_gateway.positions.items():
        if device_id != 0:
            assert (x * x + y * y) ** 0.5 > 100.0


def test_max_tcp_ports_constant_matches_probe_limit() -> None:
    from core.probes import TcpConnectProbe

    with pytest.raises(ValueError):
        TcpConnectProbe().probe_ports("192.168.1.1", list(range(1, MAX_TCP_PORTS + 2)))
    with pytest.raises(ValueError):
        TcpConnectProbe().probe_ports("bad-ip", [80])
    with pytest.raises(ValueError):
        TcpConnectProbe().probe_ports("192.168.1.1", [0])
    assert TcpConnectProbe(timeout=0.1).probe_ports("192.168.1.1", [], cancel_event=None).reachable is False
