"""Генерация иконки приложения NetWatch (PNG и ICO) из векторного мотива.

Скрипт запускается вручную при сборке; использует Pillow только на этапе разработки.
"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ICON_DIR = PROJECT_ROOT / "resources" / "icons"
PNG_PATH = ICON_DIR / "netwatch.png"
ICO_PATH = ICON_DIR / "netwatch.ico"
ACCENT = (0, 122, 255, 255)
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)


def _draw_master(size: int = 1024) -> Image.Image:
    scale = 4
    canvas = size * scale
    image = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    margin = int(48 * scale)
    radius = int(228 * scale)
    draw.rounded_rectangle((margin, margin, canvas - margin, canvas - margin), radius=radius, fill=ACCENT)

    cx = cy = canvas / 2
    outer_r = 292 * scale
    inner_r = 156 * scale
    outer_box = (cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r)
    inner_box = (cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r)

    draw.ellipse(outer_box, outline=(255, 255, 255, 70), width=int(34 * scale))
    draw.arc(
        outer_box,
        start=-68,
        end=52,
        fill=(255, 255, 255, 255),
        width=int(46 * scale),
    )
    draw.arc(
        inner_box,
        start=70,
        end=265,
        fill=(255, 255, 255, 235),
        width=int(46 * scale),
    )
    dot_r = 58 * scale
    draw.ellipse((cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r), fill=(255, 255, 255, 255))
    for angle in (-136, 124):
        px = cx + outer_r * math.cos(math.radians(angle))
        py = cy + outer_r * math.sin(math.radians(angle))
        burst_r = 20 * scale
        draw.ellipse(
            (px - burst_r, py - burst_r, px + burst_r, py + burst_r),
            fill=(255, 255, 255, 210),
        )
    return image.resize((size, size), Image.Resampling.LANCZOS)


def generate_icons() -> Path:
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    master = _draw_master(512)
    master.resize((256, 256), Image.Resampling.LANCZOS).save(PNG_PATH, "PNG")
    master.save(ICO_PATH, format="ICO", sizes=[(size, size) for size in ICO_SIZES])
    return ICO_PATH


if __name__ == "__main__":
    path = generate_icons()
    print(f"Иконка сгенерирована: {path}")
