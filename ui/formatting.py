"""Форматирование дат, длительностей и размеров для интерфейса."""

from __future__ import annotations

import html
from datetime import datetime, timedelta
from pathlib import Path

from app.timeutil import to_local, utcnow


def escape_tooltip(value: str) -> str:
    """Экранирует HTML в подсказках, чтобы имена из сети не трактовались как разметка."""
    return html.escape(value, quote=False)


_MONTHS_SHORT = (
    "янв.",
    "февр.",
    "мар.",
    "апр.",
    "мая",
    "июн.",
    "июл.",
    "авг.",
    "сент.",
    "окт.",
    "нояб.",
    "дек.",
)


def plural_ru(number: int, one: str, few: str, many: str) -> str:
    value = abs(number) % 100
    if 11 <= value <= 19:
        return many
    value %= 10
    if value == 1:
        return one
    if 2 <= value <= 4:
        return few
    return many


def format_datetime(value: datetime | None, *, seconds: bool = False) -> str:
    if value is None:
        return "—"
    local = to_local(value)
    date_part = f"{local.day} {_MONTHS_SHORT[local.month - 1]} {local.year}"
    time_part = local.strftime("%H:%M:%S" if seconds else "%H:%M")
    return f"{date_part}, {time_part}"


def format_short_datetime(value: datetime | None) -> str:
    if value is None:
        return "—"
    local = to_local(value)
    return local.strftime("%d.%m.%Y %H:%M")


def format_relative(value: datetime | None) -> str:
    if value is None:
        return "—"
    local = to_local(value)
    now_local = to_local(utcnow())
    delta = now_local - local
    if delta < timedelta(0):
        return format_datetime(value)
    seconds = int(delta.total_seconds())
    if seconds < 50:
        return "только что"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} {plural_ru(minutes, 'минуту', 'минуты', 'минут')} назад"
    hours = minutes // 60
    if local.date() == now_local.date():
        return f"{hours} {plural_ru(hours, 'час', 'часа', 'часов')} назад"
    if local.date() == (now_local - timedelta(days=1)).date():
        return f"вчера, {local.strftime('%H:%M')}"
    return format_datetime(value)


def format_ms(value: float | None) -> str:
    if value is None:
        return "—"
    if value >= 100:
        return f"{value:.0f} мс"
    text = f"{value:.1f}".replace(".", ",")
    return f"{text} мс"


def format_duration_ms(value_ms: int | float | None) -> str:
    if value_ms is None:
        return "—"
    seconds = max(0.0, float(value_ms) / 1000.0)
    if seconds < 1.0:
        return f"{round(value_ms)} мс"
    if seconds < 60.0:
        return f"{seconds:.1f} с".replace(".", ",")
    minutes = int(seconds // 60)
    rest = int(seconds % 60)
    return f"{minutes} мин {rest:02d} с"


def format_size(num_bytes: int | float) -> str:
    size = float(num_bytes)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if size < 1024.0 or unit == "ГБ":
            if unit == "Б":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}".replace(".", ",")
        size /= 1024.0
    return f"{size:.1f} ГБ"


def format_interval(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} {plural_ru(seconds, 'секунда', 'секунды', 'секунд')}"
    minutes = seconds // 60
    return f"{minutes} {plural_ru(minutes, 'минута', 'минуты', 'минут')}"


def format_host_count(count: int) -> str:
    return f"{count} {plural_ru(count, 'адрес', 'адреса', 'адресов')}"


def database_size(database_path: Path) -> int:
    total = 0
    for candidate in (
        database_path,
        Path(f"{database_path}-wal"),
        Path(f"{database_path}-shm"),
    ):
        try:
            total += candidate.stat().st_size
        except OSError:
            continue
    return total
