"""NIFTY options chain + option Greeks.

SmartAPI has no ready-made option-chain endpoint. The chain is constructed from:
1. instrument master NFO OPTIDX contracts (expiry, strike, lot size, tick size, tokens),
2. live WebSocket Snap Quote ticks (LTP, volume, OI, depth) via the subscription manager,
3. the Market Quote API (FULL) as an initial snapshot when no tick has arrived yet,
4. the optionGreek API for Delta/Gamma/Theta/Vega/IV.

Not available from SmartAPI and therefore reported as unavailable (never computed):
* change in OI (Snap Quote "OI change %" is documented as a garbage value),
* Greeks for strikes the optionGreek API does not return.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from app.config import Settings
from app.db.models import Instrument
from app.services.instruments import InstrumentService, format_expiry
from app.services.market_hub import MarketHub
from app.smartapi.constants import Route
from app.smartapi.errors import BrokerRejectedError, InputError
from app.smartapi.session import BrokerSessionManager

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")

SUPPORTED_UNDERLYINGS = {"NIFTY": ("NSE", "NIFTY"), "BANKNIFTY": ("NSE", "BANKNIFTY")}


def _num(v: Any) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def pick_atm(strikes: list[float], spot: float | None) -> float | None:
    if spot is None or not strikes:
        return None
    return min(strikes, key=lambda s: (abs(s - spot), s))


def moneyness(option_type: str, strike: float, spot: float | None) -> str | None:
    if spot is None:
        return None
    if strike == spot:
        return "ATM"
    if option_type == "CE":
        return "ITM" if strike < spot else "OTM"
    return "ITM" if strike > spot else "OTM"


class GreeksService:
    def __init__(self, settings: Settings, session: BrokerSessionManager) -> None:
        self._s = settings
        self._session = session
        self._cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}

    async def get(self, underlying: str, expiry: date, *, force: bool = False) -> dict[str, Any]:
        name = underlying.upper()
        exp = format_expiry(expiry)
        key = (name, exp)
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            hit = self._cache.get(key)
            if hit and not force and time.time() - hit[0] < self._s.greeks_cache_seconds:
                return hit[1]
            try:
                data = await self._session.call("POST", Route.OPTION_GREEK, body={"name": name, "expirydate": exp})
                error = None
            except BrokerRejectedError as exc:
                # e.g. no data for this expiry; reported to the UI, never filled in
                data, error = [], exc.to_dict()
            by_key: dict[str, dict[str, Any]] = {}
            for rec in data or []:
                strike = _num(rec.get("strikePrice"))
                opt = str(rec.get("optionType") or "").upper()
                if strike is None or opt not in ("CE", "PE"):
                    continue
                by_key[f"{strike:.2f}:{opt}"] = {
                    "delta": _num(rec.get("delta")),
                    "gamma": _num(rec.get("gamma")),
                    "theta": _num(rec.get("theta")),
                    "vega": _num(rec.get("vega")),
                    "iv": _num(rec.get("impliedVolatility")),
                    "trade_volume": _num(rec.get("tradeVolume")),
                }
            result = {
                "underlying": name,
                "expiry": exp,
                "fetched_at_ms": int(time.time() * 1000),
                "source": "smartapi_option_greek",
                "count": len(by_key),
                "greeks": by_key,
                "error": error,
            }
            self._cache[key] = (time.time(), result)
            return result


class OptionChainService:
    def __init__(
        self, settings: Settings, instruments: InstrumentService, hub: MarketHub, greeks: GreeksService
    ) -> None:
        self._s = settings
        self._instruments = instruments
        self._hub = hub
        self._greeks = greeks

    async def expiries(self, underlying: str) -> list[str]:
        self._check_underlying(underlying)
        return [d.isoformat() for d in await self._instruments.option_expiries(underlying)]

    def _check_underlying(self, underlying: str) -> tuple[str, str]:
        u = underlying.upper()
        if u not in SUPPORTED_UNDERLYINGS:
            raise InputError(f"underlying must be one of {sorted(SUPPORTED_UNDERLYINGS)}")
        return SUPPORTED_UNDERLYINGS[u]

    async def spot(self, underlying: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        exch, name = self._check_underlying(underlying)
        inst = await self._instruments.find_index(exch, name)
        if inst is None:
            return None, None
        return (
            {"exch_seg": inst.exch_seg, "token": inst.token, "symbol": inst.symbol},
            self._hub.latest(inst.exch_seg, inst.token),
        )

    async def chain(
        self, underlying: str, expiry: str | None, strikes_each_side: int | None = None, *, include_greeks: bool = True
    ) -> dict[str, Any]:
        self._check_underlying(underlying)
        expiries = await self._instruments.option_expiries(underlying)
        if not expiries:
            raise InputError(f"no active {underlying} option expiries in the instrument master")
        if expiry:
            try:
                exp = date.fromisoformat(expiry)
            except ValueError as exc:
                raise InputError("expiry must be YYYY-MM-DD") from exc
            if exp not in expiries:
                raise InputError(f"{expiry} is not an active {underlying} expiry in the instrument master")
        else:
            exp = expiries[0]
        n = strikes_each_side or self._s.option_chain_strikes_each_side
        n = max(1, min(n, 60))

        contracts = await self._instruments.option_contracts(underlying, exp)
        by_strike: dict[Decimal, dict[str, Instrument]] = {}
        for c in contracts:
            if c.strike is None or c.option_type not in ("CE", "PE"):
                continue
            by_strike.setdefault(Decimal(c.strike), {})[c.option_type] = c
        all_strikes = sorted(by_strike)
        spot_ref, spot_snap = await self.spot(underlying)
        spot_ltp = spot_snap.get("ltp") if spot_snap and not spot_snap.get("stale") else None
        spot_for_atm = spot_snap.get("ltp") if spot_snap else None  # stale spot still locates the window
        atm = pick_atm([float(s) for s in all_strikes], spot_for_atm)
        if atm is not None:
            centre = min(range(len(all_strikes)), key=lambda i: abs(float(all_strikes[i]) - atm))
        else:
            centre = len(all_strikes) // 2
        window = all_strikes[max(0, centre - n) : centre + n + 1]

        greeks: dict[str, Any] | None = None
        if include_greeks:
            try:
                greeks = await self._greeks.get(underlying, exp)
            except Exception as exc:  # surfaced, not hidden
                greeks = {"error": {"message": str(exc), "error": type(exc).__name__}, "greeks": {}}

        rows = []
        for strike in window:
            sf = float(strike)
            row: dict[str, Any] = {"strike": sf, "is_atm": atm is not None and sf == atm}
            for side in ("CE", "PE"):
                inst = by_strike[strike].get(side)
                if inst is None:
                    row[side.lower()] = None
                    continue
                g = (greeks or {}).get("greeks", {}).get(f"{sf:.2f}:{side}")
                row[side.lower()] = {
                    "token": inst.token,
                    "symbol": inst.symbol,
                    "exch_seg": inst.exch_seg,
                    "lot_size": inst.lot_size,
                    "tick_size": float(inst.tick_size) if inst.tick_size else None,
                    "moneyness": moneyness(side, sf, spot_for_atm),
                    "quote": self._hub.latest(inst.exch_seg, inst.token),
                    "greeks": g,
                    "oi_change": None,  # not provided by SmartAPI (see module docstring)
                }
            rows.append(row)

        return {
            "underlying": underlying.upper(),
            "expiry": exp.isoformat(),
            "expiry_code": format_expiry(exp),
            "expiries": [d.isoformat() for d in expiries],
            "spot": {"instrument": spot_ref, "quote": spot_snap, "ltp_live": spot_ltp},
            "atm_strike": atm,
            "strike_count_total": len(all_strikes),
            "strikes_each_side": n,
            "lot_size": contracts[0].lot_size if contracts else None,
            "rows": rows,
            "greeks_meta": None
            if greeks is None
            else {k: greeks.get(k) for k in ("fetched_at_ms", "source", "count", "error")},
            "unavailable_fields": {
                "oi_change": "Not provided by SmartAPI (Snap Quote OI-change field is documented as garbage).",
            },
            "generated_at": datetime.now(tz=IST).isoformat(),
        }

    @staticmethod
    def tokens_of(chain: dict[str, Any]) -> list[tuple[str, str]]:
        out = []
        for r in chain["rows"]:
            for side in ("ce", "pe"):
                if r.get(side):
                    out.append((r[side]["exch_seg"], r[side]["token"]))
        return out
