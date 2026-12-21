"""Access token and request-rate safeguards for the local workbench."""

import secrets
import threading
import time
from collections import deque
from collections.abc import Callable

DEFAULT_RATE_LIMIT = 120
DEFAULT_RATE_WINDOW = 60.0


def resolve_api_token(configured: str | None) -> tuple[str, bool]:
    """Return the active API token and whether it was generated at startup.

    An explicitly configured token is preserved; otherwise a per-process random
    token is generated so the API is never exposed without authentication.
    """
    if configured and configured.strip():
        return configured.strip(), False
    return secrets.token_urlsafe(24), True


class RateLimiter:
    """In-memory per-client sliding-window rate limiter."""

    def __init__(
        self,
        max_requests: int = DEFAULT_RATE_LIMIT,
        window_seconds: float = DEFAULT_RATE_WINDOW,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_requests < 1 or window_seconds <= 0:
            raise ValueError("max_requests and window_seconds must be positive")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._checks = 0

    def allow(self, key: str) -> tuple[bool, float]:
        """Record one request for *key*; return (allowed, retry_after_seconds)."""
        now = self._clock()
        cutoff = now - self.window_seconds
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                hits = deque()
                self._hits[key] = hits
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.max_requests:
                retry_after = max(0.0, hits[0] + self.window_seconds - now)
                return False, retry_after
            hits.append(now)
            self._checks += 1
            if self._checks % 1024 == 0:
                self._prune(cutoff)
            return True, 0.0

    def _prune(self, cutoff: float) -> None:
        stale = [key for key, hits in self._hits.items() if not hits or hits[-1] <= cutoff]
        for key in stale:
            del self._hits[key]
