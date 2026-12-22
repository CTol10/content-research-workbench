"""Resolve WeChat PC coordinate config paths.

Bundled default profiles live in ``scrapers/wechat/resources/`` and are tracked
in git. Calibration writes user-specific overrides next to the executable
(``config.BASE_DIR`` — repo root in development), so calibrating never dirties
tracked files.
"""

import sys
from pathlib import Path

import config

CONFIG_411_FILENAME = "config.wechat_pc.json"
CONFIG_417_FILENAME = "config.wechat_pc_417.json"

_RESOURCES_DIR = Path(__file__).resolve().parent / "resources"


def override_path(filename: str) -> Path:
    """Return the user-writable override location (exe dir / repo root)."""
    return config.BASE_DIR / filename


def bundled_path(filename: str) -> Path:
    """Return the tracked default path, or its ``_MEIPASS`` copy when frozen."""
    resource = _RESOURCES_DIR / filename
    if resource.exists():
        return resource
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", "")) / filename
    return resource


def resolve_path(filename: str) -> Path | None:
    """Return the override if present, else the bundled default, else ``None``."""
    override = override_path(filename)
    if override.exists():
        return override
    bundled = bundled_path(filename)
    if bundled.exists():
        return bundled
    return None
