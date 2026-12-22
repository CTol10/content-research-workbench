"""Detect an installed Chromium-compatible browser channel."""

import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

_FALLBACK_PATHS = (
    (r"C:\Program Files\Google\Chrome\Application\chrome.exe", "chrome"),
    (r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe", "chrome"),
    (r"C:\Program Files\Microsoft\Edge\Application\msedge.exe", "msedge"),
    (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", "msedge"),
    (r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe", "chrome"),
)
_CACHED_CHANNEL: str | None = None
_CHANNEL_PROBED = False


def detect_browser_channel_fallback() -> str | None:
    """Detect browser by checking common Windows install paths."""
    for path_pattern, channel in _FALLBACK_PATHS:
        if Path(path_pattern).exists():
            return channel
    return None


def detect_browser_channel() -> str | None:
    """Return an installed browser channel name ('chrome'/'msedge') or None."""
    if getattr(sys, "frozen", False):
        import winreg

        for reg_key, channel in (
            (r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe", "chrome"),
            (r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe", "msedge"),
        ):
            try:
                key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, reg_key)
                val, _ = winreg.QueryValueEx(key, "")
                winreg.CloseKey(key)
                if val and Path(val).exists():
                    return channel
            except (OSError, FileNotFoundError):
                logger.debug("读取浏览器注册表项失败: %s", reg_key, exc_info=True)
        return detect_browser_channel_fallback()

    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            for channel in ("chrome", "msedge"):
                try:
                    browser = playwright.chromium.launch(channel=channel, headless=True)
                    browser.close()
                    return channel
                except Exception:
                    logger.debug("浏览器通道 %s 不可用", channel, exc_info=True)
    except Exception:
        logger.debug("Playwright 浏览器通道探测失败", exc_info=True)
    return None


def get_browser_channel() -> str | None:
    """Return the browser channel, caching the synchronous probe result."""
    global _CACHED_CHANNEL, _CHANNEL_PROBED
    if not _CHANNEL_PROBED:
        _CACHED_CHANNEL = detect_browser_channel()
        _CHANNEL_PROBED = True
    return _CACHED_CHANNEL


def select_browser_channel() -> str | None:
    """Return an explicit env override or the installed channel, if any.

    Returning None lets Playwright use its bundled Chromium, which is what the
    container image installs.
    """
    configured = os.environ.get("RESEARCH_BROWSER_CHANNEL", "").strip()
    if configured:
        return None if configured.lower() == "none" else configured
    return get_browser_channel()
