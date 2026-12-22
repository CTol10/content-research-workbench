"""Lazy pyautogui proxy for WeChat desktop modules.

Importing pyautogui on a headless Linux host imports mouseinfo, which requires
DISPLAY. Desktop scraping still loads the real module on first use, while the
rest of the package can be imported safely for tests and CLI help.
"""

from typing import Any


class _LazyPyAutoGui:
    def __init__(self) -> None:
        self._module: Any = None

    def _load(self) -> Any:
        if self._module is None:
            import pyautogui

            pyautogui.PAUSE = 0.1
            pyautogui.FAILSAFE = False
            self._module = pyautogui
        return self._module

    def __getattr__(self, name: str) -> Any:
        return getattr(self._load(), name)


pyautogui = _LazyPyAutoGui()
