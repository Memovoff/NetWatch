"""Тесты определения типов устройств и правил каталога (дедупликация, пользовательские данные)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.timeutil import utcnow
from core.device_detector import infer_device_type
from core.validators import normalize_mac
from database.models import Device, DeviceCheck, DeviceEvent
from database.repositories import DeviceRepository
from models.device import DeviceStatus, DeviceType, EventType
from tests.helpers import make_observation


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"ip_address": "192.168.1.1", "gateway": "192.168.1.1", "vendor": "Unknown"}, DeviceType.ROUTER),
        ({"ip_address": "192.168.1.10", "is_local": True, "vendor": "Intel Corporate"}, DeviceType.COMPUTER),
        (
            {"ip_address": "192.168.1.20", "hostname": "HP-LaserJet-M404", "open_ports": [9100]},
            DeviceType.PRINTER,
        ),
        ({"ip_address": "192.168.1.21", "vendor": "Canon Inc."}, DeviceType.PRINTER),
        ({"ip_address": "192.168.1.22", "open_ports": [631]}, DeviceType.PRINTER),
        (
            {"ip_address": "192.168.1.23", "hostname": "iPhone-Anna", "vendor": "Apple, Inc."},
            DeviceType.SMARTPHONE,
        ),
        (
            {"ip_address": "192.168.1.24", "open_ports": [62078], "vendor": "Apple, Inc."},
            DeviceType.SMARTPHONE,
        ),
        (
            {"ip_address": "192.168.1.25", "hostname": "Samsung-TV", "vendor": "Samsung Electronics"},
            DeviceType.SMART_TV,
        ),
        (
            {"ip_address": "192.168.1.26", "open_ports": [8008], "vendor": "Samsung Electronics"},
            DeviceType.SMART_TV,
        ),
        ({"ip_address": "192.168.1.27", "hostname": "DESKTOP-ABC", "vendor": "Realtek"}, DeviceType.COMPUTER),
        ({"ip_address": "192.168.1.28", "vendor": "ASUSTek COMPUTER INC."}, DeviceType.COMPUTER),
        ({"ip_address": "192.168.1.29", "open_ports": [3389], "vendor": "Unknown"}, DeviceType.COMPUTER),
        (
            {"ip_address": "192.168.1.30", "vendor": "Espressif Inc.", "hostname": "esp32-sensor"},
            DeviceType.IOT,
        ),
        ({"ip_address": "192.168.1.31", "vendor": "Shenzhen Sonoff Technologies"}, DeviceType.IOT),
        (
            {"ip_address": "192.168.1.32", "hostname": "unknown-box", "vendor": "Some Vendor"},
            DeviceType.UNKNOWN,
        ),
        # Производитель сам по себе не доказывает тип для Apple/Samsung/LG.
        ({"ip_address": "192.168.1.33", "vendor": "Apple, Inc."}, DeviceType.UNKNOWN),
        ({"ip_address": "192.168.1.34", "vendor": "Samsung Electronics"}, DeviceType.UNKNOWN),
        ({"ip_address": "192.168.1.35", "vendor": "LG Electronics"}, DeviceType.UNKNOWN),
        # Приоритет: шлюз важнее локального флага и портов.
        (
            {
                "ip_address": "192.168.1.36",
                "gateway": "192.168.1.36",
                "hostname": "printer",
                "open_ports": [9100],
            },
            DeviceType.ROUTER,
        ),
        (
            {"ip_address": "192.168.1.37", "vendor": "Apple, Inc.", "hostname": "MacBook-Pro"},
            DeviceType.COMPUTER,
        ),
    ],
)
def test_infer_device_type_uses_conservative_evidence(
    kwargs: dict[str, object], expected: DeviceType
) -> None:
    assert infer_device_type(**kwargs) == expected  # type: ignore[arg-type]


def test_new_device_created_with_identity_and_discovery_event(db) -> None:
    now = utcnow()
    with db.session() as session:
        repo = DeviceRepository(session)
        record = repo.record_discovery(
            make_observation("192.168.10.1", "d4-0d-ab-00-87-1c", is_gateway=True, now=now)
        )
        device = record.device
        assert record.created is True
        assert device.identity_key == "mac:D4:0D:AB:00:87:1C"
        assert device.mac_address == "D4:0D:AB:00:87:1C"
        assert device.status == DeviceStatus.ONLINE.value
        assert device.is_new is True and device.is_gateway is True
        assert device.detections == 1 and device.failed_checks == 0
        assert device.first_seen == now and device.last_seen == now
        assert [event.event_type for event in record.events] == [EventType.DEVICE_DISCOVERED.value]
        assert "192.168.10.1" in record.events[0].description


def test_rediscovery_does_not_duplicate_and_updates_metadata(db) -> None:
    start = utcnow() - timedelta(hours=2)
    with db.session() as session:
        repo = DeviceRepository(session)
        first = repo.record_discovery(
            make_observation(
                "192.168.10.10",
                "B4:0E:DE:39:1A:70",
                vendor="Old Vendor",
                hostname=None,
                device_type=DeviceType.COMPUTER,
                now=start,
            )
        )
        second = repo.record_discovery(
            make_observation(
                "192.168.10.10",
                "b4-0e-de-39-1a-70",
                vendor="Intel Corporate",
                hostname="workstation",
                device_type=DeviceType.COMPUTER,
                response_time_ms=5.0,
                check_method="icmp",
                now=start + timedelta(minutes=5),
            )
        )
        assert second.created is False
        assert second.device.id == first.device.id
        assert len(repo.list_all()) == 1
        device = second.device
        assert device.vendor == "Intel Corporate"
        assert device.hostname == "workstation"
        assert device.detections == 2
        assert device.is_new is False
        assert device.response_time_ms == 5.0 and device.check_method == "icmp"
        assert second.events == ()


def test_unknown_inferred_type_does_not_overwrite_known_inferred_type(db) -> None:
    with db.session() as session:
        repo = DeviceRepository(session)
        record = repo.record_discovery(
            make_observation("192.168.10.20", "00:11:22:33:44:55", device_type=DeviceType.PRINTER)
        )
        assert record.device.device_type == DeviceType.PRINTER.value
        again = repo.record_discovery(
            make_observation("192.168.10.20", "00:11:22:33:44:55", device_type=DeviceType.UNKNOWN)
        )
        assert again.device.device_type == DeviceType.PRINTER.value
        # Явно указанная пользователем категория не меняется даже при новом предположении.
        repo.update_user_fields(
            again.device.id,
            custom_name="",
            device_type=DeviceType.IOT,
            notes="",
            tags="",
            is_favorite=False,
            is_trusted=False,
        )
        third = repo.record_discovery(
            make_observation("192.168.10.20", "00:11:22:33:44:55", device_type=DeviceType.COMPUTER)
        )
        assert third.device.device_type == DeviceType.IOT.value
        assert third.device.type_source == "user"


def test_user_changes_survive_rescans_and_are_logged(db) -> None:
    with db.session() as session:
        repo = DeviceRepository(session)
        created = repo.record_discovery(
            make_observation("192.168.10.30", "AA:BB:CC:DD:EE:01", vendor="Acme", hostname="acme-box")
        )
        device_id = created.device.id
        updated, event = repo.update_user_fields(
            device_id,
            custom_name="  Мой   сервер  ",
            device_type=DeviceType.COMPUTER,
            notes="Заметка\r\nвторая строка\x00",
            tags="работа, важное, работа",
            is_favorite=True,
            is_trusted=True,
        )
        assert updated.custom_name == "Мой сервер"
        assert updated.notes == "Заметка\nвторая строка"
        assert updated.tags == ["работа", "важное"]
        assert updated.is_favorite and updated.is_trusted
        assert updated.type_source == "user" and updated.device_type == DeviceType.COMPUTER.value
        assert event.event_type == EventType.DEVICE_USER_UPDATED.value
        # Повторное сканирование с другими данными не затирает пользовательские поля.
        rescanned = repo.record_discovery(
            make_observation(
                "192.168.10.30",
                "AA:BB:CC:DD:EE:01",
                vendor="Acme",
                hostname="new-hostname",
                device_type=DeviceType.ROUTER,
            )
        )
        device = rescanned.device
        assert device.custom_name == "Мой сервер"
        assert device.notes == "Заметка\nвторая строка"
        assert device.tags == ["работа", "важное"]
        assert device.is_favorite and device.is_trusted
        assert device.hostname == "new-hostname"
        assert device.device_type == DeviceType.COMPUTER.value


def test_ip_change_updates_existing_device_and_logs_event(db) -> None:
    t0 = utcnow() - timedelta(days=1)
    with db.session() as session:
        repo = DeviceRepository(session)
        created = repo.record_discovery(make_observation("192.168.10.40", "AA:BB:CC:DD:EE:02", now=t0))
        device_id = created.device.id
        moved = repo.record_discovery(
            make_observation("192.168.10.41", "AA:BB:CC:DD:EE:02", now=t0 + timedelta(minutes=10))
        )
        assert moved.created is False
        assert moved.device.id == device_id and moved.device.ip_address == "192.168.10.41"
        assert len(repo.list_all()) == 1
        assert [event.event_type for event in moved.events] == [EventType.DEVICE_IP_CHANGED.value]
        assert "192.168.10.40 → 192.168.10.41" in moved.events[0].description
        assert moved.device.first_seen == t0


def test_mac_discovered_later_merges_ip_only_record_and_preserves_user_data(db) -> None:
    with db.session() as session:
        repo = DeviceRepository(session)
        ip_only = repo.record_discovery(
            make_observation("192.168.10.50", None, vendor=None, device_type=DeviceType.UNKNOWN)
        )
        device_id = ip_only.device.id
        repo.update_user_fields(
            device_id,
            custom_name="Принтер в офисе",
            device_type=DeviceType.PRINTER,
            notes="важная заметка",
            tags="офис",
            is_favorite=True,
            is_trusted=True,
        )
        repo.apply_check_result(
            device_id,
            reachable=False,
            response_time_ms=None,
            check_method="icmp",
            now=utcnow(),
            failure_threshold=3,
        )
        with_mac = repo.record_discovery(
            make_observation(
                "192.168.10.50", "AA:BB:CC:DD:EE:03", vendor="Brother", hostname="brother-printer"
            )
        )
        assert with_mac.created is False
        device = with_mac.device
        assert device.id == device_id
        assert device.mac_address == "AA:BB:CC:DD:EE:03"
        assert device.identity_key == "mac:AA:BB:CC:DD:EE:03"
        assert device.custom_name == "Принтер в офисе"
        assert device.device_type == DeviceType.PRINTER.value and device.type_source == "user"
        assert device.notes == "важная заметка" and device.tags == ["офис"]
        assert device.is_favorite and device.is_trusted
        assert len(repo.list_all()) == 1
        assert session.scalar(select(DeviceCheck).where(DeviceCheck.device_id == device_id)) is not None
        event_types = [event.event_type for event in with_mac.events]
        assert EventType.DEVICE_MAC_CHANGED.value in event_types
        assert EventType.DEVICE_ONLINE.value in event_types
        # Все события остались привязаны к той же записи.
        events = list(session.scalars(select(DeviceEvent).where(DeviceEvent.device_id == device_id)))
        assert len(events) >= 4


def test_merge_prefers_existing_user_fields_when_target_has_none(db) -> None:
    with db.session() as session:
        repo = DeviceRepository(session)
        # Сначала запись с MAC без пользовательских данных, затем IP-запись с именем.
        mac_record = repo.record_discovery(
            make_observation(
                "192.168.10.60", "AA:BB:CC:DD:EE:04", hostname="printer", device_type=DeviceType.PRINTER
            )
        )
        initial_detections = mac_record.device.detections
        # Имитируем ситуацию, когда IP-устройство было создано отдельно без MAC и с заметкой.
        orphan = Device(
            identity_key="ip:192.168.10.61",
            ip_address="192.168.10.61",
            mac_address=None,
            hostname=None,
            vendor="Brother",
            device_type=DeviceType.PRINTER.value,
            type_source="user",
            custom_name="Старое имя",
            notes="заметка",
            tags_json='["тег"]',
            is_favorite=True,
            is_trusted=False,
            is_new=False,
            is_local=False,
            is_gateway=False,
            status=DeviceStatus.ONLINE.value,
            first_seen=utcnow() - timedelta(days=3),
            last_seen=utcnow() - timedelta(days=1),
            detections=4,
            failed_checks=0,
        )
        session.add(orphan)
        session.flush()
        merged = repo.record_discovery(
            make_observation("192.168.10.61", "AA:BB:CC:DD:EE:04", vendor="Brother", hostname="brother-2")
        )
        assert merged.device.id == mac_record.device.id
        assert merged.device.custom_name == "Старое имя"
        assert merged.device.notes == "заметка" and merged.device.tags == ["тег"]
        assert merged.device.is_favorite is True
        assert merged.device.type_source == "user"
        assert merged.device.detections == initial_detections + 4 + 1
        assert repo.get(orphan.id) is None
        assert len(repo.list_all()) == 1


def test_ip_reused_by_different_mac_creates_new_device(db) -> None:
    with db.session() as session:
        repo = DeviceRepository(session)
        old = repo.record_discovery(make_observation("192.168.10.70", "AA:BB:CC:DD:EE:05", vendor="Vendor A"))
        new = repo.record_discovery(make_observation("192.168.10.70", "AA:BB:CC:DD:EE:06", vendor="Vendor B"))
        assert new.created is True
        assert new.device.id != old.device.id
        assert new.device.identity_key == "mac:AA:BB:CC:DD:EE:06"
        all_devices = repo.list_all()
        assert len(all_devices) == 2
        # Старая запись не перезаписана.
        old_after = repo.get(old.device.id)
        assert old_after is not None and old_after.mac_address == "AA:BB:CC:DD:EE:05"


def test_record_without_mac_matches_existing_device_by_ip(db) -> None:
    with db.session() as session:
        repo = DeviceRepository(session)
        created = repo.record_discovery(
            make_observation("192.168.10.80", None, device_type=DeviceType.UNKNOWN)
        )
        assert created.device.identity_key == "ip:192.168.10.80"
        again = repo.record_discovery(make_observation("192.168.10.80", None, hostname="found-name"))
        assert again.created is False and again.device.id == created.device.id
        assert again.device.hostname == "found-name"
        assert len(repo.list_all()) == 1
        # Если появился MAC, запись получает надёжный идентификатор.
        attached = repo.record_discovery(make_observation("192.168.10.80", "AA:BB:CC:DD:EE:07"))
        assert attached.device.identity_key == "mac:AA:BB:CC:DD:EE:07"


def test_new_flags_are_reset_and_existing_cleared_on_full_scan(db) -> None:
    with db.session() as session:
        repo = DeviceRepository(session)
        first = repo.record_discovery(make_observation("192.168.10.90", "AA:BB:CC:DD:EE:08"))
        second = repo.record_discovery(make_observation("192.168.10.91", "AA:BB:CC:DD:EE:09"))
        assert first.device.is_new and second.device.is_new
        repo.reset_new_flags()
        assert repo.stats().new == 0
        rescanned = repo.record_discovery(make_observation("192.168.10.90", "AA:BB:CC:DD:EE:08"))
        assert rescanned.device.is_new is False
        third = repo.record_discovery(make_observation("192.168.10.92", "AA:BB:CC:DD:EE:0A"))
        assert third.device.is_new is True
        assert repo.stats().new == 1


def test_network_roles_sync_marks_gateway_and_local(db) -> None:
    with db.session() as session:
        repo = DeviceRepository(session)
        gateway = repo.record_discovery(
            make_observation("192.168.10.1", "AA:BB:CC:DD:EE:10", is_gateway=True)
        )
        local = repo.record_discovery(make_observation("192.168.10.232", "AA:BB:CC:DD:EE:11", is_local=True))
        other = repo.record_discovery(make_observation("192.168.10.50", "AA:BB:CC:DD:EE:12"))
        repo.set_network_roles(gateway="192.168.10.2", local_ip="192.168.10.233")
        assert repo.get(gateway.device.id).is_gateway is False
        assert repo.get(other.device.id).is_gateway is False
        assert repo.get(local.device.id).is_local is False
        repo.set_network_roles(gateway="192.168.10.1", local_ip="192.168.10.232")
        assert repo.get(gateway.device.id).is_gateway is True
        assert repo.get(local.device.id).is_local is True


def test_mark_unanswered_only_marks_online_non_local_devices_in_range(db) -> None:
    with db.session() as session:
        repo = DeviceRepository(session)
        gateway = repo.record_discovery(
            make_observation("192.168.10.1", "AA:BB:CC:DD:EE:20", is_gateway=True)
        )
        local = repo.record_discovery(make_observation("192.168.10.232", "AA:BB:CC:DD:EE:21", is_local=True))
        missing = repo.record_discovery(make_observation("192.168.10.50", "AA:BB:CC:DD:EE:22"))
        outside = repo.record_discovery(make_observation("192.168.20.50", "AA:BB:CC:DD:EE:23"))
        now = utcnow()
        events = repo.mark_unanswered(["192.168.10.1", "192.168.10.50", "192.168.10.232"], now=now)
        assert {event.device_id for event in events} == {gateway.device.id, missing.device.id}
        assert all(event.event_type == EventType.DEVICE_UNREACHABLE.value for event in events)
        assert repo.get(missing.device.id).status == DeviceStatus.UNREACHABLE.value
        assert repo.get(missing.device.id).failed_checks == 1
        # Шлюз также отмечается как не ответивший, если он входит в диапазон и не найден.
        assert repo.get(gateway.device.id).status == DeviceStatus.UNREACHABLE.value
        # Локальный компьютер и устройства вне диапазона не затрагиваются.
        assert repo.get(local.device.id).status == DeviceStatus.ONLINE.value
        assert repo.get(outside.device.id).status == DeviceStatus.ONLINE.value
        checks = list(session.scalars(select(DeviceCheck).where(DeviceCheck.device_id == missing.device.id)))
        assert len(checks) == 1 and checks[0].status == DeviceStatus.UNREACHABLE.value
        # Повторное сканирование не создаёт лавину одинаковых событий.
        again = repo.mark_unanswered(["192.168.10.50", "192.168.10.1"], now=now + timedelta(minutes=1))
        assert again == []
        assert repo.mark_unanswered([], now=now) == []


def test_apply_check_result_requires_threshold_and_logs_transitions(db) -> None:
    t0 = utcnow()
    with db.session() as session:
        repo = DeviceRepository(session)
        device = repo.record_discovery(make_observation("192.168.10.100", "AA:BB:CC:DD:EE:30", now=t0)).device
        first = repo.apply_check_result(
            device.id,
            reachable=False,
            response_time_ms=None,
            check_method="icmp+tcp",
            now=t0 + timedelta(seconds=5),
            failure_threshold=2,
        )
        assert first.device.status == DeviceStatus.UNREACHABLE.value
        assert first.device.failed_checks == 1
        assert [event.event_type for event in first.events] == [EventType.DEVICE_UNREACHABLE.value]
        second = repo.apply_check_result(
            device.id,
            reachable=False,
            response_time_ms=None,
            check_method="icmp+tcp",
            now=t0 + timedelta(seconds=10),
            failure_threshold=2,
        )
        assert second.device.status == DeviceStatus.OFFLINE.value
        assert second.device.failed_checks == 2
        assert [event.event_type for event in second.events] == [EventType.DEVICE_OFFLINE.value]
        third = repo.apply_check_result(
            device.id,
            reachable=False,
            response_time_ms=None,
            check_method="icmp+tcp",
            now=t0 + timedelta(seconds=15),
            failure_threshold=2,
        )
        assert third.device.status == DeviceStatus.OFFLINE.value and third.events == ()
        assert third.device.failed_checks == 3
        recovered = repo.apply_check_result(
            device.id,
            reachable=True,
            response_time_ms=6.5,
            check_method="icmp",
            now=t0 + timedelta(seconds=20),
            failure_threshold=2,
        )
        assert recovered.device.status == DeviceStatus.ONLINE.value
        assert recovered.device.failed_checks == 0
        assert recovered.device.response_time_ms == 6.5
        assert recovered.device.last_seen == t0 + timedelta(seconds=20)
        assert [event.event_type for event in recovered.events] == [EventType.DEVICE_ONLINE.value]
        healthy = repo.apply_check_result(
            device.id,
            reachable=True,
            response_time_ms=4.0,
            check_method="icmp",
            now=t0 + timedelta(seconds=25),
            failure_threshold=2,
        )
        assert healthy.events == ()
        checks = list(session.scalars(select(DeviceCheck).where(DeviceCheck.device_id == device.id)))
        assert len(checks) == 5
        assert sum(1 for check in checks if check.status == DeviceStatus.ONLINE.value) == 2
        assert (
            repo.apply_check_result(
                999999, reachable=True, response_time_ms=1.0, check_method="icmp", now=t0, failure_threshold=2
            )
            is None
        )


def test_threshold_one_marks_offline_immediately(db) -> None:
    with db.session() as session:
        repo = DeviceRepository(session)
        device = repo.record_discovery(make_observation("192.168.10.101", "AA:BB:CC:DD:EE:31")).device
        result = repo.apply_check_result(
            device.id,
            reachable=False,
            response_time_ms=None,
            check_method="icmp+tcp",
            now=utcnow(),
            failure_threshold=1,
        )
        assert result.device.status == DeviceStatus.OFFLINE.value
        assert [event.event_type for event in result.events] == [EventType.DEVICE_OFFLINE.value]


def test_stats_and_history_entries(db) -> None:
    t0 = utcnow() - timedelta(minutes=30)
    with db.session() as session:
        repo = DeviceRepository(session)
        online = repo.record_discovery(make_observation("192.168.10.110", "AA:BB:CC:DD:EE:40", now=t0)).device
        offline = repo.record_discovery(
            make_observation("192.168.10.111", "AA:BB:CC:DD:EE:41", now=t0)
        ).device
        unreachable = repo.record_discovery(
            make_observation("192.168.10.112", "AA:BB:CC:DD:EE:42", now=t0)
        ).device
        for _ in range(2):
            repo.apply_check_result(
                offline.id,
                reachable=False,
                response_time_ms=None,
                check_method="icmp+tcp",
                now=t0 + timedelta(minutes=1),
                failure_threshold=2,
            )
        repo.apply_check_result(
            unreachable.id,
            reachable=False,
            response_time_ms=None,
            check_method="icmp+tcp",
            now=t0 + timedelta(minutes=1),
            failure_threshold=2,
        )
        repo.apply_check_result(
            online.id,
            reachable=True,
            response_time_ms=2.0,
            check_method="icmp",
            now=t0 + timedelta(minutes=1),
            failure_threshold=2,
        )
        stats = repo.stats()
        assert (stats.total, stats.online, stats.unreachable, stats.offline, stats.new) == (3, 1, 1, 1, 3)
        assert stats.unavailable == 2
        history = repo.history_entries(offline.id, limit=10)
        assert len(history) >= 3
        assert history == sorted(history, key=lambda entry: entry.timestamp, reverse=True)
        assert any(entry.title == "Устройство недоступно" for entry in history)
        assert repo.history_entries(999999) == []


def test_update_user_fields_validates_and_sanitizes(db) -> None:
    with db.session() as session:
        repo = DeviceRepository(session)
        device = repo.record_discovery(make_observation("192.168.10.120", "AA:BB:CC:DD:EE:50")).device
        with pytest.raises(ValueError):
            repo.update_user_fields(
                device.id,
                custom_name="",
                device_type="hacker",
                notes="",
                tags="",
                is_favorite=False,
                is_trusted=False,
            )
        with pytest.raises(LookupError):
            repo.update_user_fields(
                999999,
                custom_name="",
                device_type=DeviceType.UNKNOWN,
                notes="",
                tags="",
                is_favorite=False,
                is_trusted=False,
            )
        updated, _ = repo.update_user_fields(
            device.id,
            custom_name="x" * 300,
            device_type=DeviceType.ROUTER,
            notes="n" * 5000,
            tags=[f"t{i}" for i in range(20)],
            is_favorite=False,
            is_trusted=False,
        )
        assert len(updated.custom_name) == 100
        assert len(updated.notes) == 2000
        assert len(updated.tags) == 10
        # Сохранение без смены категории не фиксирует предположительную категорию как пользовательскую.
        assert updated.type_source == "inferred"
        assert updated.device_type == DeviceType.ROUTER.value
        # Явная смена категории фиксируется как пользовательская.
        changed, _ = repo.update_user_fields(
            device.id,
            custom_name="",
            device_type=DeviceType.SMARTPHONE,
            notes="",
            tags="",
            is_favorite=False,
            is_trusted=False,
        )
        assert changed.type_source == "user" and changed.device_type == DeviceType.SMARTPHONE.value


def test_set_hostname_if_missing_only_fills_empty(db) -> None:
    with db.session() as session:
        repo = DeviceRepository(session)
        device = repo.record_discovery(
            make_observation("192.168.10.130", "AA:BB:CC:DD:EE:60", hostname=None)
        ).device
        assert repo.set_hostname_if_missing(device.id, "reverse.local.") is True
        assert repo.get(device.id).hostname == "reverse.local"
        assert repo.set_hostname_if_missing(device.id, "other.local") is False
        assert repo.get(device.id).hostname == "reverse.local"
        assert repo.set_hostname_if_missing(999999, "x") is False
        empty = repo.record_discovery(
            make_observation("192.168.10.131", "AA:BB:CC:DD:EE:61", hostname=None)
        ).device
        assert repo.set_hostname_if_missing(empty.id, "   ") is False


def test_normalize_mac_from_scanner_is_safe_for_repository(db) -> None:
    # Некорректный MAC не должен ломать запись: устройство сохраняется без MAC.
    with db.session() as session:
        repo = DeviceRepository(session)
        record = repo.record_discovery(make_observation("192.168.10.140", "not-a-mac"))
        assert record.device.mac_address is None
        assert record.device.identity_key == "ip:192.168.10.140"
    assert normalize_mac("AA:BB:CC:DD:EE:FF") == "AA:BB:CC:DD:EE:FF"
