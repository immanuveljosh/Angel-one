"""Stand-alone SmartAPI WebSocket V2 connectivity probe (used by "Test connection").

Opens a SEPARATE connection to the smart-stream endpoint with the documented auth headers, sends the
documented text heartbeat ("ping") and waits for the broker's "pong". Success is reported only if
the handshake is accepted AND a pong is received - REST authentication alone never implies it.
No instrument is subscribed. The connection is closed immediately afterwards (Angel One allows 3
concurrent connections per session; the probe uses one for a few seconds).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

import websockets
from websockets.exceptions import ConnectionClosed, InvalidStatus


async def probe_market_ws(
    url: str,
    *,
    api_key: str,
    client_code: str,
    jwt_token: str,
    feed_token: str,
    timeout_s: float = 10.0,
    connect: Callable[..., Any] = websockets.connect,
) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {jwt_token}",
        "x-api-key": api_key,
        "x-client-code": client_code,
        "x-feed-token": feed_token,
    }
    started = time.perf_counter()
    result: dict[str, Any] = {"url": url, "handshake": False, "heartbeat": False, "ok": False}
    try:
        async with connect(
            url, additional_headers=headers, ping_interval=None, open_timeout=timeout_s, close_timeout=3
        ) as ws:
            result["handshake"] = True
            result["handshake_ms"] = round((time.perf_counter() - started) * 1000, 1)
            sent = time.perf_counter()
            await ws.send("ping")
            deadline = sent + timeout_s
            while True:
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    raise TimeoutError("no pong received")
                msg = await asyncio.wait_for(ws.recv(), remaining)
                text = msg.decode(errors="replace") if isinstance(msg, bytes | bytearray) else str(msg)
                if text.strip().lower() == "pong":
                    result["heartbeat"] = True
                    result["pong_ms"] = round((time.perf_counter() - sent) * 1000, 1)
                    break
                # Any other text frame is a broker error message (e.g. auth/limit errors as JSON).
                result.setdefault("server_messages", []).append(text[:300])
            result["ok"] = True
    except InvalidStatus as exc:
        status = exc.response.status_code
        reason = exc.response.headers.get("x-error-message", "") if exc.response.headers else ""
        result["http_status"] = status
        meaning = {401: "invalid token / credentials", 403: "token expired or access denied", 429: "connection limit"}
        result["error"] = f"handshake rejected: HTTP {status} {reason or meaning.get(status, '')}".strip()
    except TimeoutError as exc:
        result["error"] = f"timeout: {exc or 'no response'}"
    except ConnectionClosed as exc:
        result["error"] = f"connection closed by server (code {exc.rcvd.code if exc.rcvd else 'n/a'})"
    except OSError as exc:
        result["error"] = f"network error: {type(exc).__name__}: {exc}"
    result["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return result
