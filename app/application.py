"""Сборка зависимостей приложения и управление их жизненным циклом."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from PySide6.QtWidgets import QApplication

from app.config import AppConfig, AppPreferences
from app.timeutil import utcnow
from core.event_manager import EventManager
from core.network_diagnostics import NetworkDiagnostics
from core.network_interface import NetworkInterfaceProvider
from core.network_manager import NetworkManager
from core.oui_database import OuiDatabase
from core.scanner import NetworkScanner
from database.connection import Database
from database.migrations import MigrationManager
from database.repositories import (
    HistoryMaintenanceRepository,
    ScanSessionRepository,
)
from services.diagnostics_service import DiagnosticsService
from services.export_service import ExportService
from services.history_service import HistoryService
from services.monitoring_service import MonitoringService
from services.preferences_service import PreferencesService
from services.scanning_service import ScanningService
from ui.styles.theme import ThemeManager

logger = logging.getLogger(__name__)


@dataclass
class AppContext:
    config: AppConfig
    db: Database
    oui: OuiDatabase
    network_provider: NetworkInterfaceProvider
    network_manager: NetworkManager
    events: EventManager
    preferences_service: PreferencesService
    preferences: AppPreferences
    theme: ThemeManager
    scanner: NetworkScanner
    scanning: ScanningService
    monitoring: MonitoringService
    diagnostics: DiagnosticsService
    history: HistoryService
    export_service: ExportService

    def save_preferences(self, **changes: Any) -> AppPreferences:
        previous = self.preferences
        updated = self.preferences_service.update(previous, **changes)
        self.preferences = updated
        self.theme.set_reduce_motion(updated.reduce_motion)
        if updated.theme != previous.theme or updated.theme != self.theme.tokens.name:
            self.theme.apply_theme(updated.theme)
        monitor_fields = ("monitor_enabled", "monitor_interval", "monitor_discover_new")
        if any(getattr(previous, field) != getattr(updated, field) for field in monitor_fields):
            self.monitoring.configure(
                enabled=updated.monitor_enabled,
                interval_seconds=updated.monitor_interval,
                discover_new=updated.monitor_discover_new,
            )
        if previous.history_retention_days != updated.history_retention_days:
            try:
                self.history.prune_old(updated.history_retention_days)
            except Exception:
                logger.exception("Не удалось применить срок хранения истории")
        self.events.preferences_changed.emit(updated)
        return updated

    def stop_workers(self) -> None:
        """Останавливает фоновые задачи; безопасно вызывать повторно."""
        self.monitoring.shutdown()
        self.scanning.shutdown()
        self.diagnostics.shutdown()

    def close(self) -> None:
        self.stop_workers()
        self.db.dispose()


def build_context(config: AppConfig, application: QApplication) -> AppContext:
    db = Database(config.database_path)
    MigrationManager(db.engine).migrate()
    preferences_service = PreferencesService(db)
    preferences = preferences_service.load()

    now = utcnow()
    with db.session() as session:
        ScanSessionRepository(session).mark_interrupted(now)
        HistoryMaintenanceRepository(session).prune_before(
            now - timedelta(days=preferences.history_retention_days)
        )

    try:
        oui = OuiDatabase.load(config.oui_database_path)
    except (OSError, ValueError) as exc:
        logger.warning("Не удалось загрузить базу OUI (%s): поиск производителей недоступен", exc)
        oui = OuiDatabase()

    provider = NetworkInterfaceProvider()
    network_manager = NetworkManager(provider, max_hosts=config.scan_max_hosts)
    events = EventManager()
    scanner = NetworkScanner(config)
    scanning = ScanningService(
        config=config,
        db=db,
        scanner=scanner,
        network_manager=network_manager,
        oui=oui,
        events=events,
    )
    monitoring = MonitoringService(
        config=config,
        db=db,
        scanner=scanner,
        oui=oui,
        network_manager=network_manager,
        events=events,
        scan_busy_check=lambda: scanning.is_running,
    )
    scanning.set_monitor_busy_check(lambda: monitoring.is_busy)

    diagnostics_core = NetworkDiagnostics(
        ping_timeout=config.diagnostics_timeout,
        tcp_timeout=config.tcp_connect_timeout,
        dns_timeout=config.dns_timeout,
    )
    diagnostics = DiagnosticsService(config=config, db=db, diagnostics=diagnostics_core, events=events)
    history = HistoryService(db, events)
    export_service = ExportService()

    theme = ThemeManager(application)
    theme.set_reduce_motion(preferences.reduce_motion)
    theme.apply_theme(preferences.theme, force=True)

    context = AppContext(
        config=config,
        db=db,
        oui=oui,
        network_provider=provider,
        network_manager=network_manager,
        events=events,
        preferences_service=preferences_service,
        preferences=preferences,
        theme=theme,
        scanner=scanner,
        scanning=scanning,
        monitoring=monitoring,
        diagnostics=diagnostics,
        history=history,
        export_service=export_service,
    )
    monitoring.configure(
        enabled=preferences.monitor_enabled,
        interval_seconds=preferences.monitor_interval,
        discover_new=preferences.monitor_discover_new,
    )
    return context
