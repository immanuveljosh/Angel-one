"""Centralised SmartAPI rate limiter.

* Sliding-window counters for per-second, per-minute and per-hour limits (docs RateLimit page).
* Keyed by (client_code, category): "The Rate limit is calculated on the basis of client code."
* Callers queue FIFO behind an asyncio.Lock; if the required wait exceeds ``max_wait`` the call
  fails fast with RateLimitedError instead of piling up (no unbounded queues, no retry loops).
* When SmartAPI itself answers 403 rate-limit, ``penalize`` freezes the bucket briefly.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from app.smartapi.constants import RateCategory
from app.smartapi.errors import RateLimitedError

_WINDOWS = (1.0, 60.0, 3600.0)


@dataclass
class BucketStats:
    calls: int = 0
    waited_calls: int = 0
    total_wait_s: float = 0.0
    rejected_local: int = 0
    rejected_remote: int = 0
    last_call_at: float | None = None


@dataclass
class _Bucket:
    limits: tuple[int, int, int]
    events: deque[float] = field(default_factory=deque)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    frozen_until: float = 0.0
    stats: BucketStats = field(default_factory=BucketStats)

    def required_wait(self, now: float) -> float:
        # Drop events older than the largest window in use.
        horizon = max((w for w, lim in zip(_WINDOWS, self.limits, strict=True) if lim > 0), default=1.0)
        while self.events and now - self.events[0] >= horizon:
            self.events.popleft()
        wait = max(0.0, self.frozen_until - now)
        for window, limit in zip(_WINDOWS, self.limits, strict=True):
            if limit <= 0:
                continue
            # count events inside this window
            in_window = [t for t in self.events if now - t < window]
            if len(in_window) >= limit:
                oldest_relevant = in_window[len(in_window) - limit]
                wait = max(wait, window - (now - oldest_relevant) + 0.002)
        return wait


class RateLimiter:
    def __init__(
        self,
        limits: dict[RateCategory, tuple[int, int, int]],
        *,
        max_wait: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], object] = asyncio.sleep,
    ) -> None:
        self._limits = limits
        self._max_wait = max_wait
        self._clock = clock
        self._sleep = sleep
        self._buckets: dict[tuple[str, RateCategory], _Bucket] = {}

    def _bucket(self, client_code: str, category: RateCategory) -> _Bucket:
        key = (client_code, category)
        b = self._buckets.get(key)
        if b is None:
            b = _Bucket(limits=self._limits.get(category, (1, 0, 0)))
            self._buckets[key] = b
        return b

    async def acquire(self, client_code: str, category: RateCategory, *, max_wait: float | None = None) -> float:
        """Wait for a slot. Returns seconds waited. Raises RateLimitedError if wait > max_wait."""
        limit_wait = self._max_wait if max_wait is None else max_wait
        b = self._bucket(client_code, category)
        waited = 0.0
        async with b.lock:
            while True:
                now = self._clock()
                need = b.required_wait(now)
                if need <= 0:
                    b.events.append(now)
                    b.stats.calls += 1
                    b.stats.last_call_at = now
                    if waited > 0:
                        b.stats.waited_calls += 1
                        b.stats.total_wait_s += waited
                    return waited
                if waited + need > limit_wait:
                    b.stats.rejected_local += 1
                    raise RateLimitedError(
                        f"local rate limit for '{category}' would require waiting {waited + need:.1f}s "
                        f"(max {limit_wait:.1f}s)",
                        route=str(category),
                    )
                await self._sleep(need)  # type: ignore[misc]
                waited += need

    def penalize(self, client_code: str, category: RateCategory, seconds: float = 1.0) -> None:
        b = self._bucket(client_code, category)
        b.frozen_until = max(b.frozen_until, self._clock() + seconds)
        b.stats.rejected_remote += 1

    def snapshot(self) -> list[dict[str, object]]:
        now = self._clock()
        out: list[dict[str, object]] = []
        for (client, cat), b in sorted(self._buckets.items(), key=lambda kv: (kv[0][0], kv[0][1].value)):
            out.append(
                {
                    "client_code": client,
                    "category": cat.value,
                    "limits": {"per_second": b.limits[0], "per_minute": b.limits[1], "per_hour": b.limits[2]},
                    "used_last_second": sum(1 for t in b.events if now - t < 1),
                    "used_last_minute": sum(1 for t in b.events if now - t < 60),
                    "used_last_hour": sum(1 for t in b.events if now - t < 3600),
                    "frozen_for_s": max(0.0, round(b.frozen_until - now, 3)),
                    "calls": b.stats.calls,
                    "waited_calls": b.stats.waited_calls,
                    "total_wait_s": round(b.stats.total_wait_s, 3),
                    "rejected_local": b.stats.rejected_local,
                    "rejected_remote": b.stats.rejected_remote,
                }
            )
        return out


def limits_from_settings(settings: object) -> dict[RateCategory, tuple[int, int, int]]:
    return {cat: tuple(getattr(settings, f"rl_{cat.value}")) for cat in RateCategory}
