"""Market data processing hub.

* Receives decoded ticks from the SmartAPI feed, stamps receive time, keeps the latest state per
  instrument, optionally mirrors to Redis (cache + pub/sub), and fans out normalised JSON to
  browser WebSocket clients that subscribed to that instrument.
* Freshness is explicit: every snapshot carries ``received_at`` and ``age_ms``; consumers decide
  STALE vs LIVE using ``tick_stale_seconds``. Nothing is ever fabricated when data is missing.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

import orjson

from app.smartapi.ws_decoder import Tick

log = logging.getLogger(__name__)

ClientSend = Callable[[dict[str, Any]], Awaitable[None]]


def key_of(exch_seg: str, token: str) -> str:
    return f"{exch_seg.upper()}:{token}"


class MarketHub:
    def __init__(self, stale_seconds: float, redis_url: str | None = None) -> None:
        self.stale_seconds = stale_seconds
        self._latest: dict[str, dict[str, Any]] = {}
        self._clients: dict[str, ClientSend] = {}
        self._client_keys: dict[str, set[str]] = defaultdict(set)
        self._key_clients: dict[str, set[str]] = defaultdict(set)
        self._redis: Any = None
        self._redis_url = redis_url
        self.redis_ok: bool | None = None
        self.ticks_in = 0
        self._dirty: set[str] = set()
        self._flush_task: asyncio.Task[None] | None = None
        self._tick_listeners: list[Callable[[str, dict[str, Any]], None]] = []

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._redis_url:
            try:
                import redis.asyncio as aioredis

                self._redis = aioredis.from_url(self._redis_url, decode_responses=False)
                await self._redis.ping()
                self.redis_ok = True
            except Exception as exc:
                log.warning("Redis unavailable (%s); continuing with in-process cache only", exc)
                self._redis = None
                self.redis_ok = False
        self._flush_task = asyncio.create_task(self._flush_loop(), name="market-hub-flush")

    async def stop(self) -> None:
        if self._flush_task:
            self._flush_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._flush_task
        if self._redis is not None:
            with contextlib.suppress(Exception):
                await self._redis.aclose()

    def add_tick_listener(self, fn: Callable[[str, dict[str, Any]], None]) -> None:
        self._tick_listeners.append(fn)

    # ------------------------------------------------------------------ ingest
    async def on_tick(self, tick: Tick) -> None:
        if tick.exch_seg is None:
            return
        k = key_of(tick.exch_seg, tick.token)
        snap = tick.to_dict()
        snap["received_at_ms"] = int(time.time() * 1000)
        snap["source"] = "smartapi_ws"
        prev = self._latest.get(k)
        # A lower-mode tick must not erase richer fields from a higher-mode subscription
        # (can happen briefly during a mode change); keep richer fields but mark their mode.
        if prev and _mode_rank(prev.get("mode")) > _mode_rank(snap.get("mode")):
            merged = dict(prev)
            merged.update({f: snap[f] for f in ("ltp", "exchange_ts_ms", "received_at_ms")})
            snap = merged
        self._latest[k] = snap
        self.ticks_in += 1
        self._dirty.add(k)
        for fn in self._tick_listeners:
            try:
                fn(k, snap)
            except Exception:
                log.exception("tick listener failed")

    async def _flush_loop(self) -> None:
        """Coalesce updates: push at most ~4 updates/second per instrument to browsers & Redis."""
        while True:
            await asyncio.sleep(0.25)
            if not self._dirty:
                continue
            dirty, self._dirty = self._dirty, set()
            per_client: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for k in dirty:
                snap = self._latest.get(k)
                if snap is None:
                    continue
                for cid in self._key_clients.get(k, ()):
                    per_client[cid].append(snap)
            for cid, snaps in per_client.items():
                send = self._clients.get(cid)
                if send is None:
                    continue
                try:
                    await send({"type": "ticks", "data": snaps})
                except Exception:
                    self.unregister_client(cid)
            if self._redis is not None:
                try:
                    pipe = self._redis.pipeline()
                    for k in dirty:
                        if k in self._latest:
                            blob = orjson.dumps(self._latest[k])
                            pipe.set(f"tick:{k}", blob, ex=86400)
                            pipe.publish(f"ticks:{k}", blob)
                    await pipe.execute()
                    self.redis_ok = True
                except Exception as exc:
                    if self.redis_ok:
                        log.warning("Redis write failed: %s", exc)
                    self.redis_ok = False

    # ------------------------------------------------------------------ query
    def latest(self, exch_seg: str, token: str) -> dict[str, Any] | None:
        snap = self._latest.get(key_of(exch_seg, token))
        return self.with_freshness(snap) if snap else None

    def with_freshness(self, snap: dict[str, Any]) -> dict[str, Any]:
        age = int(time.time() * 1000) - int(snap.get("received_at_ms", 0))
        return {**snap, "age_ms": age, "stale": age > self.stale_seconds * 1000}

    def clear(self) -> None:
        """Called when the broker session ends: cached prices must not be shown as live."""
        self._latest.clear()

    # ------------------------------------------------------------------ browser clients
    def register_client(self, cid: str, send: ClientSend) -> None:
        self._clients[cid] = send

    def unregister_client(self, cid: str) -> None:
        self._clients.pop(cid, None)
        for k in self._client_keys.pop(cid, set()):
            self._key_clients[k].discard(cid)

    def set_client_keys(self, cid: str, keys: set[str]) -> None:
        old = self._client_keys.get(cid, set())
        for k in old - keys:
            self._key_clients[k].discard(cid)
        for k in keys - old:
            self._key_clients[k].add(cid)
        self._client_keys[cid] = set(keys)

    def snapshot(self) -> dict[str, Any]:
        return {
            "instruments_cached": len(self._latest),
            "browser_clients": len(self._clients),
            "ticks_in": self.ticks_in,
            "redis_configured": self._redis_url is not None,
            "redis_ok": self.redis_ok,
            "stale_seconds": self.stale_seconds,
        }


def _mode_rank(mode: Any) -> int:
    return {"LTP": 1, "QUOTE": 2, "SNAP_QUOTE": 3}.get(str(mode), 0)
