"""SmartAPI order-status WebSocket (wss://tns.angelone.in/smart-order-update).

Docs: header ``Authorization: Bearer <jwt>``; client sends "ping" periodically and expects "pong"
(every 10 s); JSON messages {user-id, status-code, order-status (AB00..AB11), error-message, orderData}.
HTTP 401 = invalid token, 403 = expired token, 429 = connection limit breached.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

import orjson
import websockets
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.config import Settings
from app.smartapi.credentials import ApiKeyHolder

log = logging.getLogger(__name__)


class OrderUpdateFeed:
    def __init__(
        self,
        settings: Settings,
        credentials: Callable[[], tuple[str, str, str] | None],
        on_update: Callable[[dict[str, Any]], Awaitable[None]],
        connect: Callable[..., Any] = websockets.connect,
        api_key: ApiKeyHolder | None = None,
    ) -> None:
        self._s = settings
        self._api_key = api_key or ApiKeyHolder.from_settings(settings)
        self._credentials = credentials
        self._on_update = on_update
        self._connect = connect
        self._task: asyncio.Task[None] | None = None
        self.state = "STOPPED"
        self.last_error: str | None = None
        self.last_message_at: float | None = None
        self.last_pong_at: float | None = None
        self.connected_at: float | None = None
        self.reconnect_count = 0
        self.recent: deque[dict[str, Any]] = deque(maxlen=50)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="smartapi-order-feed")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self.state = "STOPPED"
        self.connected_at = None

    async def _run(self) -> None:
        backoff = 2.0
        while True:
            creds = self._credentials()
            if creds is None:
                self.state = "STOPPED"
                await asyncio.sleep(2.0)
                continue
            client_code, jwt_token, feed_token = creds
            api_key = self._api_key.get() or ""
            headers = {
                "Authorization": f"Bearer {jwt_token}",
                "x-api-key": api_key,
                "x-client-code": client_code,
                "x-feed-token": feed_token,
            }
            self.state = "CONNECTING"
            try:
                async with self._connect(
                    self._s.smartapi_order_ws_url, additional_headers=headers, ping_interval=None, open_timeout=15
                ) as ws:
                    self.state = "CONNECTED"
                    self.connected_at = self.last_message_at = time.time()
                    self.last_error = None
                    backoff = 2.0
                    hb = asyncio.create_task(self._heartbeat(ws))
                    try:
                        async for message in ws:
                            self.last_message_at = time.time()
                            text = message.decode() if isinstance(message, bytes | bytearray) else message
                            if text.strip().lower() == "pong":
                                self.last_pong_at = self.last_message_at
                                continue
                            try:
                                msg = orjson.loads(text)
                            except orjson.JSONDecodeError:
                                continue
                            if isinstance(msg, dict):
                                self.recent.append(
                                    {
                                        "at": time.time(),
                                        "order_status": msg.get("order-status"),
                                        "status_code": msg.get("status-code"),
                                    }
                                )
                                await self._on_update(msg)
                    finally:
                        hb.cancel()
                        self.connected_at = None
            except InvalidStatus as exc:
                self.last_error = f"handshake rejected: HTTP {exc.response.status_code}"
                if exc.response.status_code in (401, 403):
                    self.state = "AUTH_FAILED"
                    await asyncio.sleep(15)
                    continue
                if exc.response.status_code == 429:
                    backoff = max(backoff, 30.0)
            except (ConnectionClosed, OSError, TimeoutError) as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.exception("order feed error")
            self.reconnect_count += 1
            self.state = "RECONNECTING"
            await asyncio.sleep(min(backoff, 60.0) * (0.8 + random.random() * 0.4))  # noqa: S311
            backoff = min(backoff * 2, 60.0)

    async def _heartbeat(self, ws: Any) -> None:
        """Send "ping" every min(10 s, WS_HEARTBEAT_SECONDS); force a reconnect once nothing at all
        arrived for max(ws_stale_seconds, 2 heartbeats + 5 s), i.e. never before two pings went unanswered."""
        interval = min(10.0, float(self._s.ws_heartbeat_seconds))
        limit = max(self._s.ws_stale_seconds, interval * 2 + 5)
        while True:
            await asyncio.sleep(interval)
            silent_for = time.time() - (self.last_message_at or 0)
            if silent_for > limit:
                log.warning("order feed silent for %.0fs; forcing reconnect", silent_for)
                await ws.close(code=4000, reason="liveness timeout")
                return
            await ws.send("ping")

    def is_stale(self, now: float | None = None) -> bool:
        if self.state != "CONNECTED" or self.last_message_at is None:
            return False
        return (now or time.time()) - self.last_message_at > self._s.ws_stale_seconds

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        return {
            "state": self.state,
            "url": self._s.smartapi_order_ws_url,
            "connected_for_s": round(now - self.connected_at, 1) if self.connected_at else None,
            "last_message_age_s": round(now - self.last_message_at, 1) if self.last_message_at else None,
            "last_pong_age_s": round(now - self.last_pong_at, 1) if self.last_pong_at else None,
            "stale": self.is_stale(now),
            "reconnect_count": self.reconnect_count,
            "last_error": self.last_error,
            "recent": list(self.recent)[-10:],
        }
