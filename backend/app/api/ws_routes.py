"""Browser WebSocket gateway: normalised JSON ticks (never raw Angel One binary packets)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from typing import Any

import orjson
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import and_, or_, select

from app.container import Container
from app.db.models import Instrument
from app.security.auth import ws_tickets
from app.services.market_hub import key_of
from app.smartapi.constants import EXCH_SEG_TO_WS, WsMode
from app.smartapi.subscriptions import SubscriptionLimitError

router = APIRouter()
log = logging.getLogger(__name__)
MAX_ITEMS_PER_CLIENT = 400
GROUPS = {"dashboard", "chain", "watchlist", "depth", "chart", "positions"}


@router.websocket("/ws/market")
async def market_ws(ws: WebSocket) -> None:
    c: Container = ws.app.state.container
    origin = ws.headers.get("origin")
    if origin and origin not in c.settings.cors_origins:
        await ws.close(code=4403, reason="origin not allowed")
        return
    user = ws_tickets.redeem(ws.query_params.get("ticket"))
    if user is None:
        await ws.close(code=4401, reason="invalid or expired ticket")
        return
    await ws.accept()
    cid = secrets.token_hex(8)
    send_lock = asyncio.Lock()
    groups: dict[str, set[str]] = {}

    async def send(msg: dict[str, Any]) -> None:
        async with send_lock:
            await ws.send_text(orjson.dumps(msg).decode())

    c.hub.register_client(cid, send)

    async def status_loop() -> None:
        while True:
            fs = c.feed.snapshot()
            await send(
                {
                    "type": "status",
                    "broker_state": c.session.state.value,
                    "feed_state": fs["state"],
                    "feed_last_message_age_s": fs["last_message_age_s"],
                    "subscriptions": fs["subscriptions"],
                    "stale_seconds": c.settings.tick_stale_seconds,
                }
            )
            await asyncio.sleep(5)

    status_task = asyncio.create_task(status_loop())
    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = orjson.loads(raw)
            except orjson.JSONDecodeError:
                await send({"type": "error", "message": "invalid JSON"})
                continue
            if msg.get("type") == "subscribe":
                await _handle_subscribe(c, cid, msg, groups, send)
            elif msg.get("type") == "ping":
                await send({"type": "pong"})
            else:
                await send({"type": "error", "message": "unknown message type"})
    except WebSocketDisconnect:
        pass
    except Exception:
        log.exception("browser websocket error")
    finally:
        status_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await status_task
        c.hub.unregister_client(cid)
        for g in list(groups):
            with contextlib.suppress(Exception):
                await c.apply_changes(c.subs.remove_consumer(f"browser:{cid}:{g}"))


async def _handle_subscribe(
    c: Container, cid: str, msg: dict[str, Any], groups: dict[str, set[str]], send: Any
) -> None:
    group = str(msg.get("group") or "")
    if group not in GROUPS:
        await send({"type": "error", "message": f"group must be one of {sorted(GROUPS)}"})
        return
    raw_items = msg.get("items") or []
    wanted: dict[tuple[str, str], WsMode] = {}
    for it in raw_items:
        try:
            exch = str(it["exch_seg"]).upper()
            tok = str(it["token"])
            mode = WsMode[str(it.get("mode", "LTP")).upper()]
        except (KeyError, TypeError):
            await send({"type": "error", "message": "items need exch_seg, token and mode (LTP|QUOTE|SNAP_QUOTE)"})
            return
        if exch not in EXCH_SEG_TO_WS:
            continue
        wanted[(exch, tok)] = max(mode, wanted.get((exch, tok), WsMode.LTP))
    total = sum(len(v) for g, v in groups.items() if g != group) + len(wanted)
    if total > MAX_ITEMS_PER_CLIENT:
        await send({"type": "error", "message": f"too many instruments for one client (max {MAX_ITEMS_PER_CLIENT})"})
        return
    # Only instruments present in the active instrument master may be subscribed.
    if wanted:
        async with c.db() as db:
            conds = [and_(Instrument.exch_seg == e, Instrument.token == t) for e, t in wanted]
            found: set[tuple[str, str]] = set()
            for i in range(0, len(conds), 200):
                rows = (
                    await db.execute(
                        select(Instrument.exch_seg, Instrument.token).where(
                            Instrument.active.is_(True), or_(*conds[i : i + 200])
                        )
                    )
                ).all()
                found |= {(r.exch_seg, r.token) for r in rows}
        unknown = [f"{e}:{t}" for e, t in wanted if (e, t) not in found]
        wanted = {k: v for k, v in wanted.items() if k in found}
        if unknown:
            await send({"type": "error", "message": "unknown instruments ignored", "items": unknown[:20]})
    try:
        changes = c.subs.set_consumer(f"browser:{cid}:{group}", wanted)
    except SubscriptionLimitError as exc:
        await send({"type": "error", "message": str(exc)})
        return
    groups[group] = {key_of(e, t) for e, t in wanted}
    c.hub.set_client_keys(cid, set().union(*groups.values()) if groups else set())
    await c.apply_changes(changes)
    snaps = [s for (e, t) in wanted if (s := c.hub.latest(e, t)) is not None]
    await send({"type": "subscribed", "group": group, "count": len(wanted)})
    if snaps:
        await send({"type": "ticks", "data": snaps})
