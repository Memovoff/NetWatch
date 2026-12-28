"""Тесты экспорта каталога устройств в CSV и JSON."""

from __future__ import annotations

import csv
import json
from datetime import timedelta
from pathlib import Path

import pytest

from app.timeutil import utcnow
from database.models import Device
from services.export_service import (
    CSV_HEADERS,
    ExportError,
    ExportService,
    ExportValidationError,
    validate_export_devices,
)


def _detached_device(**overrides: object) -> Device:
    now = utcnow()
    values: dict[str, object] = {
        "id": 1,
        "identity_key": "mac:AA:BB:CC:DD:EE:01",
        "ip_address": "192.168.1.10",
        "mac_address": "AA:BB:CC:DD:EE:01",
        "hostname": "host-1",
        "vendor": "Test Vendor",
        "device_type": "computer",
        "type_source": "inferred",
        "custom_name": "Мой компьютер",
        "notes": "Заметка",
        "tags_json": '["работа", "дом"]',
        "is_favorite": True,
        "is_trusted": False,
        "is_new": False,
        "is_local": False,
        "is_gateway": False,
        "status": "online",
        "response_time_ms": 2.5,
        "first_seen": now - timedelta(days=1),
        "last_seen": now,
        "detections": 2,
        "failed_checks": 0,
    }
    values.update(overrides)
    device = Device(**values)
    return device


def test_csv_export_contains_bom_headers_and_roundtrips_unicode(tmp_path: Path) -> None:
    devices = [
        _detached_device(
            custom_name="Принтер «Офис», 2-й этаж",
            notes='Первая строка\nВторая, с "кавычками"',
            tags_json='["офис", "печать"]',
            vendor="Brother Industries",
        ),
        _detached_device(
            id=2,
            identity_key="mac:AA:BB:CC:DD:EE:02",
            ip_address="192.168.1.11",
            mac_address="AA:BB:CC:DD:EE:02",
            hostname=None,
            vendor=None,
            device_type="unknown",
            custom_name=None,
            notes="",
            tags_json="[]",
            is_favorite=False,
            status="unknown",
            response_time_ms=None,
        ),
    ]
    output = tmp_path / "devices.csv"
    summary = ExportService().export(devices, output)
    assert summary == type(summary)(path=str(output), count=2, format="csv")
    raw = output.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    rows = list(csv.reader(text.splitlines(keepends=True)))
    # Многострочная заметка не должна ломать структуру CSV.
    parsed = list(csv.DictReader(text.splitlines(keepends=True)))
    assert rows[0] == list(CSV_HEADERS)
    assert len(parsed) == 2
    first = parsed[0]
    assert first["ip_address"] == "192.168.1.10"
    assert first["mac_address"] == "AA:BB:CC:DD:EE:01"
    assert first["name"] == "Принтер «Офис», 2-й этаж"
    assert first["category"] == "computer" and first["category_label"] == "Компьютер"
    assert first["status"] == "online" and first["status_label"] == "Доступно"
    assert first["vendor"] == "Brother Industries"
    assert first["tags"] == "офис; печать"
    assert first["is_favorite"] == "True"
    assert '"кавычками"' in first["notes"]
    assert first["first_seen"].endswith("Z") and first["last_seen"].endswith("Z")
    assert first["response_time_ms"] == "2.5"
    second = parsed[1]
    assert second["hostname"] == "" and second["mac_address"] == "AA:BB:CC:DD:EE:02"
    assert second["category"] == "unknown" and second["status"] == "unknown"
    assert second["tags"] == "" and second["response_time_ms"] == ""
    assert not list(tmp_path.glob(".netwatch-export-*"))


def test_json_export_is_utf8_structured_and_overwrites_existing_file(tmp_path: Path) -> None:
    device = _detached_device(
        custom_name="Кириллица и эмодзи-без-эмодзи",
        notes="Строка 1\nСтрока 2",
        tags_json='["тег"]',
    )
    output = tmp_path / "devices.json"
    output.write_text("old content", encoding="utf-8")
    summary = ExportService().export([device], output, "json")
    assert summary.count == 1 and summary.format == "json"
    data = json.loads(output.read_text(encoding="utf-8"))
    assert isinstance(data, list) and len(data) == 1
    row = data[0]
    assert row["name"] == "Кириллица и эмодзи-без-эмодзи"
    assert row["tags"] == ["тег"]
    assert row["is_favorite"] is True and row["is_trusted"] is False
    assert row["category_label"] == "Компьютер" and row["status_label"] == "Доступно"
    assert row["first_seen"].endswith("Z")
    raw = output.read_text(encoding="utf-8")
    assert "\\u" not in raw  # ensure_ascii=False сохраняет кириллицу читаемой
    assert not list(tmp_path.glob(".netwatch-export-*"))


def test_csv_formula_injection_is_neutralized_only_in_csv(tmp_path: Path) -> None:
    device = _detached_device(
        custom_name="=1+1",
        hostname="+cmd|' /C calc'!A0",
        vendor="@SUM(A1)",
        notes="-2+3",
        tags_json='["=опасно", "норма"]',
    )
    csv_path = tmp_path / "formulas.csv"
    json_path = tmp_path / "formulas.json"
    service = ExportService()
    service.export([device], csv_path, "csv")
    service.export([device], json_path, "json")
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["name"] == "'=1+1"
    assert row["hostname"].startswith("'+cmd")
    assert row["vendor"] == "'@SUM(A1)"
    assert row["notes"] == "'-2+3"
    assert row["tags"].startswith("'=опасно")
    json_row = json.loads(json_path.read_text(encoding="utf-8"))[0]
    assert json_row["name"] == "=1+1"
    assert json_row["tags"][0] == "=опасно"


def test_export_validation_errors(tmp_path: Path) -> None:
    service = ExportService()
    with pytest.raises(ExportValidationError, match="Нет устройств"):
        service.export([], tmp_path / "empty.csv")
    with pytest.raises(ExportValidationError, match="CSV и JSON"):
        service.export([_detached_device()], tmp_path / "file.txt")
    with pytest.raises(ExportValidationError, match="Расширение"):
        service.export([_detached_device()], tmp_path / "file.json", "csv")
    with pytest.raises(ExportValidationError, match="каталог"):
        (tmp_path / "dir.csv").mkdir()
        service.export([_detached_device()], tmp_path / "dir.csv", "csv")
    with pytest.raises(ExportValidationError, match="не существует"):
        service.export([_detached_device()], tmp_path / "missing" / "file.csv", "csv")
    with pytest.raises(ExportValidationError, match="Строка 1"):
        service.export([_detached_device(ip_address="999.1.1.1")], tmp_path / "bad-ip.csv")
    with pytest.raises(ExportValidationError, match="MAC"):
        service.export([_detached_device(mac_address="ZZ:ZZ:ZZ:ZZ:ZZ:ZZ")], tmp_path / "bad-mac.csv")
    with pytest.raises(ExportValidationError):
        validate_export_devices([])
    assert not (tmp_path / "bad-ip.csv").exists()
    assert not (tmp_path / "bad-mac.csv").exists()


def test_export_write_error_is_reported_as_export_error(tmp_path: Path, monkeypatch) -> None:
    service = ExportService()
    target = tmp_path / "file.csv"
    target.mkdir()
    with pytest.raises(ExportValidationError):
        service.export([_detached_device()], target, "csv")

    target2 = tmp_path / "fail.csv"

    def failing_replace(src: object, dst: object) -> None:
        raise OSError(13, "Permission denied")

    monkeypatch.setattr("services.export_service.os.replace", failing_replace)
    with pytest.raises(ExportError, match="Не удалось записать файл"):
        service.export([_detached_device()], target2, "csv")
    assert not target2.exists()
    assert not list(tmp_path.glob(".netwatch-export-*"))
