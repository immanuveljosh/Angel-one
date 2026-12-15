"""SmartAPI WebSocket 2.0 market feed connection (single connection per process).

Docs facts implemented:
* URL wss://smartapisocket.angelone.in/smart-stream with headers Authorization, x-api-key,
  x-client-code, x-feed-token. Auth failures: HTTP 401 + x-error-message header.
* Heartbeat: client sends text "ping" (at least every 30 s); server replies text "pong".
* Subscribe/unsubscribe JSON: {correlationID, action 1|0, params{mode, tokenList[{exchangeType, tokens}]}}.
* Error responses are JSON text: {correlationID, errorCode (E1001/E1002), errorMessage}.
* Failed subscription requests do not affect existing subscriptions.
* Max three concurrent connections per client code -> this engine uses exactly one.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import secrets
import string
import time
from collections import deque
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Any

import orjson
import websockets
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.config import Settings
from app.smartapi.constants import WS_TO_EXCH_SEG, WsAction, WsMode
from app.smartapi.credentials import ApiKeyHolder
from app.smartapi.subscriptions import Change, SubKey, SubscriptionManager, batch_changes
from app.smartapi.ws_decoder import PacketError, Tick, decode_packet

log = logging.getLogger(__name__)

CredentialsProvider = Callable[[], tuple[str, str, str] | None]  # (client_code, jwt, feed_token)
TickHandler = Callable[[Tick], Awaitable[None]]


class FeedState(StrEnum):
    STOPPED = "STOPPED"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    RECONNECTING = "RECONNECTING"
    AUTH_FAILED = "AUTH_FAILED"


def _correlation_id() -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(10))


class MarketFeed:
    def __init__(
        self,
        settings: Settings,
        subs: SubscriptionManager,
        credentials: CredentialsProvider,
        on_tick: TickHandler,
        on_auth_failure: Callable[[str], Awaitable[None]] | None = None,
        connect: Callable[..., Any] = websockets.connect,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        api_key: ApiKeyHolder | None = None,
    ) -> None:
        self._s = settings
        self._api_key = api_key or ApiKeyHolder.from_settings(settings)
        self._sleep = sleep
        self.subs = subs
        self._credentials = credentials
        self._on_tick = on_tick
        self._on_auth_failure = on_auth_failure
        self._connect = connect
        self._task: asyncio.Task[None] | None = None
        self._ws: Any = None
        self._send_lock = asyncio.Lock()
        self._pending_corr: dict[str, list[SubKey]] = {}
        # What this connection has actually been sent (reset on every connect): no duplicate requests.
        self._sent: dict[SubKey, WsMode] = {}
        self.duplicates_skipped = 0

        self.state = FeedState.STOPPED
        self.connected_at: float | None = None
        self.last_message_at: float | None = None
        self.last_pong_at: float | None = None
        self.reconnect_count = 0
        self.packets = 0
        self.decode_errors = 0
        self.last_error: str | None = None
        self.server_errors: deque[dict[str, Any]] = deque(maxlen=50)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="smartapi-market-feed")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self._close_ws()
        self.state = FeedState.STOPPED
        self.connected_at = None

    async def restart(self) -> None:
        await self.stop()
        self.start()

    async def _close_ws(self) -> None:
        ws, self._ws = self._ws, None
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()

    # ------------------------------------------------------------------ subscriptions
    async def apply(self, changes: list[Change]) -> None:
        """Send subscription diffs if connected; otherwise they are replayed on connect."""
        if not changes or self._ws is None or self.state != FeedState.CONNECTED:
            return
        for action, mode, tokens in batch_changes(changes):
            await self._send_request(
                WsAction.SUBSCRIBE if action == "subscribe" else WsAction.UNSUBSCRIBE, mode, tokens
            )

    async def _send_request(self, action: WsAction, mode: WsMode, tokens: dict[int, list[str]]) -> None:
        if self._ws is None:
            return
        flat = []
        for ex, ts in tokens.items():
            for tok in ts:
                key = SubKey(WS_TO_EXCH_SEG[ex], tok)
                sent = self._sent.get(key)
                if (action == WsAction.SUBSCRIBE and sent == mode) or (action == WsAction.UNSUBSCRIBE and sent != mode):
                    self.duplicates_skipped += 1  # already subscribed in this mode / not subscribed
                    continue
                flat.append((ex, tok))
        # keep individual messages modest in size
        for i in range(0, len(flat), 200):
            chunk = flat[i : i + 200]
            token_list: dict[int, list[str]] = {}
            for ex, t in chunk:
                token_list.setdefault(ex, []).append(t)
            corr = _correlation_id()
            payload = {
                "correlationID": corr,
                "action": int(action),
                "params": {
                    "mode": int(mode),
                    "tokenList": [{"exchangeType": ex, "tokens": ts} for ex, ts in token_list.items()],
                },
            }
            if action == WsAction.SUBSCRIBE:
                self._pending_corr[corr] = [SubKey(WS_TO_EXCH_SEG[ex], t) for ex, t in chunk]
            async with self._send_lock:
                await self._ws.send(orjson.dumps(payload).decode())
            for ex, tok in chunk:
                key = SubKey(WS_TO_EXCH_SEG[ex], tok)
                if action == WsAction.SUBSCRIBE:
                    self._sent[key] = mode
                else:
                    self._sent.pop(key, None)

    async def _resubscribe_all(self) -> None:
        for mode, tokens in sorted(self.subs.grouped().items()):
            await self._send_request(WsAction.SUBSCRIBE, mode, tokens)

    # ------------------------------------------------------------------ main loop
    async def _run(self) -> None:
        backoff = 1.0
        while True:
            creds = self._credentials()
            if creds is None:
                self.state = FeedState.STOPPED
                self.last_error = "no authenticated broker session"
                await self._sleep(2.0)
                continue
            client_code, jwt_token, feed_token = creds
            api_key = self._api_key.get() or ""
            headers = {
                "Authorization": f"Bearer {jwt_token}",
                "x-api-key": api_key,
                "x-client-code": client_code,
                "x-feed-token": feed_token,
            }
            self.state = FeedState.CONNECTING if self.reconnect_count == 0 else FeedState.RECONNECTING
            stable = False
            try:
                async with self._connect(
                    self._s.smartapi_ws_url,
                    additional_headers=headers,
                    ping_interval=None,
                    open_timeout=15,
                    close_timeout=5,
                    max_size=2**20,
                ) as ws:
                    self._ws = ws
                    self._sent = {}
                    self.state = FeedState.CONNECTED
                    self.connected_at = time.time()
                    self.last_message_at = time.time()
                    self.last_error = None
                    log.info("market feed connected")
                    await self._resubscribe_all()
                    stable = await self._pump(ws)
            except InvalidStatus as exc:
                status = exc.response.status_code
                reason = exc.response.headers.get("x-error-message", "") if exc.response.headers else ""
                self.last_error = f"handshake rejected: HTTP {status} {reason}".strip()
                log.warning("market feed %s", self.last_error)
                if status in (401, 403):
                    self.state = FeedState.AUTH_FAILED
                    if self._on_auth_failure:
                        await self._on_auth_failure(self.last_error)
                    await self._sleep(10)
                    continue
                if status == 429:  # connection limit breached
                    backoff = max(backoff, 30.0)
            except (ConnectionClosed, OSError, TimeoutError) as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.warning("market feed disconnected: %s", self.last_error)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # defensive: never let the feed task die silently
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.exception("market feed error")
            finally:
                self._ws = None
                self.connected_at = None
            if stable:
                backoff = 1.0
            self.reconnect_count += 1
            self.state = FeedState.RECONNECTING
            delay = min(backoff, float(self._s.ws_reconnect_max_backoff_seconds)) * (0.8 + random.random() * 0.4)  # noqa: S311
            await self._sleep(delay)
            backoff = min(backoff * 2, float(self._s.ws_reconnect_max_backoff_seconds))

    async def _pump(self, ws: Any) -> bool:
        """Read loop with heartbeat + liveness watchdog. Returns True if the session was stable (>60s)."""
        started = time.time()
        hb = asyncio.create_task(self._heartbeat(ws), name="smartapi-feed-heartbeat")
        try:
            async for message in ws:
                self.last_message_at = time.time()
                if isinstance(message, bytes | bytearray):
                    await self._handle_binary(bytes(message))
                else:
                    self._handle_text(message)
        finally:
            hb.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await hb
        return time.time() - started > 60

    async def _heartbeat(self, ws: Any) -> None:
        interval = float(self._s.ws_heartbeat_seconds)
        while True:
            await asyncio.sleep(interval)
            silent_for = time.time() - (self.last_message_at or 0)
            if silent_for > interval * 2 + 10:
                log.warning("market feed silent for %.0fs; forcing reconnect", silent_for)
                await ws.close(code=4000, reason="liveness timeout")
                return
            async with self._send_lock:
                await ws.send("ping")

    def _handle_text(self, text: str) -> None:
        if text.strip().lower() == "pong":
            self.last_pong_at = time.time()
            return
        try:
            msg = orjson.loads(text)
        except orjson.JSONDecodeError:
            self.server_errors.append({"at": time.time(), "raw": text[:200]})
            return
        if isinstance(msg, dict) and ("errorCode" in msg or "errorMessage" in msg):
            corr = str(msg.get("correlationID") or "")
            entry = {
                "at": time.time(),
                "correlation_id": corr,
                "code": msg.get("errorCode"),
                "message": msg.get("errorMessage"),
            }
            self.server_errors.append(entry)
            keys = self._pending_corr.pop(corr, [])
            if keys:
                self.subs.mark_failed(keys, f"{msg.get('errorCode')}: {msg.get('errorMessage')}")
            log.warning("market feed server error: %s", entry)

    async def _handle_binary(self, data: bytes) -> None:
        try:
            tick = decode_packet(data)
        except PacketError as exc:
            self.decode_errors += 1
            if self.decode_errors <= 20 or self.decode_errors % 1000 == 0:
                log.warning("dropping undecodable packet (%d bytes): %s", len(data), exc)
            return
        self.packets += 1
        await self._on_tick(tick)

    # ------------------------------------------------------------------ diagnostics
    def is_stale(self, now: float | None = None) -> bool:
        """Connected, but nothing (data or heartbeat pong) received for ws_stale_seconds."""
        if self.state != FeedState.CONNECTED or self.last_message_at is None:
            return False
        return (now or time.time()) - self.last_message_at > self._s.ws_stale_seconds

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        return {
            "state": self.state.value,
            "url": self._s.smartapi_ws_url,
            "connected_for_s": round(now - self.connected_at, 1) if self.connected_at else None,
            "last_message_age_s": round(now - self.last_message_at, 1) if self.last_message_at else None,
            "last_pong_age_s": round(now - self.last_pong_at, 1) if self.last_pong_at else None,
            "stale": self.is_stale(now),
            "stale_after_s": self._s.ws_stale_seconds,
            "reconnect_count": self.reconnect_count,
            "packets": self.packets,
            "decode_errors": self.decode_errors,
            "last_error": self.last_error,
            "subscriptions": self.subs.count(),
            "subscriptions_sent": len(self._sent),
            "duplicate_requests_skipped": self.duplicates_skipped,
            "subscription_limit": self._s.ws_max_subscriptions,
            "consumers": self.subs.consumers_snapshot(),
            "failed_subscriptions": [
                {"exch_seg": k.exch_seg, "token": k.token, "reason": r} for k, r in self.subs.failed.items()
            ],
            "server_errors": list(self.server_errors)[-10:],
        }
