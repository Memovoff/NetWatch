"""Общие фикстуры тестов NetWatch."""

from __future__ import annotations

import os
from collections.abc import Iterator

# Автотесты не должны открывать реальные окна и обращаться к сети.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from app.config import AppConfig
from database.connection import Database
from database.migrations import MigrationManager


@pytest.fixture
def config(tmp_path) -> AppConfig:
    return AppConfig(
        data_dir=tmp_path / "data",
        scan_chunk_size=4,
        scan_workers=2,
        scan_arp_timeout=0.2,
        scan_ping_timeout=0.2,
        scan_tcp_timeout=0.05,
        diagnostics_timeout=0.2,
        tcp_connect_timeout=0.2,
        dns_timeout=0.5,
    )


@pytest.fixture
def db(config: AppConfig) -> Iterator[Database]:
    config.ensure_directories()
    database = Database(config.database_path)
    MigrationManager(database.engine).migrate()
    try:
        yield database
    finally:
        database.dispose()


@pytest.fixture
def ui_context_factory(tmp_path, qapp, monkeypatch):
    """Фабрика тестового AppContext с подменёнными сетевыми зависимостями."""
    from app.application import build_context
    from tests.helpers import StaticProvider, make_interface

    created = []

    def factory(
        *,
        interfaces=None,
        scanner=None,
        provider=None,
        network_manager=None,
        theme: str = "light",
        **pref_overrides,
    ):

        iface_list = interfaces if interfaces is not None else [make_interface()]
        static_provider = provider or StaticProvider(iface_list)
        monkeypatch.setattr("app.application.NetworkInterfaceProvider", lambda: static_provider)
        if network_manager is not None:
            monkeypatch.setattr("app.application.NetworkManager", lambda *args, **kwargs: network_manager)
        if scanner is not None:
            monkeypatch.setattr("app.application.NetworkScanner", lambda _config: scanner)
        config = AppConfig(data_dir=tmp_path / f"ui-data-{len(created)}")
        context = build_context(config, qapp)
        context.theme.set_reduce_motion(True)
        if theme != "light" or pref_overrides:
            context.save_preferences(theme=theme, **pref_overrides)
            context.theme.set_reduce_motion(context.preferences.reduce_motion)
        created.append(context)
        return context

    yield factory
    for context in created:
        context.close()
