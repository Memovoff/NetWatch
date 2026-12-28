"""Преобразование CSS-цветов из дизайн-токенов в QColor."""

from __future__ import annotations

import re

from PySide6.QtGui import QColor

_RGBA_RE = re.compile(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*([0-9.]+))?\s*\)", re.IGNORECASE)


def qcolor(value: str, alpha: float | None = None) -> QColor:
    """Поддерживает #RRGGBB и rgba(r, g, b, a); alpha переопределяет прозрачность 0..1."""
    match = _RGBA_RE.fullmatch(value.strip())
    if match:
        red, green, blue = (int(match.group(index)) for index in (1, 2, 3))
        base_alpha = float(match.group(4)) if match.group(4) is not None else 1.0
        color = QColor(red, green, blue)
        color.setAlphaF(base_alpha if alpha is None else max(0.0, min(1.0, alpha)))
        return color
    color = QColor(value.strip())
    if not color.isValid():
        return QColor("#000000")
    if alpha is not None:
        color.setAlphaF(max(0.0, min(1.0, alpha)))
    return color
