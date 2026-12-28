"""Обновление локальной базы производителей MAC-адресов.

Скрипт запускается вручную разработчиком или мейнтейнером и не выполняется
самим приложением. Источник по умолчанию — публичный список префиксов Nmap,
основанный на реестре IEEE. Официальный CSV IEEE также поддерживается.
"""

from __future__ import annotations

import argparse
import csv
import io
import os
import re
import sys
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = PROJECT_ROOT / "resources" / "databases" / "oui.csv"
SOURCES = {
    "nmap": "https://raw.githubusercontent.com/nmap/nmap/master/nmap-mac-prefixes",
    "ieee": "https://standards-oui.ieee.org/oui/oui.csv",
}
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
HEX6 = re.compile(r"^[0-9A-Fa-f]{6}$")
USER_AGENT = "NetWatch-OUI-Updater/1.0 (+https://github.com/netwatch/netwatch)"


def fetch_text(url: str, timeout: float = 60.0) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise ValueError("Разрешены только HTTPS-источники")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    # Схема HTTPS проверена выше; источник задаётся мейнтейнером вручную.
    with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310
        raw: bytes = response.read(MAX_DOWNLOAD_BYTES + 1)
    if len(raw) > MAX_DOWNLOAD_BYTES:
        raise ValueError("Источник превышает допустимый размер 25 МБ")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("Источник не является корректным UTF-8") from exc


def parse_nmap_prefixes(text: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split(None, 1)
        if len(parts) != 2 or not HEX6.match(parts[0]):
            continue
        vendor = parts[1].strip()
        if vendor:
            entries[parts[0].upper()] = vendor
    return entries


def parse_ieee_csv(text: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "Assignment" not in reader.fieldnames:
        raise ValueError("Неожиданный формат CSV IEEE: нет колонки Assignment")
    for row in reader:
        assignment = (row.get("Assignment") or "").strip()
        vendor = (row.get("Organization Name") or "").strip()
        if HEX6.match(assignment) and vendor:
            entries[assignment.upper()] = vendor
    return entries


def write_database(entries: dict[str, str], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix="oui-", suffix=".tmp", dir=output.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["assignment", "organization_name"])
            for assignment in sorted(entries):
                writer.writerow([assignment, entries[assignment]])
        os.replace(temp_path, output)
    finally:
        temp_path.unlink(missing_ok=True)


def update_oui(source: str, output: Path, url: str | None = None) -> int:
    fetch_url = url or SOURCES[source]
    text = fetch_text(fetch_url)
    entries = parse_nmap_prefixes(text) if source == "nmap" else parse_ieee_csv(text)
    if len(entries) < 1000:
        raise ValueError(f"Получено подозрительно мало записей OUI: {len(entries)}")
    write_database(entries, output)
    return len(entries)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Обновить локальную базу производителей NetWatch")
    parser.add_argument("--source", choices=sorted(SOURCES), default="nmap")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--url", default=None, help="Переопределить HTTPS-адрес источника")
    args = parser.parse_args(argv)
    try:
        count = update_oui(args.source, args.output, args.url)
    except (OSError, ValueError) as exc:
        print(f"Ошибка обновления: {exc}", file=sys.stderr)
        return 1
    print(f"База OUI обновлена: {count} записей -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
