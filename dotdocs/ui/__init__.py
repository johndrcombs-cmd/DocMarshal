"""
DocMarshal theme system — loads tokens from config or falls back to defaults.

When a ``theme`` key is present in the config file, its values override the
corresponding DARK_THEME tokens.  Unspecified tokens keep their defaults.
"""

from __future__ import annotations

from pathlib import Path


DARK_THEME = {
    "window": "#090E17",
    "navigation": "#0D1420",
    "surface": "#111B29",
    "raised": "#172334",
    "input": "#1B293B",
    "surface_hover": "#22334A",
    "selected": "#203B50",
    "border": "#223247",
    "border_quiet": "#182536",
    "border_focus": "#27C2D1",
    "accent": "#F5A814",
    "accent_hover": "#FFB92E",
    "amber_soft": "#D7A247",
    "cyan": "#27C2D1",
    "teal": "#27D3A2",
    "indigo": "#8B7CF6",
    "magenta": "#D65AD1",
    "text": "#F2F6FA",
    "secondary": "#A5B3C4",
    "muted": "#7F91A9",
    "success": "#28C890",
    "warning": "#F2B84B",
    "danger": "#F06464",
}

LIGHT_THEME = dict(DARK_THEME, window="#EDF2F7", navigation="#FFFFFF", surface="#FFFFFF",
                   raised="#F3F7FB", input="#EAF0F6", surface_hover="#DCEAF2", selected="#CDE8F1",
                   border="#B7C9D8", border_quiet="#D4E0EB", border_focus="#00768B", cyan="#006B7A",
                   teal="#00694D", text="#13283B", secondary="#304D64", muted="#425E73",
                   warning="#894700", success="#006849", danger="#A72230", amber_soft="#805103",
                   indigo="#5448AC", magenta="#92338A")


def use_light(config):
    mode = config.get("preferences", {}).get("appearance", "Dark")
    if mode == "System":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
                return bool(winreg.QueryValueEx(key, "AppsUseLightTheme")[0])
        except (ImportError, OSError):
            return False
    return mode == "Light"


UI_TOKENS = {
    "font": {
        "family": "Segoe UI Variable",
        "fallback": "Segoe UI",
        "product": 18,
        "pane_title": 11,
        "body": 10,
        "label": 9,
        "count": 13,
    },
    "spacing": {
        "outer": 8,
        "region": 10,
        "pane_gap": 8,
        "panel_padding": 14,
        "field_group": 10,
        "control": 7,
    },
    "radius": {
        "panel": 11,
        "card": 10,
        "button": 8,
        "input": 8,
        "pill": 18,
        "dialog": 13,
    },
    "elevation": {"toolbar": 1, "panel": 2, "menu": 2, "footer": 2},
    "motion_ms": {"hover": 140, "focus": 140, "press": 120},
}


def resolve_theme(config: dict) -> dict:
    """Merge config-level theme overrides into the default dark palette."""
    theme = dict(LIGHT_THEME if use_light(config) else DARK_THEME)
    overrides = config.get("theme", {})
    if isinstance(overrides, dict):
        for key, value in overrides.items():
            if key in theme and isinstance(value, str) and value.startswith("#"):
                theme[key] = value
    return theme


def resolve_ui_tokens(config: dict) -> dict:
    """Merge config-level ui token overrides into the default set."""
    tokens = {section: dict(values) for section, values in UI_TOKENS.items()}
    overrides = config.get("ui_tokens", {})
    if isinstance(overrides, dict):
        for section, section_values in overrides.items():
            if isinstance(section_values, dict) and section in tokens:
                tokens[section].update(section_values)
    return tokens