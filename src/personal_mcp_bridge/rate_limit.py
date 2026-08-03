"""In-memory fixed-window rate limiter for the HTTP surface.

This project is single-process and single-operator, so a small in-memory
limiter is sufficient; no Redis or other external service is used.

Design rules (see SECURITY.md):

- The limiter is keyed by the actual socket peer address (``request.client``),
  never by ``X-Forwarded-For`` or ``Forwarded``, which are caller-controlled.
- The clock is monotonic and injectable, so tests advance it without sleeping.
- State stays bounded: expired windows are pruned on every check and the
  number of tracked peers is capped.
- Refusals return 429 with a stable ``rate-limited`` error and a
  ``Retry-After`` header.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable

#: Fallback limit for public/tunnel mode when BRIDGE_RATE_LIMIT_PER_MINUTE is
#: not set. Public mode must never run without a finite limit.
DEFAULT_PUBLIC_RATE_LIMIT_PER_MINUTE = 600
#: Hard cap on tracked peer windows so a flood of distinct source addresses
#: cannot grow the dict without bound. The oldest window is evicted beyond it.
MAX_TRACKED_PEERS = 10_000


class RateLimiter:
    """Fixed-window per-key limiter with a monotonic, injectable clock."""

    def __init__(
        self,
        *,
        max_requests: int,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        max_tracked_peers: int = MAX_TRACKED_PEERS,
    ) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be >= 1")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._clock = clock
        self._max_tracked_peers = max_tracked_peers
        # key -> (window_start, requests_in_window)
        self._windows: dict[str, tuple[float, int]] = {}

    def allow(self, key: str) -> tuple[bool, int | None]:
        """Record one request for ``key``.

        Returns ``(allowed, retry_after_seconds)``; when not allowed,
        ``retry_after_seconds`` is the whole seconds until the window resets.
        """
        now = self._clock()
        self._prune(now)
        start, count = self._windows.get(key, (now, 0))
        if now - start >= self.window_seconds:
            start, count = now, 0
        if count >= self.max_requests:
            self._windows[key] = (start, count)
            retry_after = max(1, math.ceil(start + self.window_seconds - now))
            return False, retry_after
        self._windows[key] = (start, count + 1)
        self._cap_tracked_peers()
        return True, None

    def _prune(self, now: float) -> None:
        """Discard windows whose fixed window has fully elapsed."""
        cutoff = now - self.window_seconds
        for key in [k for k, (start, _) in self._windows.items() if start <= cutoff]:
            del self._windows[key]

    def _cap_tracked_peers(self) -> None:
        """Evict the oldest windows so the tracked set stays bounded."""
        while len(self._windows) > self._max_tracked_peers:
            oldest = min(self._windows, key=lambda key: self._windows[key][0])
            del self._windows[oldest]

    def __len__(self) -> int:
        return len(self._windows)


def effective_rate_limit(rate_limit_per_minute: int | None, public_mode: bool) -> int:
    """Resolve the configured value into the effective requests-per-minute.

    - Private/local mode: unlimited (0) unless explicitly configured; an
      explicit ``0`` means disabled.
    - Public/tunnel mode: a positive configured value is used; anything unset,
      invalid, or zero falls back to ``DEFAULT_PUBLIC_RATE_LIMIT_PER_MINUTE``
      (explicit zero is separately refused at startup by
      ``release_mode.assert_release_mode_safe``).
    """
    if public_mode:
        if rate_limit_per_minute is not None and rate_limit_per_minute > 0:
            return rate_limit_per_minute
        return DEFAULT_PUBLIC_RATE_LIMIT_PER_MINUTE
    if rate_limit_per_minute is not None and rate_limit_per_minute > 0:
        return rate_limit_per_minute
    return 0
