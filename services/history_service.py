"""История сети: выборки с фильтрами, очистка и Retention Policy."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.constants import EVENT_TYPE_TO_GROUP
from app.timeutil import utcnow
from core.event_manager import EventManager
from database.connection import Database
from database.models import DeviceEvent, DiagnosticRun, ScanSession
from database.repositories import (
    DiagnosticRepository,
    EventRepository,
    HistoryMaintenanceRepository,
    ScanSessionRepository,
)

PERIODS: dict[str, str] = {
    "all": "За всё время",
    "today": "Сегодня",
    "7d": "Последние 7 дней",
    "30d": "Последние 30 дней",
}

EVENT_GROUP_TYPES: dict[str, tuple[str, ...]] = {}
for _event_type, _group in EVENT_TYPE_TO_GROUP.items():
    EVENT_GROUP_TYPES.setdefault(_group, ())
    EVENT_GROUP_TYPES[_group] = (*EVENT_GROUP_TYPES[_group], _event_type)


def cutoff_for_period(period: str, *, now: datetime | None = None) -> datetime | None:
    if period == "all":
        return None
    current = now or utcnow()
    if period == "today":
        local_now = current.replace(tzinfo=UTC).astimezone()
        local_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        return local_midnight.astimezone(UTC).replace(tzinfo=None)
    if period == "7d":
        return current - timedelta(days=7)
    if period == "30d":
        return current - timedelta(days=30)
    raise ValueError("Неизвестный период истории")


class HistoryService:
    def __init__(self, db: Database, events: EventManager) -> None:
        self._db = db
        self._events = events

    def query_events(
        self,
        *,
        period: str = "all",
        device_id: int | None = None,
        group: str | None = None,
        limit: int = 300,
    ) -> list[DeviceEvent]:
        since = cutoff_for_period(period)
        event_types = EVENT_GROUP_TYPES.get(group) if group else None
        if group and not event_types:
            return []
        with self._db.session() as session:
            return EventRepository(session).list_events(
                limit=limit, device_id=device_id, event_types=event_types, since=since
            )

    def query_scans(
        self,
        *,
        period: str = "all",
        status: str | None = None,
        limit: int = 300,
    ) -> list[ScanSession]:
        since = cutoff_for_period(period)
        with self._db.session() as session:
            return ScanSessionRepository(session).list_sessions(limit=limit, status=status, since=since)

    def query_diagnostics(
        self,
        *,
        period: str = "all",
        status: str | None = None,
        limit: int = 300,
    ) -> list[DiagnosticRun]:
        since = cutoff_for_period(period)
        with self._db.session() as session:
            return DiagnosticRepository(session).list_runs(limit=limit, status=status, since=since)

    def clear_all(self) -> dict[str, int]:
        with self._db.session() as session:
            counts = HistoryMaintenanceRepository(session).clear_all()
        self._events.notify_history_changed()
        return counts

    def prune_old(self, retention_days: int, *, now: datetime | None = None) -> dict[str, int]:
        days = max(1, int(retention_days))
        cutoff = (now or utcnow()) - timedelta(days=days)
        with self._db.session() as session:
            counts = HistoryMaintenanceRepository(session).prune_before(cutoff)
        return counts
