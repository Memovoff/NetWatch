"""Локальная база IEEE OUI для определения производителя по MAC-адресу."""

from __future__ import annotations

import csv
from collections.abc import Mapping
from pathlib import Path

from core.validators import normalize_mac


class OuiDatabase:
    def __init__(self, entries: Mapping[str, str] | None = None) -> None:
        self._entries: dict[str, str] = {key.upper(): value for key, value in (entries or {}).items()}

    def __len__(self) -> int:
        return len(self._entries)

    @classmethod
    def load(cls, path: Path) -> OuiDatabase:
        entries: dict[str, str] = {}
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fields = set(reader.fieldnames or [])
            if {"assignment", "organization_name"} <= fields:
                for row in reader:
                    prefix = (row.get("assignment") or "").strip().upper()
                    vendor = (row.get("organization_name") or "").strip()
                    if len(prefix) == 6 and vendor:
                        entries[prefix] = vendor
            elif {"Assignment", "Organization Name"} <= fields:
                for row in reader:
                    prefix = (row.get("Assignment") or "").strip().upper()
                    vendor = (row.get("Organization Name") or "").strip()
                    if len(prefix) == 6 and vendor:
                        entries[prefix] = vendor
            else:
                raise ValueError("Неизвестный формат базы OUI")
        return cls(entries)

    def lookup(self, mac_address: str | None) -> str | None:
        if not mac_address:
            return None
        try:
            normalized = normalize_mac(mac_address)
        except ValueError:
            return None
        if normalized is None:
            return None
        first_octet = int(normalized[:2], 16)
        if first_octet & 0x01:
            return None
        if first_octet & 0x02:
            return "Локально управляемый адрес"
        prefix = normalized[:8].replace(":", "")
        return self._entries.get(prefix)
