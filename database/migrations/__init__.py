"""Миграции базы данных NetWatch."""

from database.migrations.manager import (
    DEFAULT_MIGRATIONS,
    Migration,
    MigrationFunc,
    MigrationManager,
)

__all__ = ["DEFAULT_MIGRATIONS", "Migration", "MigrationFunc", "MigrationManager"]
