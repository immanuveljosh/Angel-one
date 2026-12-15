"""Historical candle engine (getCandleData).

* Only documented interval constants are accepted; ranges are split by the documented
  "max days in one request" per interval.
* Candles are validated (timestamp parses with offset, OHLC numeric and consistent), de-duplicated
  by timestamp, and cached in the ``candles`` table with a unique constraint.
* Fully-past ranges already fetched are served from cache (tracked by candle_coverage); any range
  touching today is always refreshed from the broker. No candle is ever synthesised.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Candle, CandleCoverage
from app.smartapi.constants import HISTORICAL_EXCHANGES, INTERVAL_MAX_DAYS, CandleInterval, Route
from app.smartapi.errors import InputError
from app.smartapi.session import BrokerSessionManager

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
FMT = "%Y-%m-%d %H:%M"  # docs: fromdate/todate format "yyyy-MM-dd hh:mm"
MAX_TOTAL_DAYS = 2000


def split_range(start: datetime, end: datetime, interval: CandleInterval) -> list[tuple[datetime, datetime]]:
    max_days = INTERVAL_MAX_DAYS[interval]
    chunks: list[tuple[datetime, datetime]] = []
    cur = start
    while cur < end:
        nxt = min(cur + timedelta(days=max_days), end)
        chunks.append((cur, nxt))
        # next chunk starts one minute after this one ends (inclusive API ranges)
        cur = nxt + timedelta(minutes=1)
    return chunks


def validate_candle(row: Any) -> dict[str, Any] | None:
    """Return a normalised candle or None if the record is malformed."""
    if not isinstance(row, list | tuple) or len(row) < 6:
        return None
    try:
        ts = datetime.fromisoformat(str(row[0]))
        o, h, low, c = (Decimal(str(x)) for x in row[1:5])
        v = int(Decimal(str(row[5])))
    except (ValueError, ArithmeticError):
        return None
    if ts.tzinfo is None:
        return None
    if min(o, h, low, c) < 0 or h < max(o, c, low) or low > min(o, c, h) or v < 0:
        return None
    return {"ts": ts.astimezone(IST), "open": o, "high": h, "low": low, "close": c, "volume": v}


class HistoricalService:
    def __init__(self, session: BrokerSessionManager, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._session = session
        self._db = sessionmaker
        self.rejected_last: int = 0

    def validate_request(
        self, exchange: str, token: str, interval: str, start: datetime, end: datetime, now: datetime | None = None
    ) -> tuple[str, CandleInterval, datetime, datetime]:
        now = now or datetime.now(tz=IST)
        exchange = exchange.upper()
        if exchange not in HISTORICAL_EXCHANGES:
            raise InputError(f"exchange must be one of {HISTORICAL_EXCHANGES}")
        if not token or not token.strip():
            raise InputError("symbol token is required")
        try:
            iv = CandleInterval(interval)
        except ValueError as exc:
            raise InputError(f"interval must be one of {[i.value for i in CandleInterval]}") from exc
        start = start if start.tzinfo else start.replace(tzinfo=IST)
        end = end if end.tzinfo else end.replace(tzinfo=IST)
        start, end = start.astimezone(IST), min(end.astimezone(IST), now)
        if start >= end:
            raise InputError("from date must be before to date (and not in the future)")
        if (end - start).days > MAX_TOTAL_DAYS:
            raise InputError(f"date range may not exceed {MAX_TOTAL_DAYS} days")
        return exchange, iv, start.replace(second=0, microsecond=0), end.replace(second=0, microsecond=0)

    async def candles(
        self, exchange: str, token: str, interval: str, start: datetime, end: datetime, *, force: bool = False
    ) -> dict[str, Any]:
        exchange, iv, start, end = self.validate_request(exchange, token, interval, start, end)
        today_start = datetime.combine(datetime.now(tz=IST).date(), datetime.min.time(), tzinfo=IST)
        fetched_chunks = 0
        rejected = 0
        covered = await self._covered(exchange, token, iv, start, end) if not force else False
        if not covered:
            for a, b in split_range(start, end, iv):
                data = await self._session.call(
                    "POST",
                    Route.CANDLES,
                    body={
                        "exchange": exchange,
                        "symboltoken": token,
                        "interval": iv.value,
                        "fromdate": a.strftime(FMT),
                        "todate": b.strftime(FMT),
                    },
                )
                rows = data or []
                good = []
                for r in rows:
                    c = validate_candle(r)
                    if c is None:
                        rejected += 1
                    else:
                        good.append(c)
                await self._upsert(exchange, token, iv, good)
                fetched_chunks += 1
                if b < today_start:
                    await self._mark_covered(exchange, token, iv, a, b)
        self.rejected_last = rejected
        async with self._db() as db:
            rows = (
                (
                    await db.execute(
                        select(Candle)
                        .where(
                            and_(
                                Candle.exchange == exchange,
                                Candle.token == token,
                                Candle.interval == iv.value,
                                Candle.ts >= start,
                                Candle.ts <= end,
                            )
                        )
                        .order_by(Candle.ts)
                    )
                )
                .scalars()
                .all()
            )
        candles = []
        last_epoch = None
        for row in rows:
            ts = row.ts if row.ts.tzinfo else row.ts.replace(tzinfo=IST)
            epoch = int(ts.timestamp())
            if epoch == last_epoch:
                continue  # defensive de-duplication
            last_epoch = epoch
            candles.append(
                {
                    "time": epoch,
                    "ts_ist": ts.astimezone(IST).isoformat(),
                    "open": float(row.open),
                    "high": float(row.high),
                    "low": float(row.low),
                    "close": float(row.close),
                    "volume": row.volume,
                }
            )
        return {
            "exchange": exchange,
            "token": token,
            "interval": iv.value,
            "from": start.isoformat(),
            "to": end.isoformat(),
            "source": "smartapi_historical",
            "served_from_cache": covered,
            "broker_requests": fetched_chunks,
            "rejected_records": rejected,
            "candles": candles,
        }

    async def _upsert(self, exchange: str, token: str, iv: CandleInterval, good: list[dict[str, Any]]) -> None:
        if not good:
            return
        dedup = {c["ts"]: c for c in good}
        rows = [{"exchange": exchange, "token": token, "interval": iv.value, **c} for c in dedup.values()]
        async with self._db() as db:
            dialect = db.bind.dialect.name if db.bind else "sqlite"
            ins = pg_insert(Candle) if dialect == "postgresql" else sqlite_insert(Candle)
            for i in range(0, len(rows), 500):
                stmt = ins.values(rows[i : i + 500])
                stmt = stmt.on_conflict_do_update(
                    index_elements=["exchange", "token", "interval", "ts"],
                    set_={k: getattr(stmt.excluded, k) for k in ("open", "high", "low", "close", "volume")},
                )
                await db.execute(stmt)
            await db.commit()

    async def _covered(self, exchange: str, token: str, iv: CandleInterval, start: datetime, end: datetime) -> bool:
        async with self._db() as db:
            rows = (
                (
                    await db.execute(
                        select(CandleCoverage).where(
                            and_(
                                CandleCoverage.exchange == exchange,
                                CandleCoverage.token == token,
                                CandleCoverage.interval == iv.value,
                            )
                        )
                    )
                )
                .scalars()
                .all()
            )
        ranges = sorted(
            (
                r.from_ts if r.from_ts.tzinfo else r.from_ts.replace(tzinfo=IST),
                r.to_ts if r.to_ts.tzinfo else r.to_ts.replace(tzinfo=IST),
            )
            for r in rows
        )
        cursor = start
        for a, b in ranges:
            if a > cursor + timedelta(minutes=1):
                break
            if b > cursor:
                cursor = b
            if cursor >= end:
                return True
        return cursor >= end

    async def _mark_covered(self, exchange: str, token: str, iv: CandleInterval, a: datetime, b: datetime) -> None:
        async with self._db() as db:
            db.add(CandleCoverage(exchange=exchange, token=token, interval=iv.value, from_ts=a, to_ts=b))
            await db.commit()
