"""Instruments, market data, historical candles, options chain and watchlist."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from app.api.deps import get_container
from app.container import Container
from app.db.models import WatchlistItem
from app.security.auth import current_user
from app.services.instruments import instrument_to_dict
from app.smartapi.constants import CandleInterval, QuoteMode, Route
from app.smartapi.errors import InputError

router = APIRouter(prefix="/api", tags=["market-data"])


# ------------------------------------------------------------------ instruments
@router.get("/instruments/status")
async def instruments_status(c: Container = Depends(get_container), _u: str = Depends(current_user)) -> dict[str, Any]:
    info = await c.instruments.version_info()
    return info | {
        "history": await c.instruments.history(10),
        "last_sync_error": c.instrument_sync_error,
        "rejection_samples": c.instruments.last_rejections[:20],
    }


@router.post("/instruments/refresh")
async def instruments_refresh(
    force: bool = False, c: Container = Depends(get_container), _u: str = Depends(current_user)
) -> dict[str, Any]:
    result = await c.instruments.sync(force=force)
    if c.session.is_authenticated:
        await c.apply_changes(await c.market.ensure_dashboard_subscriptions())
    return result


@router.get("/instruments/search")
async def instruments_search(
    q: str = Query(min_length=2, max_length=40),
    exch_seg: str | None = None,
    instrument_type: str | None = None,
    limit: int = Query(30, ge=1, le=100),
    c: Container = Depends(get_container),
    _u: str = Depends(current_user),
) -> list[dict[str, Any]]:
    return [
        instrument_to_dict(i)
        for i in await c.instruments.search(q, exch_seg=exch_seg, instrument_type=instrument_type, limit=limit)
    ]


@router.get("/instruments/{exch_seg}/{token}")
async def instrument_get(
    exch_seg: str, token: str, c: Container = Depends(get_container), _u: str = Depends(current_user)
) -> dict[str, Any]:
    inst = await c.instruments.get(exch_seg, token)
    if inst is None:
        raise HTTPException(404, "instrument not found in instrument master")
    return instrument_to_dict(inst)


class SearchScripBody(BaseModel):
    exchange: str = Field(min_length=2, max_length=8)
    searchscrip: str = Field(min_length=1, max_length=40)


@router.post("/instruments/search-broker")
async def search_scrip(
    body: SearchScripBody, c: Container = Depends(get_container), _u: str = Depends(current_user)
) -> dict[str, Any]:
    """SmartAPI Search Scrip (one scrip per request, 1 req/s)."""
    data = await c.session.call(
        "POST", Route.SEARCH_SCRIP, body={"exchange": body.exchange.upper(), "searchscrip": body.searchscrip}
    )
    return {"results": data or [], "source": "smartapi_search_scrip"}


# ------------------------------------------------------------------ market
@router.get("/market/dashboard")
async def dashboard(c: Container = Depends(get_container), _u: str = Depends(current_user)) -> dict[str, Any]:
    return await c.market.dashboard() | {
        "feed": {"state": c.feed.state.value, "last_message_age_s": c.feed.snapshot()["last_message_age_s"]}
    }


class QuoteBody(BaseModel):
    mode: QuoteMode = QuoteMode.FULL
    items: list[tuple[str, str]] = Field(min_length=1, max_length=250)


@router.post("/market/quote")
async def quote(
    body: QuoteBody, c: Container = Depends(get_container), _u: str = Depends(current_user)
) -> dict[str, Any]:
    return await c.market.quote(body.items, body.mode, cache_seconds=2.0)


@router.get("/market/snapshot/{exch_seg}/{token}")
async def snapshot(
    exch_seg: str, token: str, c: Container = Depends(get_container), _u: str = Depends(current_user)
) -> dict[str, Any]:
    return {"quote": c.hub.latest(exch_seg, token)}


# ------------------------------------------------------------------ historical
@router.get("/historical/candles")
async def candles(
    exchange: str,
    token: str,
    interval: CandleInterval,
    from_: datetime = Query(alias="from"),
    to: datetime = Query(),
    force: bool = False,
    c: Container = Depends(get_container),
    _u: str = Depends(current_user),
) -> dict[str, Any]:
    return await c.historical.candles(exchange, token, interval.value, from_, to, force=force)


@router.get("/historical/intervals")
async def intervals(_u: str = Depends(current_user)) -> dict[str, Any]:
    from app.smartapi.constants import INTERVAL_MAX_DAYS, INTERVAL_SECONDS

    return {
        "intervals": [
            {"value": i.value, "seconds": INTERVAL_SECONDS[i], "max_days_per_request": d}
            for i, d in INTERVAL_MAX_DAYS.items()
        ]
    }


# ------------------------------------------------------------------ options
@router.get("/options/expiries")
async def expiries(
    underlying: str = "NIFTY", c: Container = Depends(get_container), _u: str = Depends(current_user)
) -> dict[str, Any]:
    return {"underlying": underlying.upper(), "expiries": await c.options.expiries(underlying)}


@router.get("/options/chain")
async def chain(
    underlying: str = "NIFTY",
    expiry: str | None = None,
    strikes: int | None = Query(None, ge=1, le=60),
    greeks: bool = True,
    seed_quotes: bool = True,
    c: Container = Depends(get_container),
    _u: str = Depends(current_user),
) -> dict[str, Any]:
    result = await c.options.chain(underlying, expiry, strikes, include_greeks=greeks and c.session.is_authenticated)
    if seed_quotes and c.session.is_authenticated:
        missing = [
            (r[s]["exch_seg"], r[s]["token"])
            for r in result["rows"]
            for s in ("ce", "pe")
            if r.get(s) and r[s]["quote"] is None
        ]
        if missing:
            try:
                q = await c.market.quote(missing, QuoteMode.FULL, cache_seconds=15.0)
                by_tok = {x["token"]: x for x in q["fetched"]}
                for r in result["rows"]:
                    for s in ("ce", "pe"):
                        if r.get(s) and r[s]["quote"] is None and r[s]["token"] in by_tok:
                            r[s]["quote"] = by_tok[r[s]["token"]]
                result["seeded_from_quote_api"] = len(by_tok)
            except Exception as exc:  # surfaced to the UI, never hidden
                result["seed_error"] = str(exc)
    return result


@router.get("/options/greeks")
async def option_greeks(
    underlying: str = "NIFTY",
    expiry: str = Query(...),
    force: bool = False,
    c: Container = Depends(get_container),
    _u: str = Depends(current_user),
) -> dict[str, Any]:
    from datetime import date

    try:
        exp = date.fromisoformat(expiry)
    except ValueError as exc:
        raise InputError("expiry must be YYYY-MM-DD") from exc
    return await c.greeks.get(underlying, exp, force=force)


# ------------------------------------------------------------------ watchlist (persisted)
class WatchAdd(BaseModel):
    exch_seg: str
    token: str


@router.get("/watchlist")
async def watchlist(c: Container = Depends(get_container), _u: str = Depends(current_user)) -> list[dict[str, Any]]:
    async with c.db() as db:
        rows = (
            (await db.execute(select(WatchlistItem).order_by(WatchlistItem.position, WatchlistItem.id))).scalars().all()
        )
    out = []
    for r in rows:
        inst = await c.instruments.get(r.exch_seg, r.token)
        out.append(
            {
                "id": r.id,
                "exch_seg": r.exch_seg,
                "token": r.token,
                "symbol": r.symbol,
                "instrument": instrument_to_dict(inst) if inst else None,
                "quote": c.hub.latest(r.exch_seg, r.token),
            }
        )
    return out


@router.post("/watchlist")
async def watchlist_add(
    body: WatchAdd, c: Container = Depends(get_container), _u: str = Depends(current_user)
) -> dict[str, Any]:
    inst = await c.instruments.get(body.exch_seg, body.token)
    if inst is None or not inst.active:
        raise InputError("instrument not found in the active instrument master")
    async with c.db() as db:
        exists = (
            await db.execute(
                select(WatchlistItem).where(WatchlistItem.exch_seg == inst.exch_seg, WatchlistItem.token == inst.token)
            )
        ).scalar_one_or_none()
        if exists:
            return {"id": exists.id, "duplicate": True}
        count = (await db.execute(select(func.count()).select_from(WatchlistItem))).scalar_one()
        if count >= 200:
            raise InputError("watchlist is limited to 200 instruments")
        item = WatchlistItem(exch_seg=inst.exch_seg, token=inst.token, symbol=inst.symbol, position=count)
        db.add(item)
        await db.commit()
        return {"id": item.id, "duplicate": False}


@router.delete("/watchlist/{item_id}")
async def watchlist_remove(
    item_id: int, c: Container = Depends(get_container), _u: str = Depends(current_user)
) -> dict[str, bool]:
    async with c.db() as db:
        res = await db.execute(delete(WatchlistItem).where(WatchlistItem.id == item_id))
        await db.commit()
    return {"deleted": bool(res.rowcount)}  # type: ignore[attr-defined]
