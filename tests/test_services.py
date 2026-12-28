"""Интеграционные тесты сервисов: настройки, история, сканирование, мониторинг, диагностика."""

from __future__ import annotations

import socket
import threading
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.config import AppPreferences
from app.timeutil import utcnow
from core.event_manager import EventManager
from core.network_diagnostics import NetworkDiagnostics
from core.network_manager import NetworkManager
from core.oui_database import OuiDatabase
from database.models import DeviceCheck, DeviceEvent, DiagnosticRun
from database.repositories import (
    DeviceRepository,
    DiagnosticRepository,
    ScanSessionRepository,
    SettingsRepository,
)
from models.device import DeviceStatus, DeviceType, DiagnosticStatus, EventType, ScanMode, ScanStatus
from models.network import RangeValidationError
from models.scan_result import DiscoveredHost, ScanResult
from services.diagnostics_service import (
    DeviceDiagnosticsOutcome,
    DiagnosticsBusyError,
    DiagnosticsService,
)
from services.history_service import HistoryService, cutoff_for_period
from services.monitoring_service import MonitoringService, run_monitor_cycle
from services.preferences_service import PreferencesService
from services.scanning_service import ScanBusyError, ScanningService, ScanOutcome
from tests.helpers import (
    FakeHostnameResolver,
    FakePingProbe,
    FakePingServiceProbe,
    FakeScanner,
    FakeServiceTcpProbe,
    FakeTcpProbe,
    StaticProvider,
    make_interface,
    make_observation,
    offline_scan_result,
)


# ------------------------------------------------------------------ preferences
def test_preferences_service_roundtrip_and_defaults(db) -> None:
    service = PreferencesService(db)
    defaults = service.load()
    assert defaults.theme == "light" and defaults.monitor_enabled is False
    assert defaults.monitor_interval == 30 and defaults.network_name == "Локальная сеть"
    updated = service.update(
        defaults,
        theme="dark",
        monitor_enabled=True,
        monitor_interval=60,
        monitor_discover_new=False,
        default_scan_mode=ScanMode.EXTENDED,
        network_name="  Домашняя   сеть  ",
        history_retention_days=30,
        reduce_motion=True,
    )
    assert updated.network_name == "Домашняя сеть" and updated.monitor_interval == 60
    loaded = PreferencesService(db).load()
    assert loaded == updated
    with pytest.raises(ValueError):
        service.update(defaults, monitor_interval=7)
    with pytest.raises(ValueError):
        service.update(defaults, history_retention_days=1)
    with pytest.raises(ValueError):
        service.update(defaults, theme="neon")


def test_preferences_service_falls_back_on_corrupt_json(db) -> None:
    with db.session() as session:
        SettingsRepository(session).set("preferences", "{not json")
    assert PreferencesService(db).load() == AppPreferences()
    with db.session() as session:
        SettingsRepository(session).set("preferences", '["list"]')
    assert PreferencesService(db).load() == AppPreferences()


def test_preferences_network_name_defaults_when_blank() -> None:
    assert AppPreferences(network_name="   \x00  ").network_name == "Локальная сеть"
    assert AppPreferences(network_name="A" * 200).network_name == "A" * 64


# ---------------------------------------------------------------------- history
def test_cutoff_for_period() -> None:
    now = utcnow()
    assert cutoff_for_period("all", now=now) is None
    assert cutoff_for_period("7d", now=now) == now - timedelta(days=7)
    assert cutoff_for_period("30d", now=now) == now - timedelta(days=30)
    today = cutoff_for_period("today", now=now)
    assert today is not None and today <= now
    assert today.utcoffset() is None
    with pytest.raises(ValueError):
        cutoff_for_period("year", now=now)


def test_history_service_queries_filters_and_clear(db, qapp) -> None:
    events = EventManager()
    now = utcnow()
    with db.session() as session:
        repo = DeviceRepository(session)
        first = repo.record_discovery(
            make_observation("192.168.10.1", "AA:BB:CC:DD:EE:01", now=now - timedelta(days=10))
        ).device
        second = repo.record_discovery(
            make_observation("192.168.10.2", "AA:BB:CC:DD:EE:02", now=now - timedelta(hours=1))
        ).device
        repo.apply_check_result(
            first.id,
            reachable=False,
            response_time_ms=None,
            check_method="icmp",
            now=now - timedelta(hours=2),
            failure_threshold=2,
        )
        repo.update_user_fields(
            second.id,
            custom_name="Имя",
            device_type=DeviceType.COMPUTER,
            notes="",
            tags="",
            is_favorite=False,
            is_trusted=False,
            now=now - timedelta(minutes=30),
        )
        sessions = ScanSessionRepository(session)
        old_scan = sessions.create(
            network_range="192.168.10.0/24",
            interface_name="Wi-Fi",
            scan_mode="fast",
            total_count=254,
            started_at=now - timedelta(days=15),
        )
        old_scan.status = ScanStatus.COMPLETED.value
        recent_scan = sessions.create(
            network_range="192.168.10.0/24",
            interface_name="Wi-Fi",
            scan_mode="extended",
            total_count=254,
            started_at=now - timedelta(hours=3),
        )
        recent_scan.status = ScanStatus.COMPLETED.value
        diag = DiagnosticRepository(session)
        from core.network_diagnostics import DiagnosticResult

        diag.add_many(
            "g1",
            [DiagnosticResult("gateway_ping", "192.168.10.1", "success", 5, "ok", "ok", None)],
            created_at=now - timedelta(days=20),
        )
        diag.add_many(
            "g2",
            [DiagnosticResult("tcp_connect", "192.168.10.1:80", "failed", 2000, "fail", "fail", "cause")],
            created_at=now - timedelta(minutes=5),
        )
        first_id, second_id, old_scan_id = first.id, second.id, old_scan.id

    history = HistoryService(db, events)
    all_events = history.query_events()
    assert len(all_events) == 4  # 2 обнаружения + недоступность + пользовательское изменение
    assert len(history.query_events(period="7d")) == 3
    assert len(history.query_events(group="availability")) == 1
    assert history.query_events(group="availability")[0].event_type == EventType.DEVICE_UNREACHABLE.value
    assert len(history.query_events(device_id=first_id)) == 2
    assert history.query_events(group="unknown-group") == []
    assert [item.id for item in history.query_events(period="30d", group="appearance")] == [
        second_id,
        first_id,
    ]
    assert len(history.query_events(device_id=second_id, group="user")) == 1

    scans_7d = history.query_scans(period="7d")
    assert len(scans_7d) == 1 and scans_7d[0].id != old_scan_id
    assert history.query_scans(period="30d")[-1].id == old_scan_id
    assert len(history.query_scans(status="completed")) == 2
    assert history.query_scans(status="failed") == []
    diags = history.query_diagnostics()
    assert len(diags) == 2 and diags[0].status == "failed"
    assert len(history.query_diagnostics(period="7d")) == 1
    assert len(history.query_diagnostics(status="success")) == 1
    # Очистка истории сохраняет каталог устройств.
    counts = history.clear_all()
    assert counts["events"] == 4 and counts["scans"] == 2 and counts["diagnostics"] == 2
    assert history.query_events() == [] and history.query_scans() == [] and history.query_diagnostics() == []
    with db.session() as session:
        assert DeviceRepository(session).stats().total == 2
    pruned = history.prune_old(30)
    assert pruned == {"checks": 0, "events": 0, "diagnostics": 0, "scans": 0}


# --------------------------------------------------------------------- scanning
def _scanning_service(db, config, scanner):
    interface = make_interface()
    manager = NetworkManager(StaticProvider([interface]), max_hosts=config.scan_max_hosts)
    oui = OuiDatabase({"D40DAB": "Shenzhen Cudy Technology", "B40EDE": "Intel Corporate"})
    events = EventManager()
    service = ScanningService(
        config=config, db=db, scanner=scanner, network_manager=manager, oui=oui, events=events
    )
    return service, events, manager, interface


def test_scanning_service_success_persists_devices_session_and_events(db, config, qapp, qtbot) -> None:
    def factory(request):
        return offline_scan_result(
            request,
            (
                DiscoveredHost("192.168.10.1", "d4-0d-ab-00-87-1c", 2.4, "arp", (), "router.lan"),
                DiscoveredHost("192.168.10.2", "b4-0e-de-39-1a-70", 3.1, "icmp", (), None),
            ),
            warnings=("предупреждение",),
            arp_used=True,
        )

    scanner = FakeScanner(factory)
    service, events, manager, interface = _scanning_service(db, config, scanner)
    request = manager.build_scan_request(interface, "192.168.10.1-192.168.10.4", ScanMode.FAST)
    changed_spy = []
    events.devices_changed.connect(lambda: changed_spy.append("devices"))
    events.history_changed.connect(lambda: changed_spy.append("history"))
    running_states: list[bool] = []
    service.running_changed.connect(running_states.append)
    with qtbot.waitSignal(service.finished, timeout=5000) as blocker:
        service.start(request)
        assert service.is_running is True
    outcome: ScanOutcome = blocker.args[0]
    assert service.is_running is False
    assert running_states == [True, False]
    assert outcome.status == ScanStatus.COMPLETED.value and not outcome.was_cancelled
    assert scanner.calls == [request]
    assert outcome.session_id > 0 and outcome.discovered_count == 2 and outcome.new_count == 2
    assert outcome.checked_count == 4 and outcome.total_count == 4
    assert outcome.arp_used is True and outcome.warnings == ("предупреждение",)
    assert outcome.network_range == "192.168.10.1-192.168.10.4"
    assert [device.host.ip_address for device in outcome.discovered] == ["192.168.10.1", "192.168.10.2"]
    assert changed_spy == ["devices", "history", "history"]
    with db.session() as session:
        devices = DeviceRepository(session).list_all()
        by_ip = {item.ip_address: item for item in devices}
        assert set(by_ip) == {"192.168.10.1", "192.168.10.2"}
        gateway = by_ip["192.168.10.1"]
        assert gateway.vendor == "Shenzhen Cudy Technology" and gateway.device_type == DeviceType.ROUTER.value
        assert gateway.is_gateway is True and gateway.is_new is True and gateway.hostname == "router.lan"
        assert gateway.display_name == "router.lan"
        computer = by_ip["192.168.10.2"]
        assert computer.vendor == "Intel Corporate" and computer.device_type == DeviceType.COMPUTER.value
        assert computer.is_gateway is False and computer.is_new is True
        scan_session = ScanSessionRepository(session).get(outcome.session_id)
        assert scan_session is not None
        assert (
            scan_session.status == "completed"
            and scan_session.discovered_count == 2
            and scan_session.new_count == 2
        )
        assert scan_session.online_count == 2 and scan_session.checked_count == 4
        assert scan_session.duration_ms is not None and scan_session.finished_at is not None
        event_types = [item.event_type for item in session.scalars(select(DeviceEvent))]
        assert event_types.count("device_discovered") == 2
    assert [event.event_type for event in outcome.events].count("device_discovered") == 2


def test_scanning_service_persists_final_host_metadata_not_only_live_preview(db, config, qapp, qtbot) -> None:
    class LateEnrichmentScanner:
        arp_available = True

        def scan(self, request, *, progress_callback=None, host_callback=None, cancel_event=None):
            # Живое событие приходит до обогащения MAC/hostname (как при ARP-таблице и rDNS).
            host_callback(DiscoveredHost("192.168.10.1", None, 4.0, "icmp", (), None))
            return offline_scan_result(
                request,
                (DiscoveredHost("192.168.10.1", "d4:0d:ab:00:87:1c", 4.0, "icmp", (), "router.lan"),),
            )

    service, _, manager, interface = _scanning_service(db, config, LateEnrichmentScanner())  # type: ignore[arg-type]
    request = manager.build_scan_request(interface, "192.168.10.1-192.168.10.2", ScanMode.FAST)
    with qtbot.waitSignal(service.finished, timeout=5000) as blocker:
        service.start(request)
    outcome: ScanOutcome = blocker.args[0]
    device = outcome.discovered[0]
    assert device.host.mac_address == "D4:0D:AB:00:87:1C"
    assert device.host.hostname == "router.lan" and device.vendor == "Shenzhen Cudy Technology"
    with db.session() as session:
        stored = DeviceRepository(session).list_all()[0]
        assert stored.mac_address == "D4:0D:AB:00:87:1C"
        assert stored.vendor == "Shenzhen Cudy Technology" and stored.hostname == "router.lan"
        assert stored.is_gateway is True


def test_scanning_service_marks_missing_device_unreachable_on_completed_scan(db, config, qapp, qtbot) -> None:
    now = utcnow()
    with db.session() as session:
        DeviceRepository(session).record_discovery(
            make_observation("192.168.10.3", "AA:BB:CC:DD:EE:33", now=now)
        )
    scanner = FakeScanner(lambda request: offline_scan_result(request, ()))
    service, _, manager, interface = _scanning_service(db, config, scanner)
    request = manager.build_scan_request(interface, "192.168.10.1-192.168.10.4", ScanMode.FAST)
    with qtbot.waitSignal(service.finished, timeout=5000) as blocker:
        service.start(request)
    assert blocker.args[0].status == "completed"
    with db.session() as session:
        device = DeviceRepository(session).list_all()[0]
        assert device.status == DeviceStatus.UNREACHABLE.value
        assert DeviceRepository(session).stats().new == 0
        event = session.scalar(select(DeviceEvent).where(DeviceEvent.event_type == "device_unreachable"))
        assert event is not None and "не ответило" in event.description


def test_scanning_service_rejects_invalid_and_concurrent_scans(db, config, qapp, qtbot) -> None:
    entered = threading.Event()
    hold = threading.Event()

    class BlockingScanner:
        arp_available = True

        def scan(self, request, *, progress_callback=None, host_callback=None, cancel_event=None):
            entered.set()
            host_callback(DiscoveredHost("192.168.10.1", "D4:0D:AB:00:87:1C", 2.0, "arp"))
            while not hold.wait(0.01):
                if cancel_event is not None and cancel_event.is_set():
                    break
            cancelled = cancel_event is not None and cancel_event.is_set()
            return offline_scan_result(
                request,
                (DiscoveredHost("192.168.10.1", "D4:0D:AB:00:87:1C", 2.0, "arp"),),
                status="cancelled" if cancelled else "completed",
                checked_count=1 if cancelled else request.total,
            )

    scanner = BlockingScanner()
    service, _, manager, interface = _scanning_service(db, config, scanner)  # type: ignore[arg-type]
    request = manager.build_scan_request(interface, "192.168.10.1-192.168.10.4", ScanMode.FAST)

    # Некорректный запрос отклоняется до запуска фонового потока.
    bad = type(request)(
        interface=request.interface,
        range_text=request.range_text,
        targets=("192.168.10.99",),
        mode=request.mode,
        local_ip=request.local_ip,
        gateway=request.gateway,
    )
    with pytest.raises(RangeValidationError):
        service.start(bad)
    assert service.is_running is False

    with qtbot.waitSignal(service.finished, timeout=5000) as blocker:
        service.start(request)
        assert entered.wait(2.0)
        assert service.is_running is True
        with pytest.raises(ScanBusyError):
            service.start(request)
        hold.set()
    outcome: ScanOutcome = blocker.args[0]
    assert outcome.status == ScanStatus.COMPLETED.value
    assert service.is_running is False

    # Отмена: частично найденное устройство сохраняется, статус сеанса — cancelled.
    entered.clear()
    hold.clear()
    with qtbot.waitSignal(service.finished, timeout=5000) as cancel_blocker:
        service.start(request)
        assert entered.wait(2.0)
        assert service.cancel() is True
    cancelled_outcome: ScanOutcome = cancel_blocker.args[0]
    assert cancelled_outcome.status == ScanStatus.CANCELLED.value
    assert cancelled_outcome.was_cancelled is True
    assert cancelled_outcome.discovered_count == 1 and cancelled_outcome.checked_count == 1
    with db.session() as session:
        stored = ScanSessionRepository(session).get(cancelled_outcome.session_id)
        assert stored is not None and stored.status == "cancelled"
        device = DeviceRepository(session).list_all()[0]
        assert device.status == DeviceStatus.ONLINE.value  # отменённое сканирование не помечает устройства
        assert device.is_new is True  # флаг нового устройства не сбрасывается отменой
    assert service.cancel() is False
    assert service.shutdown(2000) is True


def test_scanning_service_reports_worker_failure_and_marks_session_failed(db, config, qapp, qtbot) -> None:
    class FailingScanner:
        arp_available = True

        def scan(self, request, **_kwargs):
            raise RuntimeError("внутренний сбой зонда")

    service, events, manager, interface = _scanning_service(db, config, FailingScanner())  # type: ignore[arg-type]
    failed_messages: list[str] = []
    service.failed.connect(failed_messages.append)
    events.devices_changed.connect(lambda: failed_messages.append("unexpected"))
    running_states: list[bool] = []
    service.running_changed.connect(running_states.append)
    request = manager.build_scan_request(interface, "192.168.10.1-192.168.10.2", ScanMode.FAST)
    with qtbot.waitSignal(service.failed, timeout=5000):
        service.start(request)
    assert len(failed_messages) == 1
    assert "Не удалось выполнить сканирование" in failed_messages[0]
    assert "внутренний сбой" not in failed_messages[0]  # технические детали не показываются пользователю
    assert running_states == [True, False] and service.is_running is False
    with db.session() as session:
        stored = ScanSessionRepository(session).list_sessions()[0]
        assert stored.status == "failed" and stored.error_message is not None
        assert "внутренний сбой зонда" in stored.error_message


def test_scanning_service_blocks_when_monitoring_is_busy(db, config, qapp) -> None:
    scanner = FakeScanner()
    service, _, manager, interface = _scanning_service(db, config, scanner)
    service.set_monitor_busy_check(lambda: True)
    request = manager.build_scan_request(interface, "192.168.10.1-192.168.10.2", ScanMode.FAST)
    with pytest.raises(ScanBusyError, match="мониторинга"):
        service.start(request)
    assert scanner.calls == [] and service.is_running is False


# -------------------------------------------------------------------- monitoring
def _monitor_deps(db, config, scanner, ping_probe, tcp_probe):
    manager = NetworkManager(StaticProvider([make_interface()]), max_hosts=config.scan_max_hosts)
    return {
        "config": config,
        "db": db,
        "scanner": scanner,
        "oui": OuiDatabase({"D40DAB": "Cudy", "50C7BF": "TP-LINK TECHNOLOGIES"}),
        "network_manager": manager,
        "ping_probe": ping_probe,
        "tcp_probe": tcp_probe,
        "tcp_intercepted_check": lambda: False,
    }


def _seed_completed_scan(db, interface_name="Wi-Fi", range_text="192.168.10.0/30") -> None:
    with db.session() as session:
        repo = ScanSessionRepository(session)
        item = repo.create(
            network_range=range_text,
            interface_name=interface_name,
            scan_mode="fast",
            total_count=2,
            started_at=utcnow(),
        )
        item.status = ScanStatus.COMPLETED.value
        item.finished_at = utcnow()


def test_monitor_cycle_threshold_unreachable_offline_and_recovery(db, config) -> None:
    now = utcnow()
    with db.session() as session:
        repo = DeviceRepository(session)
        one = repo.record_discovery(make_observation("192.168.10.1", "AA:BB:CC:DD:EE:01", now=now)).device
        two = repo.record_discovery(make_observation("192.168.10.2", "AA:BB:CC:DD:EE:02", now=now)).device
        ids = (one.id, two.id)
    ping = FakePingServiceProbe({"192.168.10.1"}, rtt=2.5)
    tcp = FakeServiceTcpProbe(set())
    deps = _monitor_deps(db, config, FakeScanner(), ping, tcp)
    cancel = threading.Event()

    first = run_monitor_cycle(**deps, cancel_event=cancel, discovery_due=False)
    assert first.checked_count == 2 and first.online_count == 1
    assert first.unreachable_count == 1 and first.offline_count == 0
    assert first.new_count == 0 and first.performed_discovery is False
    assert [event.event_type for event in first.events] == [EventType.DEVICE_UNREACHABLE.value]
    with db.session() as session:
        assert DeviceRepository(session).get(ids[1]).status == DeviceStatus.UNREACHABLE.value
        assert session.scalar(select(func.count(DeviceCheck.id))) == 2

    second = run_monitor_cycle(**deps, cancel_event=cancel, discovery_due=False)
    assert second.unreachable_count == 0 and second.offline_count == 1 and second.online_count == 1
    assert [event.event_type for event in second.events] == [EventType.DEVICE_OFFLINE.value]

    ping.reachable.add("192.168.10.2")
    third = run_monitor_cycle(**deps, cancel_event=cancel, discovery_due=False)
    assert third.online_count == 2 and third.unreachable_count == 0 and third.offline_count == 0
    assert [event.event_type for event in third.events] == [EventType.DEVICE_ONLINE.value]
    with db.session() as session:
        device = DeviceRepository(session).get(ids[1])
        assert device.status == DeviceStatus.ONLINE.value and device.failed_checks == 0
        assert device.response_time_ms == 2.5


def test_monitor_cycle_counts_tcp_reachable_devices_and_handles_cancel(db, config) -> None:
    with db.session() as session:
        DeviceRepository(session).record_discovery(make_observation("192.168.10.5", "AA:BB:CC:DD:EE:05"))
    ping = FakePingServiceProbe(set())
    tcp = FakeServiceTcpProbe({"192.168.10.5"})
    cancel = threading.Event()
    cancel.set()
    skipped = run_monitor_cycle(
        **_monitor_deps(db, config, FakeScanner(), ping, tcp), cancel_event=cancel, discovery_due=True
    )
    assert skipped.checked_count == 0 and skipped.performed_discovery is False
    assert ping.calls == [] and tcp.calls == []

    cancel.clear()
    result = run_monitor_cycle(
        **_monitor_deps(db, config, FakeScanner(), ping, tcp), cancel_event=cancel, discovery_due=False
    )
    assert result.checked_count == 1 and result.online_count == 1
    assert tcp.calls == ["192.168.10.5"]
    with db.session() as session:
        device = DeviceRepository(session).get(1)
        assert device.status == DeviceStatus.ONLINE.value and device.check_method == "tcp"
        assert device.response_time_ms == 4.0


def test_monitor_cycle_discovers_new_devices_and_preserves_new_flag(db, config) -> None:
    _seed_completed_scan(db, range_text="192.168.10.0/30")
    with db.session() as session:
        existing = (
            DeviceRepository(session)
            .record_discovery(make_observation("192.168.10.1", "AA:BB:CC:DD:EE:01"))
            .device
        )
        existing_id = existing.id
        existing.is_new = True

    def factory(request: ScanResult) -> ScanResult:
        return offline_scan_result(
            request,
            (
                DiscoveredHost("192.168.10.1", "AA:BB:CC:DD:EE:01", 2.0, "arp", (), "router.lan"),
                DiscoveredHost("192.168.10.2", "50:C7:BF:41:2E:98", 3.0, "arp", (), None),
            ),
        )

    scanner = FakeScanner(factory)
    ping = FakePingServiceProbe({"192.168.10.1"})
    tcp = FakeServiceTcpProbe(set())
    result = run_monitor_cycle(
        **_monitor_deps(db, config, scanner, ping, tcp),
        cancel_event=threading.Event(),
        discovery_due=True,
    )
    assert result.performed_discovery is True and result.new_count == 1
    assert len(scanner.calls) == 1
    assert scanner.calls[0].targets == ("192.168.10.1", "192.168.10.2")
    assert result.checked_count == 1 and result.online_count == 1
    assert any(event.event_type == EventType.DEVICE_DISCOVERED.value for event in result.events)
    with db.session() as session:
        devices = {item.ip_address: item for item in DeviceRepository(session).list_all()}
        assert set(devices) == {"192.168.10.1", "192.168.10.2"}
        assert devices["192.168.10.1"].id == existing_id and devices["192.168.10.1"].is_new is True
        assert devices["192.168.10.2"].is_new is True
        assert devices["192.168.10.2"].vendor == "TP-LINK TECHNOLOGIES"
        assert devices["192.168.10.2"].device_type == DeviceType.ROUTER.value
        # Автообнаружение не создаёт фиктивный сеанс сканирования.
        assert ScanSessionRepository(session).count() == 1


def test_monitor_cycle_skips_discovery_for_large_or_missing_targets_and_contains_errors(db, config) -> None:
    _seed_completed_scan(db, range_text="10.0.0.0/23")
    scanner = FakeScanner()
    ping = FakePingServiceProbe()
    tcp = FakeServiceTcpProbe(set())
    skipped = run_monitor_cycle(
        **_monitor_deps(db, config, scanner, ping, tcp), cancel_event=threading.Event(), discovery_due=True
    )
    assert skipped.performed_discovery is False and scanner.calls == []
    assert any("Автообнаружение пропущено" in warning for warning in skipped.warnings)

    # Сеанс с отсутствующим интерфейсом.
    with db.session() as session:
        sessions = ScanSessionRepository(session)
        sessions.delete_before(utcnow() + timedelta(days=1))
    _seed_completed_scan(db, interface_name="Исчезнувший интерфейс", range_text="192.168.10.0/30")
    missing = run_monitor_cycle(
        **_monitor_deps(db, config, scanner, ping, tcp), cancel_event=threading.Event(), discovery_due=True
    )
    assert missing.performed_discovery is False
    assert any("недоступен" in warning for warning in missing.warnings)

    # Исключение сканера не отменяет результаты проверок и не роняет цикл.
    with db.session() as session:
        sessions = ScanSessionRepository(session)
        sessions.delete_before(utcnow() + timedelta(days=1))
        DeviceRepository(session).record_discovery(make_observation("192.168.10.1", "AA:BB:CC:DD:EE:01"))
    _seed_completed_scan(db, range_text="192.168.10.0/30")

    class BrokenScanner:
        arp_available = True

        def scan(self, request, **_kwargs):
            raise RuntimeError("сбой автообнаружения")

    ping2 = FakePingServiceProbe({"192.168.10.1"})
    result = run_monitor_cycle(
        **_monitor_deps(db, config, BrokenScanner(), ping2, FakeServiceTcpProbe(set())),  # type: ignore[arg-type]
        cancel_event=threading.Event(),
        discovery_due=True,
    )
    assert result.checked_count == 1 and result.online_count == 1
    assert result.performed_discovery is False
    assert any("Автообнаружение не выполнено" in warning for warning in result.warnings)
    assert any(event.event_type == EventType.DEVICE_DISCOVERED.value for event in result.events) is False


def test_monitoring_service_timer_respects_enabled_interval_and_scan_lock(db, config, qapp, qtbot) -> None:
    with db.session() as session:
        DeviceRepository(session).record_discovery(make_observation("192.168.10.1", "AA:BB:CC:DD:EE:01"))
    events = EventManager()
    ping = FakePingServiceProbe({"192.168.10.1"})
    tcp = FakeServiceTcpProbe(set())
    lock = {"busy": True}
    service = MonitoringService(
        config=config,
        db=db,
        scanner=FakeScanner(),
        oui=OuiDatabase(),
        network_manager=NetworkManager(StaticProvider([make_interface()])),
        events=events,
        scan_busy_check=lambda: lock["busy"],
        ping_probe=ping,  # type: ignore[arg-type]
        tcp_probe=tcp,  # type: ignore[arg-type]
        tcp_intercepted_check=lambda: False,
    )
    try:
        assert service.is_enabled is False and service.is_busy is False
        with pytest.raises(ValueError):
            service.configure(enabled=True, interval_seconds=7, discover_new=False)
        enabled_events: list[bool] = []
        service.enabled_changed.connect(enabled_events.append)
        service.configure(enabled=True, interval_seconds=5, discover_new=False)
        assert service.is_enabled is True and enabled_events == [True]
        service.request_cycle_now()
        assert service.is_busy is False and ping.calls == []
        lock["busy"] = False
        with qtbot.waitSignal(service.cycle_finished, timeout=4000) as blocker:
            service.request_cycle_now()
            assert service.is_busy is True
        assert blocker.args[0].checked_count == 1 and blocker.args[0].online_count == 1
        assert service.is_busy is False
        published = []
        events.devices_changed.connect(lambda: published.append("changed"))
        # Проверка с ожиданием таймера отключается и отменяет активный цикл.
        service.configure(enabled=False, interval_seconds=5, discover_new=False)
        assert service.is_enabled is False and enabled_events == [True, False]
    finally:
        assert service.shutdown(3000) is True


# ------------------------------------------------------------------- diagnostics
def _diagnostics_service(
    db,
    config,
    *,
    ping_reachable=None,
    connector_code=0,
    resolver_ips=("93.184.216.34",),
    proxy_detected: bool = False,
):
    events = EventManager()
    ping = FakePingProbe(ping_reachable or set(), rtt=2.5)
    connector_calls: list[tuple[str, int, float]] = []

    def connector(ip: str, port: int, timeout: float) -> int:
        connector_calls.append((ip, port, timeout))
        return connector_code

    resolver_calls: list[tuple] = []

    def resolver(domain: str, port: int, family: int, socktype: int):
        resolver_calls.append((domain, port, family, socktype))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in resolver_ips]

    core = NetworkDiagnostics(
        ping_probe=ping,  # type: ignore[arg-type]
        connector=connector,
        resolver=resolver,
        ping_timeout=config.diagnostics_timeout,
        tcp_timeout=config.tcp_connect_timeout,
        dns_timeout=config.dns_timeout,
        proxy_detector=lambda: proxy_detected,
    )
    reverse = FakeHostnameResolver({"192.168.10.50": "printer.local"})
    tcp = FakeTcpProbe({"192.168.10.50"}, open_ports={"192.168.10.50": (80, 443, 9100)})
    service = DiagnosticsService(
        config=config,
        db=db,
        diagnostics=core,
        events=events,
        reverse_resolver=reverse,
        tcp_probe=tcp,  # type: ignore[arg-type]
        proxy_detector=lambda: proxy_detected,
    )
    return service, events, ping, connector_calls, resolver_calls, reverse, tcp


def test_diagnostics_service_runs_checks_saves_them_and_reports_validation(db, config, qapp, qtbot) -> None:
    service, events, ping, connector_calls, resolver_calls, _, _ = _diagnostics_service(
        db, config, ping_reachable={"192.168.10.1"}
    )
    history_events: list[str] = []
    events.history_changed.connect(lambda: history_events.append("history"))
    with pytest.raises(ValueError):
        service.check_host("999.1.1.1")
    assert service.is_busy is False and ping.calls == []  # type: ignore[attr-defined]
    with pytest.raises(ValueError):
        service.check_tcp("192.168.10.1", "70000")
    with pytest.raises(ValueError):
        service.check_dns_servers(["bad-ip"])

    with qtbot.waitSignal(service.checks_finished, timeout=4000) as blocker:
        service.check_host("192.168.10.1")
        assert service.is_busy is True
    batch = blocker.args[0]
    assert service.is_busy is False and service.is_busy is False
    assert len(batch.results) == 1
    result = batch.results[0]
    assert result.status == DiagnosticStatus.SUCCESS.value and result.check_type == "host_ping"
    assert ping.calls == [("192.168.10.1", 0.2)]  # type: ignore[attr-defined]
    assert history_events == ["history"]

    with qtbot.waitSignal(service.checks_finished, timeout=4000) as blocker_all:
        service.run_all("192.168.10.1", ["192.168.10.1"])
        with pytest.raises(DiagnosticsBusyError):
            service.check_host("192.168.10.1")
    all_results = blocker_all.args[0].results
    assert [item.check_type for item in all_results] == ["gateway_ping", "dns_servers", "dns_resolve"]
    assert all(item.status == DiagnosticStatus.SUCCESS.value for item in all_results)
    assert connector_calls == [("192.168.10.1", 53, 0.2)]
    assert resolver_calls == [("example.com", 443, socket.AF_INET, socket.SOCK_STREAM)]

    with qtbot.waitSignal(service.checks_finished, timeout=4000) as blocker_tcp:
        service.check_tcp("192.168.10.1", 443)
    assert blocker_tcp.args[0].results[0].check_type == "tcp_connect"
    with db.session() as session:
        repo = DiagnosticRepository(session)
        assert repo.count() == 5
        latest_group = repo.list_runs(limit=1)[0].group_id
        assert len(repo.list_by_group(latest_group)) == 1
    assert service.shutdown(2000) is True


def test_diagnostics_service_checks_failures_are_saved_as_results(db, config, qapp, qtbot) -> None:
    service, _, _, connector_calls, _, _, _ = _diagnostics_service(
        db, config, ping_reachable=set(), connector_code=10061
    )
    with qtbot.waitSignal(service.checks_finished, timeout=4000) as blocker:
        service.check_gateway("192.168.10.1")
    gateway_result = blocker.args[0].results[0]
    assert gateway_result.status == DiagnosticStatus.FAILED.value
    # После завершения сервис снова свободен, поэтому можно проверить DNS-серверы.
    with qtbot.waitSignal(service.checks_finished, timeout=4000) as dns_blocker:
        service.check_dns_servers(["192.168.10.1"])
    dns_result = dns_blocker.args[0].results[0]
    assert dns_result.status == DiagnosticStatus.FAILED.value
    assert connector_calls[0][:2] == ("192.168.10.1", 53)
    with db.session() as session:
        assert DiagnosticRepository(session).count() == 2


def test_diagnostics_service_device_diagnosis_updates_device_and_history(db, config, qapp, qtbot) -> None:
    with db.session() as session:
        device = (
            DeviceRepository(session)
            .record_discovery(
                make_observation(
                    "192.168.10.50",
                    "AA:BB:CC:DD:EE:50",
                    hostname=None,
                    vendor="Brother",
                    device_type=DeviceType.PRINTER,
                ),
                clear_new_existing=True,
            )
            .device
        )
        device_id = device.id
        assert device.status == DeviceStatus.ONLINE.value and device.hostname is None
    service, events, _ping, _connector_calls, _, reverse, tcp = _diagnostics_service(
        db, config, ping_reachable={"192.168.10.50"}
    )
    device_changes: list[str] = []
    events.devices_changed.connect(lambda: device_changes.append("devices"))
    with qtbot.waitSignal(service.device_finished, timeout=5000) as blocker:
        service.diagnose_device(device_id, "192.168.10.50")
        assert service.is_busy is True
    outcome: DeviceDiagnosticsOutcome = blocker.args[0]
    assert service.is_busy is False
    assert outcome.device_id == device_id and outcome.reachable is True
    assert outcome.ping.reachable is True and outcome.ping.response_time_ms == 2.5
    assert outcome.tcp_reachable is True and outcome.check_method == "icmp"
    assert outcome.response_time_ms == 2.5
    assert [(service.port, service.name) for service in outcome.open_services] == [
        (80, "HTTP"),
        (443, "HTTPS"),
        (9100, "JetDirect (печать)"),
    ]
    assert outcome.reverse_hostname == "printer.local"
    assert reverse.calls == ["192.168.10.50"]
    assert tcp.calls == [
        (
            "192.168.10.50",
            (22, 53, 80, 139, 443, 445, 515, 631, 3389, 8080, 8008, 9100),
            config.scan_tcp_timeout,
        )
    ]
    assert "devices" in device_changes
    with db.session() as session:
        device = DeviceRepository(session).get(device_id)
        assert device.status == DeviceStatus.ONLINE.value and device.hostname == "printer.local"
        assert device.check_method == "icmp" and device.response_time_ms == 2.5
        checks = list(session.scalars(select(DeviceCheck).where(DeviceCheck.device_id == device_id)))
        assert len(checks) == 1 and checks[0].status == "online"
        runs = list(session.scalars(select(DiagnosticRun).order_by(DiagnosticRun.id)))
        assert [run.check_type for run in runs] == ["host_ping", "tcp_connect", "tcp_connect", "tcp_connect"]
        assert runs[1].target == "192.168.10.50:80"
    assert service.shutdown(2000) is True


def test_diagnostics_service_device_uses_tcp_when_icmp_fails(db, config, qapp, qtbot) -> None:
    with db.session() as session:
        device = (
            DeviceRepository(session)
            .record_discovery(make_observation("192.168.10.51", "AA:BB:CC:DD:EE:51", hostname="known-host"))
            .device
        )
        device_id = device.id
    # ICMP недоступен, но TCP-порт отвечает отказом/открыт — устройство считается доступным.
    service, _, _, _, _, _, tcp = _diagnostics_service(db, config, ping_reachable=set())
    tcp.open_ports.clear()
    tcp.reachable = {"192.168.10.51"}
    with qtbot.waitSignal(service.device_finished, timeout=5000) as blocker:
        service.diagnose_device(device_id, "192.168.10.51")
    outcome: DeviceDiagnosticsOutcome = blocker.args[0]
    assert outcome.ping.reachable is False
    assert outcome.tcp_reachable is True and outcome.reachable is True
    assert outcome.check_method == "tcp" and outcome.response_time_ms == 3.5
    assert outcome.open_services == ()
    with db.session() as session:
        device = DeviceRepository(session).get(device_id)
        assert device.status == DeviceStatus.ONLINE.value and device.check_method == "tcp"
        # Существующее hostname не перезаписывается обратным именем.
        assert device.hostname == "known-host" or device.hostname is None

    # Если не отвечают ни ICMP, ни TCP — первая неудача переводит в «Не отвечает», но не в «Недоступно».
    service2, _, ping_probe, _, _, _, _ = _diagnostics_service(db, config, ping_reachable=set())
    with qtbot.waitSignal(service2.device_finished, timeout=5000) as fail_blocker:
        service2.diagnose_device(device_id, "192.168.10.51")
    failed_outcome: DeviceDiagnosticsOutcome = fail_blocker.args[0]
    assert failed_outcome.reachable is False
    with db.session() as session:
        device = DeviceRepository(session).get(device_id)
        assert device.status == DeviceStatus.UNREACHABLE.value and device.failed_checks == 1
    assert ping_probe.calls == [("192.168.10.51", 0.2)]  # type: ignore[attr-defined]
    assert service.shutdown(2000) is True and service2.shutdown(2000) is True


def test_monitor_cycle_disables_tcp_when_transparent_proxy_detected(db, config) -> None:
    with db.session() as session:
        DeviceRepository(session).record_discovery(make_observation("192.168.10.5", "AA:BB:CC:DD:EE:05"))
    ping = FakePingServiceProbe(set())
    tcp = FakeServiceTcpProbe({"192.168.10.5"})
    deps = _monitor_deps(db, config, FakeScanner(), ping, tcp)
    deps["tcp_intercepted_check"] = lambda: True
    result = run_monitor_cycle(**deps, cancel_event=threading.Event(), discovery_due=False)
    assert tcp.calls == []  # TCP-пробы не выполняются при перехвате трафика
    assert result.checked_count == 1 and result.online_count == 0
    assert result.unreachable_count == 1
    assert any("прокси/VPN" in warning for warning in result.warnings)
    with db.session() as session:
        device = DeviceRepository(session).get(1)
        assert device.status == DeviceStatus.UNREACHABLE.value and device.check_method == "icmp"

    # При живом ICMP устройство остаётся онлайн, даже когда TCP отключён.
    ping.reachable.add("192.168.10.5")
    result_online = run_monitor_cycle(**deps, cancel_event=threading.Event(), discovery_due=False)
    assert result_online.online_count == 1 and tcp.calls == []


def test_diagnostics_service_proxy_guard_skips_tcp_checks_and_device_ports(db, config, qapp, qtbot) -> None:
    with db.session() as session:
        device = (
            DeviceRepository(session)
            .record_discovery(make_observation("192.168.10.50", "AA:BB:CC:DD:EE:50"))
            .device
        )
        device_id = device.id
    service, _, _, connector_calls, resolver_calls, _, tcp = _diagnostics_service(
        db, config, ping_reachable={"192.168.10.50"}, proxy_detected=True
    )
    # Обычная TCP-проверка возвращает предупреждение, не выполняя подключение.
    with qtbot.waitSignal(service.checks_finished, timeout=4000) as tcp_blocker:
        service.check_tcp("192.168.10.60", 443)
    tcp_result = tcp_blocker.args[0].results[0]
    assert tcp_result.status == DiagnosticStatus.WARNING.value
    assert "прокси/VPN" in tcp_result.summary
    # DNS-проверка серверов тоже не выполняет TCP к порту 53.
    with qtbot.waitSignal(service.checks_finished, timeout=4000) as dns_blocker:
        service.check_dns_servers(["192.168.10.1"])
    assert dns_blocker.args[0].results[0].status == DiagnosticStatus.WARNING.value
    assert connector_calls == [] and resolver_calls == []
    # Диагностика устройства: ICMP работает, TCP-порты не проверяются и не показываются.
    with qtbot.waitSignal(service.device_finished, timeout=5000) as device_blocker:
        service.diagnose_device(device_id, "192.168.10.50")
    outcome: DeviceDiagnosticsOutcome = device_blocker.args[0]
    assert outcome.tcp_intercepted is True
    assert outcome.ping.reachable is True and outcome.reachable is True
    assert outcome.tcp_reachable is False and outcome.open_services == ()
    assert outcome.check_method == "icmp" and tcp.calls == []
    with db.session() as session:
        runs = list(session.scalars(select(DiagnosticRun).order_by(DiagnosticRun.id)))
        # Для устройства сохраняется только ICMP-результат — без фиктивных открытых портов.
        assert [run.check_type for run in runs] == [
            "tcp_connect",
            "dns_servers",
            "host_ping",
        ]
        assert all("192.168.10.50:" not in run.target for run in runs)
    assert service.shutdown(2000) is True
