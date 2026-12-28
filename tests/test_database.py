"""Тесты SQLite, миграций, репозиториев и параллельного доступа."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import func, select, text

from app.timeutil import utcnow
from database.connection import Database
from database.migrations import Migration, MigrationManager
from database.models import Base, Device, DeviceCheck, DeviceEvent
from database.repositories import (
    DeviceRepository,
    DiagnosticRepository,
    EventRepository,
    HistoryMaintenanceRepository,
    ScanSessionRepository,
    SettingsRepository,
)
from models.device import DiagnosticStatus, EventType, ScanStatus
from tests.helpers import make_observation


def test_baseline_migration_creates_schema_and_is_idempotent(db) -> None:
    manager = MigrationManager(db.engine)
    assert manager.current_version() == 1
    assert manager.migrate() == []
    with db.engine.connect() as connection:
        tables = {
            row[0] for row in connection.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert {
        "devices",
        "scan_sessions",
        "device_events",
        "device_checks",
        "diagnostic_runs",
        "settings",
    } <= tables
    with db.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        journal_mode = connection.exec_driver_sql("PRAGMA journal_mode").scalar_one()
    assert str(journal_mode).lower() == "wal"


def test_custom_migration_is_applied_atomically_and_preserves_data(tmp_path) -> None:
    database = Database(tmp_path / "migration.db")
    try:
        MigrationManager(database.engine).migrate()
        with database.session() as session:
            SettingsRepository(session).set("key", "value")

        def add_column(connection) -> None:
            connection.exec_driver_sql("ALTER TABLE settings ADD COLUMN note TEXT NOT NULL DEFAULT ''")

        migrations = (
            Migration(1, "initial", Base.metadata.create_all),
            Migration(2, "add_note", add_column),
        )
        manager = MigrationManager(database.engine, migrations)
        assert manager.migrate() == [2]
        assert manager.current_version() == 2
        with database.session() as session:
            assert SettingsRepository(session).get("key") == "value"
            row = session.execute(text("SELECT key, note FROM settings")).one()
            assert tuple(row) == ("key", "")
        assert manager.migrate() == []
    finally:
        database.dispose()


def test_failed_migration_does_not_advance_version(tmp_path) -> None:
    database = Database(tmp_path / "failed.db")
    try:
        base = MigrationManager(database.engine)
        baseline = base._migrations[0]

        def broken(connection) -> None:
            connection.exec_driver_sql("CREATE TABLE temp_table (id INTEGER)")
            raise RuntimeError("boom")

        manager = MigrationManager(
            database.engine,
            (
                baseline,
                Migration(2, "broken", broken),
            ),
        )
        with pytest.raises(RuntimeError, match="boom"):
            manager.migrate()
        assert manager.current_version() == 1
        with database.engine.connect() as connection:
            exists = connection.exec_driver_sql(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='temp_table'"
            ).scalar_one()
        assert exists == 0
    finally:
        database.dispose()


def test_migration_manager_validation_and_newer_database(tmp_path) -> None:
    database = Database(tmp_path / "newer.db")
    try:
        MigrationManager(database.engine).migrate()
        with database.engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA user_version = 99")
        with pytest.raises(RuntimeError, match="новее"):
            MigrationManager(database.engine).migrate()
        baseline = MigrationManager(database.engine)._migrations[0]
        with pytest.raises(ValueError):
            MigrationManager(database.engine, (Migration(2, "no-first", lambda c: None),))
        with pytest.raises(ValueError):
            MigrationManager(
                database.engine,
                (baseline, Migration(3, "gap", lambda c: None)),
            )
        with pytest.raises(ValueError):
            MigrationManager(
                database.engine,
                (baseline, Migration(1, "duplicate", lambda c: None)),
            )
    finally:
        database.dispose()


def test_settings_repository_upsert_and_enumeration(db) -> None:
    with db.session() as session:
        repo = SettingsRepository(session)
        assert repo.get("missing") is None
        repo.set("a", "1")
        repo.set("b", "2")
        repo.set("a", "3")
        assert repo.get("a") == "3"
        assert repo.get_all() == {"a": "3", "b": "2"}
    with db.session() as session:
        assert SettingsRepository(session).get("a") == "3"


def test_event_and_scan_repositories_filters_and_ordering(db) -> None:
    now = utcnow()
    with db.session() as session:
        devices = DeviceRepository(session)
        first = devices.record_discovery(
            make_observation("192.168.10.1", "AA:BB:CC:DD:EE:01", now=now - timedelta(hours=3))
        ).device
        second = devices.record_discovery(
            make_observation("192.168.10.2", "AA:BB:CC:DD:EE:02", now=now - timedelta(hours=2))
        ).device
        events = EventRepository(session)
        devices.apply_check_result(
            first.id,
            reachable=False,
            response_time_ms=None,
            check_method="icmp",
            now=now - timedelta(hours=1),
            failure_threshold=2,
        )
        all_events = events.list_events(limit=50)
        assert len(all_events) == 3
        assert all_events[0].event_type == EventType.DEVICE_UNREACHABLE.value
        assert all_events == sorted(all_events, key=lambda item: item.timestamp, reverse=True)
        by_device = events.list_events(device_id=first.id)
        assert len(by_device) == 2 and all(event.device_id == first.id for event in by_device)
        by_type = events.list_events(event_types=[EventType.DEVICE_DISCOVERED.value])
        assert len(by_type) == 2 and all(event.event_type == "device_discovered" for event in by_type)
        assert events.list_events(since=now - timedelta(minutes=30)) == []
        assert events.recent(limit=1)[0].event_type == "device_unreachable"
        assert events.count() == 3
        assert second.id != first.id
        # Пустой список типов означает отсутствие фильтра по типу.
        assert len(events.list_events(event_types=[])) == 3


def test_scan_session_repository_lifecycle_and_chart_points(db) -> None:
    now = utcnow()
    with db.session() as session:
        repo = ScanSessionRepository(session)
        running = repo.create(
            network_range="192.168.10.0/24",
            interface_name="Wi-Fi",
            scan_mode="fast",
            total_count=254,
            started_at=now - timedelta(minutes=2),
        )
        assert running.status == ScanStatus.RUNNING.value
        assert repo.latest_completed() is None
        repo.mark_interrupted(now=now - timedelta(minutes=1))
        assert repo.get(running.id).status == ScanStatus.INTERRUPTED.value
        assert repo.get(running.id).finished_at is not None
        completed_times = []
        for index, count in enumerate([5, 8, 3]):
            started = now - timedelta(hours=3 - index)
            item = repo.create(
                network_range="192.168.1.0/24",
                interface_name="Ethernet",
                scan_mode="extended",
                total_count=254,
                started_at=started,
            )
            item.status = ScanStatus.COMPLETED.value
            item.finished_at = started + timedelta(seconds=20)
            item.discovered_count = count
            item.online_count = count
            completed_times.append(item)
        cancelled = repo.create(
            network_range="192.168.1.0/24",
            interface_name="Ethernet",
            scan_mode="fast",
            total_count=254,
            started_at=now,
        )
        cancelled.status = ScanStatus.CANCELLED.value
        cancelled.finished_at = now + timedelta(seconds=5)
        session.flush()
        assert repo.latest_completed().id == completed_times[-1].id
        points = repo.chart_points(limit=2)
        assert [item.discovered_count for item in points] == [8, 3]
        assert repo.list_sessions(status="cancelled")[0].id == cancelled.id
        assert len(repo.list_sessions(limit=2)) == 2
        assert repo.list_sessions(since=now + timedelta(minutes=1)) == []
        assert repo.count() == 5


def test_diagnostics_and_history_maintenance(db) -> None:
    now = utcnow()
    old = now - timedelta(days=120)
    with db.session() as session:
        devices = DeviceRepository(session)
        device = devices.record_discovery(
            make_observation("192.168.10.1", "AA:BB:CC:DD:EE:01", now=old)
        ).device
        old_session = ScanSessionRepository(session).create(
            network_range="192.168.10.0/24",
            interface_name="Wi-Fi",
            scan_mode="fast",
            total_count=10,
            started_at=old,
        )
        old_session.status = "completed"
        EventRepository(session)
        old_event = DeviceEvent(
            device_id=device.id,
            session_id=old_session.id,
            event_type="device_discovered",
            timestamp=old,
            description="old",
        )
        linked_event = DeviceEvent(
            device_id=device.id,
            session_id=old_session.id,
            event_type="device_discovered",
            timestamp=now,
            description="linked to old session",
        )
        new_event = DeviceEvent(
            device_id=device.id, event_type="device_discovered", timestamp=now, description="new"
        )
        session.add_all([old_event, linked_event, new_event])
        session.add(DeviceCheck(device_id=device.id, checked_at=old, status="online", check_method="icmp"))
        session.add(DeviceCheck(device_id=device.id, checked_at=now, status="online", check_method="icmp"))
        session.flush()
        diag = DiagnosticRepository(session)
        from core.network_diagnostics import DiagnosticResult

        old_result = DiagnosticResult(
            "host_ping", "192.168.10.1", DiagnosticStatus.SUCCESS.value, 5, "ok", "ok", None
        )
        new_result = DiagnosticResult(
            "tcp_connect", "192.168.10.1:80", DiagnosticStatus.FAILED.value, 50, "fail", "fail", "cause"
        )
        diag.add_many("old-group", [old_result], created_at=old)
        runs = diag.add_many("new-group", [new_result], created_at=now)
        assert len(diag.list_by_group("new-group")) == 1
        assert diag.list_runs(status="failed")[0].id == runs[0].id
        assert len(diag.list_runs(check_type="tcp_connect")) == 1
        assert len(diag.list_runs(since=now - timedelta(hours=1))) == 1
        assert diag.count() == 2
        session.flush()
        maintenance = HistoryMaintenanceRepository(session)
        pruned = maintenance.prune_before(now - timedelta(days=90))
        # Удаляются два старых события: автоматическое «Обнаружено устройство» и old_event.
        assert pruned == {"checks": 1, "events": 2, "diagnostics": 1, "scans": 1}
        assert EventRepository(session).count() == 2
        assert DiagnosticRepository(session).count() == 1
        assert ScanSessionRepository(session).count() == 0
        assert DeviceRepository(session).stats().total == 1
        # Старый сеанс удалён, ссылка session_id в связанном событии обнулена внешним ключом.
        session.expire_all()
        linked_row = session.get(DeviceEvent, linked_event.id)
        assert linked_row is not None and linked_row.session_id is None
        new_row = session.get(DeviceEvent, new_event.id)
        assert new_row is not None
        cleared = maintenance.clear_all()
        assert cleared == {"checks": 1, "events": 2, "diagnostics": 1, "scans": 0}
        assert EventRepository(session).count() == 0
        assert DeviceRepository(session).stats().total == 1


def test_foreign_keys_cascade_checks_and_null_event_reference(db) -> None:
    with db.session() as session:
        repo = DeviceRepository(session)
        device = repo.record_discovery(make_observation("192.168.10.1", "AA:BB:CC:DD:EE:01")).device
        repo.apply_check_result(
            device.id,
            reachable=True,
            response_time_ms=1.0,
            check_method="icmp",
            now=utcnow(),
            failure_threshold=2,
        )
        device_id = device.id
        session.delete(device)
        session.flush()
        assert (
            session.scalar(select(func.count(DeviceCheck.id)).where(DeviceCheck.device_id == device_id)) == 0
        )
        event = session.scalar(select(DeviceEvent).where(DeviceEvent.event_type == "device_discovered"))
        assert event is not None and event.device_id is None
        assert session.get(Device, device_id) is None


def test_concurrent_sessions_can_write_without_locking_errors(db) -> None:
    def worker(index: int) -> tuple[int, int]:
        with db.session() as session:
            repo = DeviceRepository(session)
            device = repo.record_discovery(
                make_observation(
                    f"10.1.0.{index}",
                    f"AA:BB:CC:DD:{index:02X}:01",
                    vendor=f"Vendor {index}",
                    now=utcnow(),
                )
            ).device
            for _ in range(3):
                repo.apply_check_result(
                    device.id,
                    reachable=True,
                    response_time_ms=1.0 + index,
                    check_method="icmp",
                    now=utcnow(),
                    failure_threshold=2,
                )
            return device.id, repo.stats().total

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(worker, range(1, 7)))
    assert len({device_id for device_id, _ in results}) == 6
    with db.session() as session:
        assert DeviceRepository(session).stats().total == 6
        assert session.scalar(select(func.count(DeviceCheck.id))) == 18
        assert session.scalar(select(func.count(DeviceEvent.id))) == 6
