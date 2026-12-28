"""Дизайн-токены NetWatch (светлая и тёмная темы)."""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True, slots=True)
class ThemeTokens:
    name: str
    is_dark: bool
    bg: str
    surface: str
    surface_secondary: str
    surface_hover: str
    sidebar: str
    sidebar_hover: str
    sidebar_active: str
    sidebar_active_text: str
    text: str
    text_secondary: str
    text_tertiary: str
    border: str
    border_strong: str
    accent: str
    accent_hover: str
    accent_pressed: str
    accent_soft: str
    accent_border: str
    accent_disabled: str
    on_accent: str
    on_accent_disabled: str
    success: str
    success_soft: str
    warning: str
    warning_soft: str
    danger: str
    danger_hover: str
    danger_soft: str
    neutral: str
    neutral_soft: str
    input_bg: str
    input_border: str
    row_hover: str
    row_selected: str
    header_bg: str
    scrollbar: str
    scrollbar_hover: str
    overlay: str
    tooltip_bg: str
    tooltip_text: str
    tooltip_border: str
    shadow: str
    chart_axis: str
    chart_grid: str

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


LIGHT_TOKENS = ThemeTokens(
    name="light",
    is_dark=False,
    bg="#F5F5F7",
    surface="#FFFFFF",
    surface_secondary="#F0F0F2",
    surface_hover="#F6F6F8",
    sidebar="#ECECEF",
    sidebar_hover="#E4E4E8",
    sidebar_active="#E1ECFB",
    sidebar_active_text="#0062CC",
    text="#1D1D1F",
    text_secondary="#86868B",
    text_tertiary="#A1A1A6",
    border="#E5E5EA",
    border_strong="#D1D1D6",
    accent="#007AFF",
    accent_hover="#0071EB",
    accent_pressed="#0064D2",
    accent_soft="rgba(0, 122, 255, 0.10)",
    accent_border="rgba(0, 122, 255, 0.24)",
    accent_disabled="#B7D9FF",
    on_accent="#FFFFFF",
    on_accent_disabled="#F4F9FF",
    success="#34C759",
    success_soft="rgba(52, 199, 89, 0.13)",
    warning="#FF9F0A",
    warning_soft="rgba(255, 159, 10, 0.14)",
    danger="#FF3B30",
    danger_hover="#E6352B",
    danger_soft="rgba(255, 59, 48, 0.11)",
    neutral="#8E8E93",
    neutral_soft="rgba(142, 142, 147, 0.14)",
    input_bg="#FFFFFF",
    input_border="#D5D5DA",
    row_hover="#F7F7F9",
    row_selected="#EAF3FF",
    header_bg="#FAFAFB",
    scrollbar="rgba(0, 0, 0, 0.18)",
    scrollbar_hover="rgba(0, 0, 0, 0.30)",
    overlay="rgba(20, 20, 24, 0.38)",
    tooltip_bg="#1D1D1F",
    tooltip_text="#F5F5F7",
    tooltip_border="#1D1D1F",
    shadow="rgba(0, 0, 0, 0.10)",
    chart_axis="#D1D1D6",
    chart_grid="rgba(0, 0, 0, 0.06)",
)

DARK_TOKENS = ThemeTokens(
    name="dark",
    is_dark=True,
    bg="#161617",
    surface="#222225",
    surface_secondary="#2C2C30",
    surface_hover="#28282C",
    sidebar="#1C1C1F",
    sidebar_hover="#2A2A2E",
    sidebar_active="#17324F",
    sidebar_active_text="#6BB5FF",
    text="#F5F5F7",
    text_secondary="#98989D",
    text_tertiary="#6E6E73",
    border="#38383D",
    border_strong="#48484D",
    accent="#0A84FF",
    accent_hover="#2B94FF",
    accent_pressed="#0074E5",
    accent_soft="rgba(10, 132, 255, 0.16)",
    accent_border="rgba(10, 132, 255, 0.34)",
    accent_disabled="#23486D",
    on_accent="#FFFFFF",
    on_accent_disabled="#B8D7F5",
    success="#30D158",
    success_soft="rgba(48, 209, 88, 0.15)",
    warning="#FF9F0A",
    warning_soft="rgba(255, 159, 10, 0.16)",
    danger="#FF453A",
    danger_hover="#E83E34",
    danger_soft="rgba(255, 69, 58, 0.15)",
    neutral="#8E8E93",
    neutral_soft="rgba(142, 142, 147, 0.20)",
    input_bg="#2C2C30",
    input_border="#48484D",
    row_hover="#27272B",
    row_selected="#18324D",
    header_bg="#1F1F22",
    scrollbar="rgba(255, 255, 255, 0.20)",
    scrollbar_hover="rgba(255, 255, 255, 0.32)",
    overlay="rgba(0, 0, 0, 0.56)",
    tooltip_bg="#F5F5F7",
    tooltip_text="#1D1D1F",
    tooltip_border="#F5F5F7",
    shadow="rgba(0, 0, 0, 0.40)",
    chart_axis="#48484D",
    chart_grid="rgba(255, 255, 255, 0.07)",
)

TOKENS_BY_NAME = {"light": LIGHT_TOKENS, "dark": DARK_TOKENS}


def tokens_for(name: str) -> ThemeTokens:
    return TOKENS_BY_NAME.get(name, LIGHT_TOKENS)
