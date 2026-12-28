"""ORM-модели SQLAlchemy 2.x."""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.timeutil import utcnow
from models.device import DeviceStatus, DeviceType


class Base(DeclarativeBase):
    pass


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (
        Index("ix_devices_status_type", "status", "device_type"),
        Index("ix_devices_favorite_new", "is_favorite", "is_new"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    identity_key: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    ip_address: Mapped[str] = mapped_column(String(45), nullable=False, index=True)
    mac_address: Mapped[str | None] = mapped_column(String(17), index=True)
    hostname: Mapped[str | None] = mapped_column(String(255))
    vendor: Mapped[str | None] = mapped_column(String(255))
    device_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default=DeviceType.UNKNOWN.value, index=True
    )
    type_source: Mapped[str] = mapped_column(String(16), nullable=False, default="inferred")
    custom_name: Mapped[str | None] = mapped_column(String(100))
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    is_favorite: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    is_trusted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_new: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    is_local: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_gateway: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=DeviceStatus.UNKNOWN.value, index=True
    )
    response_time_ms: Mapped[float | None] = mapped_column(Float)
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime)
    check_method: Mapped[str | None] = mapped_column(String(16))
    first_seen: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    detections: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    failed_checks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    @property
    def tags(self) -> list[str]:
        try:
            raw = json.loads(self.tags_json or "[]")
        except (ValueError, TypeError):
            return []
        if not isinstance(raw, list):
            return []
        return [str(item) for item in raw]

    @property
    def display_name(self) -> str:
        return self.custom_name or self.hostname or self.vendor or self.ip_address


class ScanSession(Base):
    __tablename__ = "scan_sessions"
    __table_args__ = (Index("ix_scan_sessions_status_started", "status", "started_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    network_range: Mapped[str] = mapped_column(String(64), nullable=False)
    interface_name: Mapped[str] = mapped_column(String(255), nullable=False)
    scan_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    total_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    checked_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    discovered_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    online_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    new_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    error_message: Mapped[str | None] = mapped_column(Text)


class DeviceEvent(Base):
    __tablename__ = "device_events"
    __table_args__ = (Index("ix_device_events_device_time", "device_id", "timestamp"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_id: Mapped[int | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL"), nullable=True, index=True
    )
    session_id: Mapped[int | None] = mapped_column(
        ForeignKey("scan_sessions.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class DeviceCheck(Base):
    __tablename__ = "device_checks"
    __table_args__ = (Index("ix_device_checks_device_time", "device_id", "checked_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, index=True
    )
    checked_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    response_time_ms: Mapped[float | None] = mapped_column(Float)
    check_method: Mapped[str] = mapped_column(String(16), nullable=False, default="icmp")


class DiagnosticRun(Base):
    __tablename__ = "diagnostic_runs"
    __table_args__ = (Index("ix_diagnostic_runs_group", "group_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[str] = mapped_column(String(36), nullable=False)
    check_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    explanation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    possible_cause: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, index=True)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False, default="")
