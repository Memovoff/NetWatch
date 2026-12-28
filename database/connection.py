"""Подключение к SQLite и управление сессиями."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool


def _apply_sqlite_pragmas(dbapi_connection: object, _connection_record: object) -> None:
    cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA synchronous=NORMAL")
    finally:
        cursor.close()


class Database:
    """Фабрика короткоживущих сессий. Каждый поток открывает собственную сессию."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        # WAL — постоянный режим файла; включаем его до создания пула соединений,
        # чтобы PRAGMA не выполнялась внутри транзакции SQLAlchemy.
        bootstrap = sqlite3.connect(path, timeout=15.0)
        try:
            bootstrap.execute("PRAGMA journal_mode=WAL")
        finally:
            bootstrap.close()
        url = URL.create("sqlite", database=str(path))
        self.engine: Engine = create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": 15.0},
            poolclass=NullPool,
        )
        event.listen(self.engine, "connect", _apply_sqlite_pragmas)

        @event.listens_for(self.engine, "begin")
        def _begin_immediate(connection: object) -> None:
            # SQLite в режиме WAL допускает одного писателя; BEGIN IMMEDIATE берёт
            # блокировку заранее и исключает ошибки обновления снимка при конкуренции.
            connection.exec_driver_sql("BEGIN IMMEDIATE")  # type: ignore[attr-defined]

        self._session_factory = sessionmaker(bind=self.engine, expire_on_commit=False, autoflush=True)
        if os.name != "nt":
            with suppress(OSError):
                path.chmod(0o600)

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self._session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def dispose(self) -> None:
        self.engine.dispose()
