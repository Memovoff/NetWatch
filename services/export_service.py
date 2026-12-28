"""Экспорт каталога устройств в CSV и JSON с валидацией и атомарной записью."""

from __future__ import annotations

import csv
import json
import logging
import os
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Signal, Slot

from app.constants import STATUS_LABELS, TYPE_LABELS
from core.validators import normalize_mac, sanitize_notes, sanitize_single_line, validate_ipv4
from database.models import Device
from models.device import DeviceStatus, DeviceType

logger = logging.getLogger(__name__)

EXPORT_FORMATS = ("csv", "json")
CSV_HEADERS = (
    "ip_address",
    "mac_address",
    "vendor",
    "hostname",
    "name",
    "category",
    "category_label",
    "status",
    "status_label",
    "first_seen",
    "last_seen",
    "response_time_ms",
    "is_favorite",
    "is_trusted",
    "tags",
    "notes",
)


class ExportError(Exception):
    """Базовая ошибка экспорта с сообщением для пользователя."""


class ExportValidationError(ExportError):
    """Данные или параметры экспорта некорректны."""


@dataclass(frozen=True, slots=True)
class ExportSummary:
    path: str
    count: int
    format: str


def _iso(value: datetime | None) -> str:
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _csv_safe(value: Any) -> Any:
    """Защита от формул Excel/Calc в текстовых ячейках CSV."""
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def validate_export_devices(devices: Sequence[Device]) -> list[dict[str, Any]]:
    if not devices:
        raise ExportValidationError("Нет устройств для экспорта")
    rows: list[dict[str, Any]] = []
    for index, device in enumerate(devices, start=1):
        try:
            ip_address = validate_ipv4(device.ip_address or "")
        except ValueError as exc:
            raise ExportValidationError(f"Строка {index}: некорректный IP-адрес устройства") from exc
        mac_address: str | None = None
        if device.mac_address:
            try:
                mac_address = normalize_mac(device.mac_address)
            except ValueError as exc:
                raise ExportValidationError(f"Строка {index}: некорректный MAC-адрес устройства") from exc
        category = device.device_type if device.device_type in TYPE_LABELS else DeviceType.UNKNOWN.value
        status = device.status if device.status in STATUS_LABELS else DeviceStatus.UNKNOWN.value
        tags = device.tags if device.tags else []
        rows.append(
            {
                "ip_address": ip_address,
                "mac_address": mac_address or "",
                "vendor": sanitize_single_line(device.vendor or "", 255),
                "hostname": sanitize_single_line(device.hostname or "", 255),
                "name": sanitize_single_line(device.custom_name or "", 100),
                "category": category,
                "category_label": TYPE_LABELS.get(category, category),
                "status": status,
                "status_label": STATUS_LABELS.get(status, status),
                "first_seen": _iso(device.first_seen),
                "last_seen": _iso(device.last_seen),
                "response_time_ms": device.response_time_ms,
                "is_favorite": bool(device.is_favorite),
                "is_trusted": bool(device.is_trusted),
                "tags": [sanitize_single_line(tag, 24) for tag in tags],
                "notes": sanitize_notes(device.notes or ""),
            }
        )
    return rows


class ExportService:
    def export(self, devices: Sequence[Device], path: str | Path, fmt: str | None = None) -> ExportSummary:
        target = Path(path).expanduser()
        file_format = (fmt or target.suffix.lstrip(".")).lower()
        if file_format not in EXPORT_FORMATS:
            raise ExportValidationError("Поддерживаются только форматы CSV и JSON")
        if target.exists() and target.is_dir():
            raise ExportValidationError("Указан каталог вместо имени файла")
        if not target.name or target.name in {".", ".."}:
            raise ExportValidationError("Некорректное имя файла экспорта")
        if target.suffix.lower() != f".{file_format}":
            raise ExportValidationError(f"Расширение файла должно быть .{file_format}")
        parent = target.parent
        if not parent.exists() or not parent.is_dir():
            raise ExportValidationError("Каталог для сохранения не существует")
        rows = validate_export_devices(devices)
        fd, temp_name = tempfile.mkstemp(prefix=".netwatch-export-", suffix=".tmp", dir=parent)
        temp_path = Path(temp_name)
        try:
            if file_format == "csv":
                with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as handle:
                    writer = csv.writer(handle)
                    writer.writerow(CSV_HEADERS)
                    for row in rows:
                        writer.writerow(
                            [
                                _csv_safe("; ".join(row[header]) if header == "tags" else row[header])
                                for header in CSV_HEADERS
                            ]
                        )
                    handle.flush()
                    os.fsync(handle.fileno())
            else:
                payload = []
                for row in rows:
                    item = dict(row)
                    item["tags"] = list(row["tags"])
                    payload.append(item)
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    json.dump(payload, handle, ensure_ascii=False, indent=2)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
            os.replace(temp_path, target)
        except OSError as exc:
            logger.exception("Export write failed")
            raise ExportError(
                f"Не удалось записать файл: {exc.strerror or 'ошибка доступа к файлу'}"
            ) from exc
        except Exception:
            logger.exception("Export failed")
            raise
        finally:
            temp_path.unlink(missing_ok=True)
        return ExportSummary(path=str(target), count=len(rows), format=file_format)


class _ExportWorkerSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)


class ExportWorker(QRunnable):
    def __init__(
        self,
        service: ExportService,
        devices: Sequence[Device],
        path: str,
        fmt: str,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.signals = _ExportWorkerSignals()
        self._service = service
        self._devices = list(devices)
        self._path = path
        self._format = fmt

    @Slot()
    def run(self) -> None:
        try:
            summary = self._service.export(self._devices, self._path, self._format)
        except ExportError as exc:
            self.signals.failed.emit(str(exc))
            return
        except Exception:
            logger.exception("Unexpected export error")
            self.signals.failed.emit("Не удалось выполнить экспорт. Подробности сохранены в журнале.")
            return
        self.signals.finished.emit(summary)
