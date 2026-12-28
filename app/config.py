"""Конфигурация приложения и пользовательские предпочтения."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.constants import (
    APP_NAME,
    DB_FILENAME,
    LOG_FILENAME,
    MAX_PARALLEL_PROBES,
    MAX_SCAN_HOSTS,
    MONITOR_INTERVAL_CHOICES,
    OUI_RESOURCE_NAME,
    resource_root,
)
from models.device import ScanMode


def default_data_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base) / APP_NAME
        return Path.home() / "AppData" / "Local" / APP_NAME
    base = os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base) / "netwatch"
    return Path.home() / ".local" / "share" / "netwatch"


class AppConfig(BaseSettings):
    """Настройки, задаваемые окружением (NETWATCH_*) или файлом .env."""

    model_config = SettingsConfigDict(
        env_prefix="NETWATCH_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    data_dir: Path = Field(default_factory=default_data_dir)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    scan_max_hosts: int = Field(default=MAX_SCAN_HOSTS, ge=4, le=MAX_SCAN_HOSTS)
    scan_chunk_size: int = Field(default=32, ge=4, le=128)
    scan_workers: int = Field(default=MAX_PARALLEL_PROBES, ge=1, le=MAX_PARALLEL_PROBES)
    scan_arp_timeout: float = Field(default=1.0, ge=0.2, le=5.0)
    scan_ping_timeout: float = Field(default=0.7, ge=0.2, le=5.0)
    scan_tcp_timeout: float = Field(default=0.25, ge=0.05, le=2.0)
    monitor_failure_threshold: int = Field(default=2, ge=1, le=5)
    monitor_workers: int = Field(default=24, ge=1, le=64)
    diagnostics_timeout: float = Field(default=0.8, ge=0.2, le=5.0)
    tcp_connect_timeout: float = Field(default=2.0, ge=0.2, le=10.0)
    dns_timeout: float = Field(default=3.0, ge=0.5, le=10.0)

    @property
    def database_path(self) -> Path:
        return self.data_dir / DB_FILENAME

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def log_path(self) -> Path:
        return self.log_dir / LOG_FILENAME

    @property
    def oui_database_path(self) -> Path:
        return resource_root() / "databases" / OUI_RESOURCE_NAME

    def ensure_directories(self) -> None:
        for directory in (self.data_dir, self.log_dir):
            directory.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                directory.chmod(0o700)


class AppPreferences(BaseModel):
    """Пользовательские настройки, сохраняемые в таблице settings."""

    model_config = ConfigDict(extra="ignore")

    theme: Literal["light", "dark"] = "light"
    reduce_motion: bool = False
    monitor_enabled: bool = False
    monitor_interval: int = 30
    monitor_discover_new: bool = True
    default_scan_mode: ScanMode = ScanMode.FAST
    network_name: str = "Локальная сеть"
    history_retention_days: int = Field(default=90, ge=7, le=365)

    @field_validator("monitor_interval")
    @classmethod
    def _validate_interval(cls, value: int) -> int:
        if value not in MONITOR_INTERVAL_CHOICES:
            raise ValueError("Недопустимый интервал мониторинга")
        return value

    @field_validator("network_name")
    @classmethod
    def _validate_network_name(cls, value: str) -> str:
        cleaned = " ".join(value.replace("\x00", "").split())
        if not cleaned:
            return "Локальная сеть"
        if any(ord(ch) < 32 for ch in cleaned):
            raise ValueError("Название сети содержит недопустимые символы")
        return cleaned[:64]
