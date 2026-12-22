"""Lazy Win32 DLL access for WeChat desktop helpers.

Windows desktop modules are importable on headless Linux so the rest of the
package can be tested and loaded for CLI help; actual calls load ctypes.windll
only when a Win32 API is invoked.
"""

from typing import Any


class LazyWinDll:
    def __init__(self, name: str) -> None:
        self._name = name
        self._dll: Any = None

    def _load(self) -> Any:
        if self._dll is None:
            import ctypes

            self._dll = getattr(ctypes.windll, self._name)
        return self._dll

    def __getattr__(self, name: str) -> Any:
        return getattr(self._load(), name)


user32 = LazyWinDll("user32")
gdi32 = LazyWinDll("gdi32")
kernel32 = LazyWinDll("kernel32")
