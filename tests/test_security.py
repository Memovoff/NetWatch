"""Проверки безопасности: границы ввода, SQLite, рендеринг данных из сети, системные вызовы."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from pydantic import ValidationError
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from app.config import AppConfig, AppPreferences
from core.network_manager import NetworkManager
from core.oui_database import OuiDatabase
from core.validators import normalize_domain, normalize_tags, validate_ipv4, validate_port
from database.models import Device
from database.repositories import DeviceRepository, SettingsRepository
from models.device import DeviceType
from models.network import RangeTooLargeError, RangeValidationError
from tests.helpers import StaticProvider, make_interface, make_observation

ROOT = Path(__file__).resolve().parent.parent
RUNTIME_DIRS = ("app", "core", "database", "models", "services", "ui")


def test_sql_injection_payloads_are_stored_safely_and_do_not_drop_tables(db) -> None:
    payload = "'; DROP TABLE devices; --"
    with db.session() as session:
        repo = DeviceRepository(session)
        first = repo.record_discovery(make_observation("192.168.10.1", "AA:BB:CC:DD:EE:01")).device
        second = repo.record_discovery(make_observation("192.168.10.2", "AA:BB:CC:DD:EE:02")).device
        repo.update_user_fields(
            first.id,
            custom_name=payload,
            device_type=DeviceType.UNKNOWN,
            notes="1'; DELETE FROM devices; --\n<script>alert(1)</script>",
            tags="'; DROP TABLE x;--, <b>tag</b>",
            is_favorite=False,
            is_trusted=False,
        )
        settings = SettingsRepository(session)
        settings.set("preferences", payload)
        assert settings.get("preferences") == payload
        assert DeviceRepository(session).get(first.id).custom_name == payload
        # Метки разделяются в том числе по «;», поэтому опасные фрагменты остаются обычными метками.
        assert DeviceRepository(session).get(first.id).tags == ["'", "DROP TABLE x", "<b>tag</b>"]
        # Таблица не удалена, вторая запись цела, параметризованные выборки работают.
        assert len(repo.list_all()) == 2
        assert repo.get(second.id).mac_address == "AA:BB:CC:DD:EE:02"
        assert repo.get_by_mac("AA:BB:CC:DD:EE:02").id == second.id
        assert repo.stats().total == 2


def test_settings_and_preferences_validate_untrusted_values() -> None:
    with pytest.raises(ValidationError):
        AppPreferences(monitor_interval=1)
    with pytest.raises(ValidationError):
        AppPreferences(history_retention_days=100000)
    with pytest.raises(ValidationError):
        AppPreferences(theme="neon")
    with pytest.raises(ValidationError):
        AppConfig(scan_max_hosts=100000)
    with pytest.raises(ValidationError):
        AppConfig(scan_workers=500)
    with pytest.raises(ValidationError):
        AppConfig(scan_chunk_size=100000)
    with pytest.raises(ValidationError):
        AppConfig(log_level="VERBOSE")
    prefs = AppPreferences(network_name="  <b>Сеть</b>\x00  ")
    assert "\x00" not in prefs.network_name and "<b>" in prefs.network_name  # хранится как текст
    assert AppPreferences(network_name="   ").network_name == "Локальная сеть"


@pytest.mark.parametrize(
    "payload",
    [
        "192.168.1.1; calc.exe",
        "192.168.1.1 && whoami",
        "192.168.1.1|net user",
        "192.168.1.1`id`",
        "$(cat /etc/passwd)",
        "192.168.1.1\n192.168.1.2",
        "192.168.1.0/24 --help",
        "0.0.0.0/0",
        "10.0.0.0/8",
        "172.16.0.0/12",
    ],
)
def test_dangerous_or_excessive_ranges_are_rejected(payload: str) -> None:
    manager = NetworkManager(StaticProvider([]), max_hosts=1024)
    with pytest.raises(RangeValidationError):
        manager.parse_range(payload)


def test_range_limits_and_fast_mode_boundaries_enforced() -> None:
    manager = NetworkManager(StaticProvider([]), max_hosts=1024)
    with pytest.raises(RangeTooLargeError) as exc_info:
        manager.parse_range("192.168.0.0/21")
    assert exc_info.value.limit == 1024 and exc_info.value.requested == 2046
    interface = make_interface()
    with pytest.raises(RangeValidationError):
        manager.parse_range(
            "10.0.0.0/24",
            interface=interface,
            mode=__import__("models.device", fromlist=["ScanMode"]).ScanMode.FAST,
        )
    # Запрос с подменённым интерфейсом (неактивным) не проходит валидацию.
    down = make_interface(is_up=False)
    from models.device import ScanMode
    from models.scan_result import ScanRequest

    request = ScanRequest(
        interface=down,
        range_text="192.168.10.0/30",
        targets=("192.168.10.1", "192.168.10.2"),
        mode=ScanMode.FAST,
        local_ip=down.ipv4,
        gateway=down.gateway,
    )
    with pytest.raises(RangeValidationError):
        manager.validate_scan_request(request)


def test_validation_rejects_command_and_markup_payloads_in_fields() -> None:
    for bad in ("example.com; rm -rf /", "`id`.example.com", "example.com\n$(whoami)", "<script>.com"):
        with pytest.raises(ValueError):
            normalize_domain(bad)
    for bad in ("192.168.1.1; whoami", "$(id)", "`hostname`", "192.168.1.1/24"):
        with pytest.raises(ValueError):
            validate_ipv4(bad)
    for bad in ("80; calc", "$(id)", "0", "65536"):
        with pytest.raises(ValueError):
            validate_port(bad)
    tags = normalize_tags("<b>tag</b>, <script>alert(1)</script>")
    # Хранятся как обычный текст (с ограничением длины 24 символа) и нигде не исполняются.
    assert tags == ["<b>tag</b>", "<script>alert(1)</script"]


def test_network_and_user_data_are_rendered_as_plain_text(qapp) -> None:
    from ui.components.common import make_label
    from ui.formatting import escape_tooltip
    from ui.pages.devices import COL_NAME, DEVICE_ROLE, DeviceTableModel

    label = make_label("<b>Имя</b> <img src='http://example.invalid/x.png'>")
    assert label.textFormat() == Qt.TextFormat.PlainText
    raw_label = QLabel("text")
    raw_label.setTextFormat(Qt.TextFormat.PlainText)
    assert raw_label.textFormat() == Qt.TextFormat.PlainText
    assert escape_tooltip("<b>x</b> & y") == "&lt;b&gt;x&lt;/b&gt; &amp; y"

    device = Device(
        id=99,
        identity_key="ip:192.168.1.99",
        ip_address="192.168.1.99",
        mac_address=None,
        hostname="<b>evil</b>",
        vendor="<img src=http://example.invalid/a.png>",
        device_type="unknown",
        type_source="inferred",
        custom_name="<script>alert(1)</script>",
        notes="",
        tags_json="[]",
        is_favorite=False,
        is_trusted=False,
        is_new=False,
        is_local=False,
        is_gateway=False,
        status="online",
        response_time_ms=None,
        first_seen=__import__("app.timeutil", fromlist=["utcnow"]).utcnow(),
        last_seen=__import__("app.timeutil", fromlist=["utcnow"]).utcnow(),
        detections=1,
        failed_checks=0,
    )
    model = DeviceTableModel()
    model.set_devices([device])
    index = model.index(0, COL_NAME)
    assert model.data(index, DEVICE_ROLE) is device
    assert model.data(index, Qt.ItemDataRole.DisplayRole) == "<script>alert(1)</script>"
    tooltip = model.data(index, Qt.ItemDataRole.ToolTipRole)
    assert "<script>" not in tooltip and "&lt;script&gt;" in tooltip


def test_runtime_code_has_no_shell_execution_or_external_network_clients() -> None:
    runtime_files: list[Path] = []
    for directory in RUNTIME_DIRS:
        runtime_files.extend((ROOT / directory).rglob("*.py"))
    assert runtime_files
    forbidden_patterns = {
        r"\bshell\s*=\s*True\b": "использование shell=True",
        r"\bos\.system\s*\(": "os.system",
        r"\bos\.popen\s*\(": "os.popen",
        r"(?<![\w.])eval\s*\(": "eval",
        r"(?<![\w.])exec\s*\(": "exec",
        r"\bpickle\b": "pickle",
        r"\bimport\s+requests\b": "сторонний HTTP-клиент requests",
        r"\burllib\.request\b": "сетевой клиент urllib",
        r"\bhttp\.client\b": "HTTP-клиент",
        r"\bsmtplib\b": "почтовый клиент",
        r"\bftplib\b": "FTP-клиент",
    }
    for path in runtime_files:
        source = path.read_text(encoding="utf-8")
        for pattern, description in forbidden_patterns.items():
            assert not re.search(pattern, source), (
                f"{path.relative_to(ROOT)}: запрещённый шаблон ({description})"
            )
    # В рабочем коде нет обращений к внешним URL (обновление OUI — отдельный ручной скрипт).
    for path in runtime_files:
        source = path.read_text(encoding="utf-8")
        # Единственный допустимый URL — XML-пространство имён SVG (не сетевой запрос).
        without_svg_namespace = source.replace("http://www.w3.org/2000/svg", "")
        assert "http://" not in without_svg_namespace and "https://" not in without_svg_namespace, (
            path.relative_to(ROOT)
        )


def test_subprocess_calls_use_argument_lists_and_timeouts() -> None:
    probes = (ROOT / "core/probes.py").read_text(encoding="utf-8")
    assert "shell=False" in probes
    assert "shell=True" not in probes
    assert "timeout=" in probes
    assert "creationflags=" in probes
    # Единственные системные утилиты, которые вызывает приложение.
    assert '"ping"' in probes and '"arp"' in probes
    assert "SendARP" in probes  # подтверждение кандидатов из ARP-таблицы через Windows API
    # Параметры интерфейсов читаются из реестра Windows: PowerShell не запускается.
    interface = (ROOT / "core/network_interface.py").read_text(encoding="utf-8")
    assert "subprocess" not in interface
    assert "powershell.exe" not in interface.casefold()
    assert "Get-NetIPConfiguration" not in interface
    assert "winreg" in interface
    for dynamic in ('f"powershell', 'f"ping', 'f"arp'):
        assert dynamic not in probes and dynamic not in interface


def test_oui_lookup_does_not_use_external_services() -> None:
    oui = OuiDatabase({"D40DAB": "Shenzhen Cudy Technology"})
    assert oui.lookup("D4:0D:AB:00:87:1C") == "Shenzhen Cudy Technology"
    assert oui.lookup("DA:A1:19:52:7C:0E") == "Локально управляемый адрес"
    assert oui.lookup(None) is None
