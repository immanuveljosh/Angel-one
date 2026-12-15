"""Market quote service (REST /market/v1/quote) + dashboard index resolution.

Quote responses are normalised into the same field names used by WebSocket snapshots so the UI can
merge them; every record carries ``source`` so REST snapshots are never confused with live ticks.
Fields absent from a broker response stay ``None`` - nothing is computed or defaulted.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from datetime import time as dtime
from typing import Any
from zoneinfo import ZoneInfo

from app.services.instruments import InstrumentService, instrument_to_dict
from app.services.market_hub import MarketHub
from app.smartapi.constants import QUOTE_MAX_TOKENS_PER_REQUEST, QuoteMode, Route, WsMode
from app.smartapi.session import BrokerSessionManager
from app.smartapi.subscriptions import SubscriptionManager

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")

# Indices shown on the dashboard, resolved BY NAME from the instrument master (never by token).
DASHBOARD_INDICES: list[tuple[str, str]] = [("NSE", "NIFTY"), ("NSE", "BANKNIFTY")]
DASHBOARD_CONSUMER = "system:dashboard"


def _num(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _int(v: Any) -> int | None:
    f = _num(v)
    return int(f) if f is not None else None


def normalize_quote(rec: dict[str, Any], mode: QuoteMode) -> dict[str, Any]:
    depth = rec.get("depth") or {}

    def levels(side: str) -> list[dict[str, Any]]:
        out = []
        for lv in depth.get(side) or []:
            out.append(
                {"price": _num(lv.get("price")), "quantity": _int(lv.get("quantity")), "orders": _int(lv.get("orders"))}
            )
        return out

    snap: dict[str, Any] = {
        "exch_seg": str(rec.get("exchange") or "").upper() or None,
        "token": str(rec.get("symbolToken") or rec.get("symboltoken") or ""),
        "trading_symbol": rec.get("tradingSymbol") or rec.get("tradingsymbol"),
        "ltp": _num(rec.get("ltp")),
        "source": "smartapi_quote",
        "quote_mode": mode.value,
        "received_at_ms": int(time.time() * 1000),
    }
    if mode in (QuoteMode.OHLC, QuoteMode.FULL):
        snap.update(
            open=_num(rec.get("open")),
            high=_num(rec.get("high")),
            low=_num(rec.get("low")),
            close=_num(rec.get("close")),
        )
    if mode == QuoteMode.FULL:
        snap.update(
            last_traded_qty=_int(rec.get("lastTradeQty")),
            exch_feed_time=rec.get("exchFeedTime"),
            exch_trade_time=rec.get("exchTradeTime"),
            net_change=_num(rec.get("netChange")),
            percent_change=_num(rec.get("percentChange")),
            avg_price=_num(rec.get("avgPrice")),
            volume=_int(rec.get("tradeVolume")),
            open_interest=_int(rec.get("opnInterest")),
            upper_circuit=_num(rec.get("upperCircuit")),
            lower_circuit=_num(rec.get("lowerCircuit")),
            total_buy_qty=_num(rec.get("totBuyQuan")),
            total_sell_qty=_num(rec.get("totSellQuan")),
            week52_high=_num(rec.get("52WeekHigh")),
            week52_low=_num(rec.get("52WeekLow")),
            bids=levels("buy"),
            asks=levels("sell"),
        )
    return snap


def market_session_status(now: datetime | None = None) -> dict[str, Any]:
    """NSE regular session by schedule (09:15-15:30 IST, Mon-Fri).
    Exchange holidays and special sessions are NOT known to SmartAPI-based logic; labelled as such."""
    now = (now or datetime.now(tz=IST)).astimezone(IST)
    open_t, close_t = dtime(9, 15), dtime(15, 30)
    weekday = now.weekday() < 5
    if not weekday:
        phase = "CLOSED_WEEKEND"
    elif now.time() < dtime(9, 0):
        phase = "PRE_OPEN_PENDING"
    elif now.time() < open_t:
        phase = "PRE_OPEN"
    elif now.time() <= close_t:
        phase = "OPEN"
    else:
        phase = "CLOSED"
    return {
        "phase": phase,
        "basis": "schedule",
        "note": "Based on NSE regular hours; exchange holidays are not accounted for.",
        "now_ist": now.isoformat(),
    }


class MarketDataService:
    def __init__(
        self, session: BrokerSessionManager, instruments: InstrumentService, hub: MarketHub, subs: SubscriptionManager
    ) -> None:
        self._session = session
        self._instruments = instruments
        self._hub = hub
        self._subs = subs
        self._quote_cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}

    async def quote(
        self, items: list[tuple[str, str]], mode: QuoteMode = QuoteMode.FULL, cache_seconds: float = 0.0
    ) -> dict[str, Any]:
        """Fetch quotes for (exch_seg, token) pairs, batching 50 tokens per request."""
        now = time.time()
        result: list[dict[str, Any]] = []
        unfetched: list[dict[str, Any]] = []
        need: list[tuple[str, str]] = []
        for exch, tok in dict.fromkeys((e.upper(), str(t)) for e, t in items):
            hit = self._quote_cache.get((exch, tok, mode.value))
            if hit and cache_seconds > 0 and now - hit[0] < cache_seconds:
                result.append(hit[1])
            else:
                need.append((exch, tok))
        for i in range(0, len(need), QUOTE_MAX_TOKENS_PER_REQUEST):
            batch = need[i : i + QUOTE_MAX_TOKENS_PER_REQUEST]
            exchange_tokens: dict[str, list[str]] = {}
            for exch, tok in batch:
                exchange_tokens.setdefault(exch, []).append(tok)
            data = await self._session.call(
                "POST", Route.QUOTE, body={"mode": mode.value, "exchangeTokens": exchange_tokens}
            )
            data = data or {}
            for rec in data.get("fetched") or []:
                snap = normalize_quote(rec, mode)
                self._quote_cache[(snap["exch_seg"] or "", snap["token"], mode.value)] = (time.time(), snap)
                result.append(snap)
            unfetched.extend(data.get("unfetched") or [])
        return {"fetched": result, "unfetched": unfetched}

    async def dashboard_instruments(self) -> list[dict[str, Any]]:
        out = []
        for exch, name in DASHBOARD_INDICES:
            inst = await self._instruments.find_index(exch, name)
            out.append({"key": f"{exch}:{name}", "instrument": instrument_to_dict(inst) if inst else None})
        return out

    async def ensure_dashboard_subscriptions(self) -> list[Any]:
        items: dict[tuple[str, str], WsMode] = {}
        for exch, name in DASHBOARD_INDICES:
            inst = await self._instruments.find_index(exch, name)
            if inst is not None:
                items[(inst.exch_seg, inst.token)] = WsMode.QUOTE
            else:
                log.warning("dashboard index %s/%s not found in instrument master", exch, name)
        return self._subs.set_consumer(DASHBOARD_CONSUMER, items)

    async def dashboard(self) -> dict[str, Any]:
        rows = []
        for entry in await self.dashboard_instruments():
            inst = entry["instrument"]
            snap = self._hub.latest(inst["exch_seg"], inst["token"]) if inst else None
            rows.append({**entry, "quote": snap})
        return {"indices": rows, "market": market_session_status()}
