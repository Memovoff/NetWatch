"""Сохранение и загрузка пользовательских предпочтений."""

from __future__ import annotations

import json
import logging
from typing import Any

from app.config import AppPreferences
from database.connection import Database
from database.repositories import SettingsRepository

logger = logging.getLogger(__name__)
_PREFERENCES_KEY = "preferences"


class PreferencesService:
    def __init__(self, db: Database) -> None:
        self._db = db

    def load(self) -> AppPreferences:
        with self._db.session() as session:
            raw = SettingsRepository(session).get(_PREFERENCES_KEY)
        if not raw:
            return AppPreferences()
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("Настройки должны быть JSON-объектом")
            return AppPreferences.model_validate(data)
        except (ValueError, TypeError) as exc:
            logger.warning("Сохранённые настройки повреждены, используются значения по умолчанию: %s", exc)
            return AppPreferences()

    def save(self, preferences: AppPreferences) -> None:
        payload = preferences.model_dump_json()
        with self._db.session() as session:
            SettingsRepository(session).set(_PREFERENCES_KEY, payload)

    def update(self, current: AppPreferences, **changes: Any) -> AppPreferences:
        merged = current.model_dump()
        merged.update(changes)
        updated = AppPreferences.model_validate(merged)
        self.save(updated)
        return updated
