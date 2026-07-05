"""Async rate-limit throttle for Kakao report endpoints.

Kakao caps report calls per endpoint (account/campaign/creative reports:
1 req / 5 s; adGroup report: 1 req / 1 s; keyword report: conservative 1 req/s).
This enforces a **minimum interval between successive calls to the same endpoint
key**, so bulk / multi-window reporting stays under the limit instead of getting
429s.

`now`/`sleep` are injectable so the spacing logic is unit-testable without real
waiting. A per-key lock serializes calls to the same endpoint (so two coroutines
hitting the same report endpoint queue rather than both firing immediately).
"""

from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable


class Throttle:
    def __init__(
        self,
        min_intervals: dict[str, float],
        *,
        now: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._min = dict(min_intervals)
        self._now = now
        self._sleep = sleep
        self._last: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def acquire(self, key: str) -> None:
        """Block until it's safe to call `key` again (respecting its interval)."""
        interval = self._min.get(key, 0.0)
        if interval <= 0:
            return
        async with self._lock(key):
            last = self._last.get(key)
            if last is not None:
                wait = interval - (self._now() - last)
                if wait > 0:
                    await self._sleep(wait)
            self._last[key] = self._now()
