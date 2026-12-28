"""Репозитории: параметризованные запросы и правила сохранения данных."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.constants import EVENT_TYPE_LABELS, STATUS_LABELS
from app.timeutil import utcnow
from core.validators import (
    normalize_mac,
    normalize_tags,
    sanitize_notes,
    sanitize_single_line,
    validate_ipv4,
)
from database.models import (
    Device,
    DeviceCheck,
    DeviceEvent,
    DiagnosticRun,
    ScanSession,
    Setting,
)
from models.device import DeviceStatus, DeviceType, EventType, ScanStatus


@dataclass(frozen=True, slots=True)
class DiscoveryObservation:
    ip_address: str
    mac_address: str | None
    vendor: str | None
    hostname: str | None
    device_type: DeviceType
    status: DeviceStatus
    response_time_ms: float | None
    check_method: str
    is_gateway: bool
    is_local: bool
    now: datetime


@dataclass(frozen=True, slots=True)
class DiscoveryRecord:
    device: Device
    created: bool
    events: tuple[DeviceEvent, ...]


@dataclass(frozen=True, slots=True)
class CheckApplyResult:
    device: Device
    events: tuple[DeviceEvent, ...]


@dataclass(frozen=True, slots=True)
class DeviceStats:
    total: int
    online: int
    unreachable: int
    offline: int
    unknown: int
    new: int
    favorites: int
    trusted: int

    @property
    def unavailable(self) -> int:
        return self.unreachable + self.offline


@dataclass(frozen=True, slots=True)
class DeviceHistoryEntry:
    timestamp: datetime
    kind: str
    title: str
    description: str
    status: str | None = None


def _json(data: dict[str, Any] | None) -> str:
    return json.dumps(data or {}, ensure_ascii=False, default=str)


def _deleted_rows(result: object) -> int:
    return int(getattr(result, "rowcount", 0) or 0)


def add_device_event(
    session: Session,
    *,
    device_id: int | None,
    event_type: EventType | str,
    description: str,
    timestamp: datetime,
    metadata: dict[str, Any] | None = None,
    session_id: int | None = None,
) -> DeviceEvent:
    event = DeviceEvent(
        device_id=device_id,
        session_id=session_id,
        event_type=str(event_type),
        timestamp=timestamp,
        description=description,
        metadata_json=_json(metadata),
    )
    session.add(event)
    session.flush()
    return event


class DeviceRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list_all(self) -> list[Device]:
        return list(self.session.scalars(select(Device).order_by(Device.id)))

    def get(self, device_id: int) -> Device | None:
        return self.session.get(Device, device_id)

    def get_by_mac(self, mac_address: str | None) -> Device | None:
        normalized = normalize_mac(mac_address)
        if normalized is None:
            return None
        return self.session.scalar(select(Device).where(Device.mac_address == normalized))

    def reset_new_flags(self) -> None:
        self.session.execute(update(Device).values(is_new=False))
        self.session.flush()

    def set_network_roles(self, *, gateway: str | None, local_ip: str | None) -> None:
        gateway_ip = validate_ipv4(gateway) if gateway else None
        local = validate_ipv4(local_ip) if local_ip else None
        for device in self.list_all():
            device.is_gateway = gateway_ip is not None and device.ip_address == gateway_ip
            device.is_local = local is not None and device.ip_address == local
        self.session.flush()

    def stats(self) -> DeviceStats:
        counts = {status.value: 0 for status in DeviceStatus}
        rows = self.session.execute(select(Device.status, func.count(Device.id)).group_by(Device.status))
        for status_value, count in rows:
            counts[str(status_value)] = int(count)
        total = int(self.session.scalar(select(func.count(Device.id))) or 0)
        new_count = int(
            self.session.scalar(select(func.count(Device.id)).where(Device.is_new.is_(True))) or 0
        )
        favorites = int(
            self.session.scalar(select(func.count(Device.id)).where(Device.is_favorite.is_(True))) or 0
        )
        trusted = int(
            self.session.scalar(select(func.count(Device.id)).where(Device.is_trusted.is_(True))) or 0
        )
        return DeviceStats(
            total=total,
            online=counts[DeviceStatus.ONLINE.value],
            unreachable=counts[DeviceStatus.UNREACHABLE.value],
            offline=counts[DeviceStatus.OFFLINE.value],
            unknown=counts[DeviceStatus.UNKNOWN.value],
            new=new_count,
            favorites=favorites,
            trusted=trusted,
        )

    def _find_for_observation(self, ip_address: str, mac: str | None) -> tuple[Device | None, Device | None]:
        by_mac = self.session.scalar(select(Device).where(Device.mac_address == mac)) if mac else None
        identity_ip = self.session.scalar(select(Device).where(Device.identity_key == f"ip:{ip_address}"))
        if by_mac is not None:
            return by_mac, identity_ip
        if identity_ip is not None:
            return identity_ip, None
        by_ip = self.session.scalar(
            select(Device)
            .where(Device.ip_address == ip_address)
            .order_by((Device.mac_address.is_(None)).desc(), Device.id.asc())
        )
        if by_ip is not None and mac and by_ip.mac_address not in (None, mac):
            # IP перешёл к устройству с другим MAC — это отдельная запись.
            return None, None
        return by_ip, None

    def _merge_device(self, source: Device, target: Device, now: datetime) -> None:
        """Объединяет запись, найденную только по IP, с записью, найденной по MAC."""
        self.session.execute(
            update(DeviceEvent).where(DeviceEvent.device_id == source.id).values(device_id=target.id)
        )
        self.session.execute(
            update(DeviceCheck).where(DeviceCheck.device_id == source.id).values(device_id=target.id)
        )
        if not target.custom_name and source.custom_name:
            target.custom_name = source.custom_name
        if not target.notes and source.notes:
            target.notes = source.notes
        if source.type_source == "user" and target.type_source != "user":
            target.device_type = source.device_type
            target.type_source = "user"
        target.tags_json = json.dumps(normalize_tags([*target.tags, *source.tags]), ensure_ascii=False)
        target.is_favorite = target.is_favorite or source.is_favorite
        target.is_trusted = target.is_trusted or source.is_trusted
        target.first_seen = min(target.first_seen, source.first_seen)
        target.detections = target.detections + source.detections
        target.updated_at = now
        self.session.delete(source)
        self.session.flush()

    def record_discovery(
        self,
        observation: DiscoveryObservation,
        *,
        session_id: int | None = None,
        clear_new_existing: bool = True,
        increment_detections: bool = True,
    ) -> DiscoveryRecord:
        now = observation.now
        ip_address = validate_ipv4(observation.ip_address)
        raw_mac = observation.mac_address
        try:
            mac = normalize_mac(raw_mac) if raw_mac else None
        except ValueError:
            mac = None

        device, orphan = self._find_for_observation(ip_address, mac)
        created = device is None
        events: list[DeviceEvent] = []

        if device is None:
            identity_key = f"mac:{mac}" if mac else f"ip:{ip_address}"
            device = Device(
                identity_key=identity_key,
                ip_address=ip_address,
                mac_address=mac,
                hostname=None,
                vendor=None,
                device_type=DeviceType.UNKNOWN.value,
                type_source="inferred",
                custom_name=None,
                notes="",
                tags_json="[]",
                is_favorite=False,
                is_trusted=False,
                is_new=True,
                is_local=observation.is_local,
                is_gateway=observation.is_gateway,
                status=DeviceStatus.UNKNOWN.value,
                response_time_ms=None,
                first_seen=now,
                last_seen=now,
                detections=0,
                failed_checks=0,
                created_at=now,
                updated_at=now,
            )
            self.session.add(device)
            self.session.flush()
        else:
            if orphan is not None and orphan.id != device.id and orphan.mac_address in (None, mac):
                self._merge_device(orphan, device, now)

        old_status = device.status
        old_ip = device.ip_address

        if created:
            device.mac_address = mac
        elif mac and not device.mac_address:
            device.mac_address = mac
            device.identity_key = f"mac:{mac}"
            events.append(
                add_device_event(
                    self.session,
                    device_id=device.id,
                    event_type=EventType.DEVICE_MAC_CHANGED,
                    description=f"MAC-адрес определён: {mac}",
                    timestamp=now,
                    metadata={"old": None, "new": mac},
                    session_id=session_id,
                )
            )
        if not created and device.ip_address != ip_address:
            device.ip_address = ip_address
            events.append(
                add_device_event(
                    self.session,
                    device_id=device.id,
                    event_type=EventType.DEVICE_IP_CHANGED,
                    description=f"IP-адрес изменился: {old_ip} → {ip_address}",
                    timestamp=now,
                    metadata={"old": old_ip, "new": ip_address},
                    session_id=session_id,
                )
            )

        if observation.hostname:
            hostname = sanitize_single_line(observation.hostname, 255)
            if hostname:
                device.hostname = hostname
        if observation.vendor:
            vendor = sanitize_single_line(observation.vendor, 255)
            if vendor:
                device.vendor = vendor

        inferred = DeviceType(observation.device_type)
        if device.type_source != "user" and (
            inferred != DeviceType.UNKNOWN or device.device_type == DeviceType.UNKNOWN.value
        ):
            device.device_type = inferred.value

        device.response_time_ms = observation.response_time_ms
        device.last_check_at = now
        device.check_method = observation.check_method
        device.last_seen = now
        device.updated_at = now
        device.failed_checks = 0
        if observation.is_gateway:
            device.is_gateway = True
        if observation.is_local:
            device.is_local = True

        if created:
            device.detections = 1
            device.is_new = True
            device.status = DeviceStatus.ONLINE.value
            label = f"Обнаружено устройство {ip_address}"
            if observation.vendor:
                label += f" · {observation.vendor}"
            events.append(
                add_device_event(
                    self.session,
                    device_id=device.id,
                    event_type=EventType.DEVICE_DISCOVERED,
                    description=label,
                    timestamp=now,
                    metadata={"ip": ip_address, "mac": mac},
                    session_id=session_id,
                )
            )
        else:
            if increment_detections:
                device.detections += 1
            if clear_new_existing:
                device.is_new = False
            device.status = DeviceStatus.ONLINE.value
            if old_status in (DeviceStatus.OFFLINE.value, DeviceStatus.UNREACHABLE.value):
                events.append(
                    add_device_event(
                        self.session,
                        device_id=device.id,
                        event_type=EventType.DEVICE_ONLINE,
                        description="Устройство снова отвечает на запросы",
                        timestamp=now,
                        session_id=session_id,
                    )
                )

        self.session.flush()
        return DiscoveryRecord(device=device, created=created, events=tuple(events))

    def mark_unanswered(
        self,
        target_ips: Iterable[str],
        *,
        now: datetime,
        session_id: int | None = None,
        check_method: str = "scan",
    ) -> list[DeviceEvent]:
        targets = {validate_ipv4(ip) for ip in target_ips}
        if not targets:
            return []
        events: list[DeviceEvent] = []
        for device in self.list_all():
            if device.is_local or device.ip_address not in targets:
                continue
            if device.status != DeviceStatus.ONLINE.value:
                continue
            device.status = DeviceStatus.UNREACHABLE.value
            device.failed_checks += 1
            device.response_time_ms = None
            device.last_check_at = now
            device.check_method = check_method
            device.updated_at = now
            self.session.add(
                DeviceCheck(
                    device_id=device.id,
                    checked_at=now,
                    status=DeviceStatus.UNREACHABLE.value,
                    response_time_ms=None,
                    check_method=check_method,
                )
            )
            events.append(
                add_device_event(
                    self.session,
                    device_id=device.id,
                    event_type=EventType.DEVICE_UNREACHABLE,
                    description="Устройство не ответило при сканировании диапазона",
                    timestamp=now,
                    session_id=session_id,
                )
            )
        self.session.flush()
        return events

    def apply_check_result(
        self,
        device_id: int,
        *,
        reachable: bool,
        response_time_ms: float | None,
        check_method: str,
        now: datetime,
        failure_threshold: int,
    ) -> CheckApplyResult | None:
        device = self.session.get(Device, device_id)
        if device is None:
            return None
        old_status = device.status
        events: list[DeviceEvent] = []
        self.session.add(
            DeviceCheck(
                device_id=device.id,
                checked_at=now,
                status=DeviceStatus.ONLINE.value if reachable else DeviceStatus.UNREACHABLE.value,
                response_time_ms=response_time_ms if reachable else None,
                check_method=check_method,
            )
        )
        device.last_check_at = now
        device.check_method = check_method
        device.updated_at = now
        if reachable:
            device.status = DeviceStatus.ONLINE.value
            device.failed_checks = 0
            device.response_time_ms = response_time_ms
            device.last_seen = now
            if old_status in (DeviceStatus.UNREACHABLE.value, DeviceStatus.OFFLINE.value):
                events.append(
                    add_device_event(
                        self.session,
                        device_id=device.id,
                        event_type=EventType.DEVICE_ONLINE,
                        description="Доступность восстановлена: устройство отвечает на проверки",
                        timestamp=now,
                    )
                )
        else:
            device.failed_checks += 1
            device.response_time_ms = None
            threshold = max(1, failure_threshold)
            new_status = (
                DeviceStatus.OFFLINE.value
                if device.failed_checks >= threshold
                else DeviceStatus.UNREACHABLE.value
            )
            if new_status != old_status:
                device.status = new_status
                if new_status == DeviceStatus.UNREACHABLE.value:
                    description = "Устройство не отвечает на проверку доступности"
                    event_type = EventType.DEVICE_UNREACHABLE
                else:
                    description = (
                        f"Устройство недоступно: нет ответа в {device.failed_checks} проверках подряд"
                    )
                    event_type = EventType.DEVICE_OFFLINE
                events.append(
                    add_device_event(
                        self.session,
                        device_id=device.id,
                        event_type=event_type,
                        description=description,
                        timestamp=now,
                    )
                )
        self.session.flush()
        return CheckApplyResult(device=device, events=tuple(events))

    def update_user_fields(
        self,
        device_id: int,
        *,
        custom_name: str,
        device_type: DeviceType | str,
        notes: str,
        tags: str | Iterable[str],
        is_favorite: bool,
        is_trusted: bool,
        now: datetime | None = None,
    ) -> tuple[Device, DeviceEvent]:
        device = self.session.get(Device, device_id)
        if device is None:
            raise LookupError("Устройство не найдено")
        timestamp = now or utcnow()
        name = sanitize_single_line(custom_name, 100)
        clean_notes = sanitize_notes(notes)
        clean_tags = normalize_tags(tags)
        try:
            target_type = DeviceType(device_type)
        except ValueError as exc:
            raise ValueError("Недопустимая категория устройства") from exc

        changed: list[str] = []
        if (device.custom_name or "") != (name or None):
            changed.append("custom_name")
        device.custom_name = name or None
        type_changed = device.device_type != target_type.value
        if type_changed:
            changed.append("device_type")
        if type_changed or device.type_source == "user":
            device.device_type = target_type.value
            device.type_source = "user"
        if (device.notes or "") != clean_notes:
            changed.append("notes")
        device.notes = clean_notes
        new_tags_json = json.dumps(clean_tags, ensure_ascii=False)
        if device.tags_json != new_tags_json:
            changed.append("tags")
        device.tags_json = new_tags_json
        if bool(device.is_favorite) != bool(is_favorite):
            changed.append("is_favorite")
        device.is_favorite = bool(is_favorite)
        if bool(device.is_trusted) != bool(is_trusted):
            changed.append("is_trusted")
        device.is_trusted = bool(is_trusted)
        device.updated_at = timestamp
        event = add_device_event(
            self.session,
            device_id=device.id,
            event_type=EventType.DEVICE_USER_UPDATED,
            description="Изменены пользовательские данные устройства",
            timestamp=timestamp,
            metadata={"changed": changed},
        )
        self.session.flush()
        return device, event

    def set_hostname_if_missing(self, device_id: int, hostname: str, now: datetime | None = None) -> bool:
        device = self.session.get(Device, device_id)
        if device is None or device.hostname:
            return False
        cleaned = sanitize_single_line(hostname, 255).rstrip(".")
        if not cleaned:
            return False
        device.hostname = cleaned
        device.updated_at = now or utcnow()
        self.session.flush()
        return True

    def history_entries(self, device_id: int, limit: int = 20) -> list[DeviceHistoryEntry]:
        entries: list[DeviceHistoryEntry] = []
        events = self.session.scalars(
            select(DeviceEvent)
            .where(DeviceEvent.device_id == device_id)
            .order_by(DeviceEvent.timestamp.desc(), DeviceEvent.id.desc())
            .limit(limit)
        )
        for event in events:
            entries.append(
                DeviceHistoryEntry(
                    timestamp=event.timestamp,
                    kind="event",
                    title=EVENT_TYPE_LABELS.get(event.event_type, event.event_type),
                    description=event.description,
                )
            )
        checks = self.session.scalars(
            select(DeviceCheck)
            .where(DeviceCheck.device_id == device_id)
            .order_by(DeviceCheck.checked_at.desc(), DeviceCheck.id.desc())
            .limit(limit)
        )
        for check in checks:
            label = STATUS_LABELS.get(check.status, check.status)
            latency = f" · {check.response_time_ms:.0f} мс" if check.response_time_ms is not None else ""
            entries.append(
                DeviceHistoryEntry(
                    timestamp=check.checked_at,
                    kind="check",
                    title=f"Проверка: {label}{latency}",
                    description=f"Метод: {check.check_method.upper()}",
                    status=check.status,
                )
            )
        entries.sort(key=lambda item: item.timestamp, reverse=True)
        return entries[:limit]


class EventRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list_events(
        self,
        *,
        limit: int = 200,
        device_id: int | None = None,
        event_types: Sequence[str] | None = None,
        since: datetime | None = None,
    ) -> list[DeviceEvent]:
        query = select(DeviceEvent)
        if device_id is not None:
            query = query.where(DeviceEvent.device_id == device_id)
        if event_types:
            query = query.where(DeviceEvent.event_type.in_(list(event_types)))
        if since is not None:
            query = query.where(DeviceEvent.timestamp >= since)
        query = query.order_by(DeviceEvent.timestamp.desc(), DeviceEvent.id.desc()).limit(limit)
        return list(self.session.scalars(query))

    def recent(self, limit: int = 6) -> list[DeviceEvent]:
        return self.list_events(limit=limit)

    def count(self) -> int:
        return int(self.session.scalar(select(func.count(DeviceEvent.id))) or 0)

    def clear(self) -> int:
        result = self.session.execute(delete(DeviceEvent))
        return _deleted_rows(result)

    def delete_before(self, cutoff: datetime) -> int:
        result = self.session.execute(delete(DeviceEvent).where(DeviceEvent.timestamp < cutoff))
        return _deleted_rows(result)


class ScanSessionRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(
        self,
        *,
        network_range: str,
        interface_name: str,
        scan_mode: str,
        total_count: int,
        started_at: datetime,
    ) -> ScanSession:
        scan_session = ScanSession(
            network_range=network_range,
            interface_name=interface_name,
            scan_mode=scan_mode,
            status=ScanStatus.RUNNING.value,
            started_at=started_at,
            total_count=total_count,
        )
        self.session.add(scan_session)
        self.session.flush()
        return scan_session

    def get(self, session_id: int) -> ScanSession | None:
        return self.session.get(ScanSession, session_id)

    def mark_interrupted(self, now: datetime | None = None) -> int:
        timestamp = now or utcnow()
        running = list(
            self.session.scalars(select(ScanSession).where(ScanSession.status == ScanStatus.RUNNING.value))
        )
        for scan_session in running:
            scan_session.status = ScanStatus.INTERRUPTED.value
            scan_session.finished_at = timestamp
            scan_session.error_message = "Сканирование было прервано при завершении работы приложения"
        self.session.flush()
        return len(running)

    def list_sessions(
        self,
        *,
        limit: int = 200,
        status: str | None = None,
        since: datetime | None = None,
    ) -> list[ScanSession]:
        query = select(ScanSession)
        if status:
            query = query.where(ScanSession.status == status)
        if since is not None:
            query = query.where(ScanSession.started_at >= since)
        query = query.order_by(ScanSession.started_at.desc(), ScanSession.id.desc()).limit(limit)
        return list(self.session.scalars(query))

    def latest_completed(self) -> ScanSession | None:
        return self.session.scalar(
            select(ScanSession)
            .where(ScanSession.status == ScanStatus.COMPLETED.value)
            .order_by(ScanSession.finished_at.desc(), ScanSession.id.desc())
            .limit(1)
        )

    def chart_points(self, limit: int = 20) -> list[ScanSession]:
        sessions = list(
            self.session.scalars(
                select(ScanSession)
                .where(
                    ScanSession.status == ScanStatus.COMPLETED.value,
                    ScanSession.finished_at.is_not(None),
                )
                .order_by(ScanSession.finished_at.desc(), ScanSession.id.desc())
                .limit(limit)
            )
        )
        sessions.reverse()
        return sessions

    def count(self) -> int:
        return int(self.session.scalar(select(func.count(ScanSession.id))) or 0)

    def clear(self) -> int:
        result = self.session.execute(delete(ScanSession))
        return _deleted_rows(result)

    def delete_before(self, cutoff: datetime) -> int:
        result = self.session.execute(delete(ScanSession).where(ScanSession.started_at < cutoff))
        return _deleted_rows(result)


class DiagnosticRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add_many(
        self, group_id: str, results: Sequence[Any], created_at: datetime | None = None
    ) -> list[DiagnosticRun]:
        timestamp = created_at or utcnow()
        runs: list[DiagnosticRun] = []
        for result in results:
            run = DiagnosticRun(
                group_id=group_id,
                check_type=result.check_type,
                target=result.target,
                status=result.status,
                duration_ms=int(result.duration_ms),
                summary=result.summary,
                explanation=result.explanation,
                possible_cause=result.possible_cause,
                created_at=timestamp,
            )
            self.session.add(run)
            runs.append(run)
        self.session.flush()
        return runs

    def list_runs(
        self,
        *,
        limit: int = 200,
        status: str | None = None,
        since: datetime | None = None,
        check_type: str | None = None,
    ) -> list[DiagnosticRun]:
        query = select(DiagnosticRun)
        if status:
            query = query.where(DiagnosticRun.status == status)
        if since is not None:
            query = query.where(DiagnosticRun.created_at >= since)
        if check_type:
            query = query.where(DiagnosticRun.check_type == check_type)
        query = query.order_by(DiagnosticRun.created_at.desc(), DiagnosticRun.id.desc()).limit(limit)
        return list(self.session.scalars(query))

    def list_by_group(self, group_id: str) -> list[DiagnosticRun]:
        return list(
            self.session.scalars(
                select(DiagnosticRun)
                .where(DiagnosticRun.group_id == group_id)
                .order_by(DiagnosticRun.id.asc())
            )
        )

    def count(self) -> int:
        return int(self.session.scalar(select(func.count(DiagnosticRun.id))) or 0)

    def clear(self) -> int:
        result = self.session.execute(delete(DiagnosticRun))
        return _deleted_rows(result)

    def delete_before(self, cutoff: datetime) -> int:
        result = self.session.execute(delete(DiagnosticRun).where(DiagnosticRun.created_at < cutoff))
        return _deleted_rows(result)


class HistoryMaintenanceRepository:
    """Очистка истории без удаления каталога устройств."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def _delete_all_checks(self) -> int:
        result = self.session.execute(delete(DeviceCheck))
        return _deleted_rows(result)

    def clear_all(self) -> dict[str, int]:
        counts = {
            "checks": self._delete_all_checks(),
            "events": EventRepository(self.session).clear(),
            "diagnostics": DiagnosticRepository(self.session).clear(),
            "scans": ScanSessionRepository(self.session).clear(),
        }
        self.session.flush()
        return counts

    def prune_before(self, cutoff: datetime) -> dict[str, int]:
        check_result = self.session.execute(delete(DeviceCheck).where(DeviceCheck.checked_at < cutoff))
        counts = {
            "checks": _deleted_rows(check_result),
            "events": EventRepository(self.session).delete_before(cutoff),
            "diagnostics": DiagnosticRepository(self.session).delete_before(cutoff),
            "scans": ScanSessionRepository(self.session).delete_before(cutoff),
        }
        self.session.flush()
        return counts


class SettingsRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, key: str) -> str | None:
        setting = self.session.get(Setting, key)
        return setting.value if setting is not None else None

    def set(self, key: str, value: str) -> None:
        setting = self.session.get(Setting, key)
        if setting is None:
            self.session.add(Setting(key=key, value=value))
        else:
            setting.value = value
        self.session.flush()

    def get_all(self) -> dict[str, str]:
        return {item.key: item.value for item in self.session.scalars(select(Setting))}


__all__ = [
    "CheckApplyResult",
    "DeviceHistoryEntry",
    "DeviceRepository",
    "DeviceStats",
    "DiagnosticRepository",
    "DiscoveryObservation",
    "DiscoveryRecord",
    "EventRepository",
    "HistoryMaintenanceRepository",
    "ScanSessionRepository",
    "SettingsRepository",
    "add_device_event",
]
