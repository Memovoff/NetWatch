"""Простые версионируемые миграции схемы SQLite.

Версия схемы хранится в PRAGMA user_version. Каждая миграция применяется
в отдельной транзакции вместе с обновлением версии, поэтому прерванная
миграция не оставляет базу в промежуточном состоянии.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy import Connection, Engine

from database.models import Base

MigrationFunc = Callable[[Connection], None]


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    upgrade: MigrationFunc


def _baseline(connection: Connection) -> None:
    Base.metadata.create_all(connection)


DEFAULT_MIGRATIONS: tuple[Migration, ...] = (Migration(version=1, name="initial_schema", upgrade=_baseline),)


class MigrationManager:
    def __init__(self, engine: Engine, migrations: Sequence[Migration] = DEFAULT_MIGRATIONS) -> None:
        ordered = tuple(sorted(migrations, key=lambda item: item.version))
        versions = [item.version for item in ordered]
        if not ordered or versions[0] != 1 or len(set(versions)) != len(versions):
            raise ValueError("Миграции должны иметь уникальные версии, начиная с 1")
        if versions != list(range(1, len(versions) + 1)):
            raise ValueError("Версии миграций должны идти последовательно без пропусков")
        self._engine = engine
        self._migrations = ordered

    def current_version(self) -> int:
        with self._engine.connect() as connection:
            value = connection.exec_driver_sql("PRAGMA user_version").scalar_one()
        return int(value)

    def migrate(self) -> list[int]:
        current = self.current_version()
        latest = self._migrations[-1].version
        if current > latest:
            raise RuntimeError(
                f"Версия базы данных ({current}) новее, чем поддерживает приложение ({latest}). "
                "Обновите NetWatch."
            )
        applied: list[int] = []
        for migration in self._migrations:
            if migration.version <= current:
                continue
            with self._engine.begin() as connection:
                migration.upgrade(connection)
                connection.exec_driver_sql(f"PRAGMA user_version = {int(migration.version)}")
            applied.append(migration.version)
        return applied
