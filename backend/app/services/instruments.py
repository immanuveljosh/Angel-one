"""Instrument master engine.

* Downloads the official OpenAPIScripMaster.json (URL from settings).
* Validates every record; rejected records are counted, never silently coerced.
* Strike / tick size are converted from master scale (x100, CDS x10^7) into real price units.
* Upserts by (exch_seg, token); instruments missing from a new file are deactivated, not deleted,
  and every run is recorded in instrument_master_versions (history of metadata versions).
* Expiry dates, strikes, lot sizes and tokens are ALWAYS read from this data - never hardcoded.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import orjson
from sqlalchemy import and_, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import Instrument, InstrumentMasterVersion
from app.smartapi.constants import MASTER_DEFAULT_PRICE_DIVISOR, MASTER_PRICE_DIVISOR

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")

_MONTHS = {
    m: i
    for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], start=1)
}


def parse_master_expiry(value: str) -> date | None:
    """Master expiry format is DDMMMYYYY (e.g. 29DEC2026). Empty -> None. Invalid -> ValueError."""
    v = (value or "").strip().upper()
    if not v:
        return None
    if len(v) != 9 or not v[:2].isdigit() or v[2:5] not in _MONTHS or not v[5:].isdigit():
        raise ValueError(f"unrecognised expiry format: {value!r}")
    return date(int(v[5:]), _MONTHS[v[2:5]], int(v[:2]))


def format_expiry(d: date) -> str:
    """Inverse of parse_master_expiry; also the format the optionGreek API expects (25JAN2024)."""
    return f"{d.day:02d}{list(_MONTHS)[d.month - 1]}{d.year}"


@dataclass(frozen=True, slots=True)
class ParsedInstrument:
    exch_seg: str
    token: str
    symbol: str
    name: str
    expiry: date | None
    strike: Decimal | None
    tick_size: Decimal | None
    lot_size: int
    instrument_type: str
    option_type: str | None
    freeze_qty: int | None
    raw_strike: str | None
    raw_tick_size: str | None

    def compare_key(self) -> tuple[Any, ...]:
        return (
            self.symbol,
            self.name,
            self.expiry,
            self.strike,
            self.tick_size,
            self.lot_size,
            self.instrument_type,
            self.option_type,
            self.freeze_qty,
        )


def _scaled(raw: str | None, exch_seg: str) -> Decimal | None:
    if raw is None or str(raw).strip() == "":
        return None
    try:
        val = Decimal(str(raw).strip())
    except InvalidOperation as exc:
        raise ValueError(f"non-numeric value {raw!r}") from exc
    if val < 0:  # master uses -1 for "not applicable"
        return None
    divisor = MASTER_PRICE_DIVISOR.get(exch_seg, MASTER_DEFAULT_PRICE_DIVISOR)
    return (val / Decimal(divisor)).normalize()


def parse_record(rec: dict[str, Any]) -> ParsedInstrument:
    """Validate and normalise one master record. Raises ValueError with a reason if invalid."""
    token = str(rec.get("token") or "").strip()
    exch_seg = str(rec.get("exch_seg") or "").strip().upper()
    symbol = str(rec.get("symbol") or "").strip()
    if not token or not exch_seg or not symbol:
        raise ValueError("missing token/exch_seg/symbol")
    # NSE/NFO/BSE tokens are numeric; NCDEX tokens are alphanumeric (verified against the live file).
    if len(token) > 32 or any(ch.isspace() for ch in token):
        raise ValueError(f"malformed token {token!r}")
    try:
        lot = int(Decimal(str(rec.get("lotsize") or "0")))
    except InvalidOperation as exc:
        raise ValueError("invalid lotsize") from exc
    if lot <= 0:
        raise ValueError("lotsize must be positive")
    itype = str(rec.get("instrumenttype") or "").strip().upper()
    expiry = parse_master_expiry(str(rec.get("expiry") or ""))
    strike = _scaled(rec.get("strike"), exch_seg)
    if strike is not None and strike == 0:
        strike = None
    tick = _scaled(rec.get("tick_size"), exch_seg)
    if tick is not None and tick == 0:
        tick = None

    option_type: str | None = None
    if itype.startswith("OPT"):
        suffix = symbol[-2:].upper()
        if suffix not in ("CE", "PE"):
            # Some MCX/NCDEX option symbols embed CE/PE before a suffix (e.g. ...CE12500FAPR27)
            if "CE" in symbol[-14:] and "PE" not in symbol[-14:]:
                suffix = "CE"
            elif "PE" in symbol[-14:] and "CE" not in symbol[-14:]:
                suffix = "PE"
            else:
                raise ValueError(f"option record without CE/PE marker: {symbol}")
        option_type = suffix
        if expiry is None:
            raise ValueError("option record without expiry")
        if strike is None:
            raise ValueError("option record without strike")
    freeze_raw = rec.get("freeze_qty")
    try:
        freeze = int(Decimal(str(freeze_raw))) if freeze_raw not in (None, "") else None
    except InvalidOperation:
        freeze = None
    return ParsedInstrument(
        exch_seg=exch_seg,
        token=token,
        symbol=symbol,
        name=str(rec.get("name") or "").strip().upper(),
        expiry=expiry,
        strike=strike,
        tick_size=tick,
        lot_size=lot,
        instrument_type=itype,
        option_type=option_type,
        freeze_qty=freeze if freeze and freeze > 0 else None,
        raw_strike=str(rec.get("strike")) if rec.get("strike") is not None else None,
        raw_tick_size=str(rec.get("tick_size")) if rec.get("tick_size") is not None else None,
    )


def parse_master(payload: bytes) -> tuple[list[ParsedInstrument], list[dict[str, Any]]]:
    """Parse the whole file. Returns (valid instruments, rejection samples)."""
    rows = orjson.loads(payload)
    if not isinstance(rows, list):
        raise ValueError("instrument master is not a JSON array")
    seen: dict[tuple[str, str], ParsedInstrument] = {}
    rejected: list[dict[str, Any]] = []
    for rec in rows:
        if not isinstance(rec, dict):
            rejected.append({"reason": "record is not an object"})
            continue
        try:
            p = parse_record(rec)
        except ValueError as exc:
            rejected.append({"reason": str(exc), "token": rec.get("token"), "symbol": rec.get("symbol")})
            continue
        key = (p.exch_seg, p.token)
        if key in seen:
            rejected.append({"reason": "duplicate (exch_seg, token)", "token": p.token, "symbol": p.symbol})
            continue
        seen[key] = p
    return list(seen.values()), rejected


class InstrumentService:
    def __init__(self, settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._s = settings
        self._db = sessionmaker
        self._sync_lock = asyncio.Lock()
        self.last_rejections: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ sync
    async def download(self) -> bytes:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0), follow_redirects=True) as c:
            resp = await c.get(self._s.smartapi_instrument_master_url)
            resp.raise_for_status()
            return resp.content

    async def sync(self, payload: bytes | None = None, *, force: bool = False) -> dict[str, Any]:
        async with self._sync_lock:
            async with self._db() as db:
                version = InstrumentMasterVersion(source_url=self._s.smartapi_instrument_master_url, status="RUNNING")
                db.add(version)
                await db.commit()
                vid = version.id
            try:
                if payload is None:
                    payload = await self.download()
                sha = hashlib.sha256(payload).hexdigest()
                async with self._db() as db:
                    last_ok = (
                        await db.execute(
                            select(InstrumentMasterVersion)
                            .where(InstrumentMasterVersion.status == "SUCCESS")
                            .order_by(InstrumentMasterVersion.id.desc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                if last_ok and last_ok.sha256 == sha and not force:
                    await self._finish(vid, status="UNCHANGED", sha=sha, record_count=last_ok.record_count)
                    return await self.version_info(vid)
                parsed, rejected = await asyncio.to_thread(parse_master, payload)
                self.last_rejections = rejected[:200]
                stats = await self._upsert(parsed, vid)
                await self._finish(
                    vid, status="SUCCESS", sha=sha, record_count=len(parsed), rejected_count=len(rejected), **stats
                )
                log.info("instrument master synced: %d records, %d rejected, %s", len(parsed), len(rejected), stats)
                return await self.version_info(vid)
            except Exception as exc:
                log.exception("instrument master sync failed")
                await self._finish(vid, status="FAILED", error=f"{type(exc).__name__}: {exc}")
                raise

    async def _finish(self, vid: int, **values: Any) -> None:
        mapping = {"sha": "sha256"}
        vals = {mapping.get(k, k): v for k, v in values.items()}
        vals["finished_at"] = datetime.now(tz=IST)
        async with self._db() as db:
            await db.execute(update(InstrumentMasterVersion).where(InstrumentMasterVersion.id == vid).values(**vals))
            await db.commit()

    async def _upsert(self, parsed: Sequence[ParsedInstrument], vid: int) -> dict[str, int]:
        inserted = updated = deactivated = 0
        async with self._db() as db:
            existing_rows = (
                await db.execute(
                    select(
                        Instrument.id,
                        Instrument.exch_seg,
                        Instrument.token,
                        Instrument.symbol,
                        Instrument.name,
                        Instrument.expiry,
                        Instrument.strike,
                        Instrument.tick_size,
                        Instrument.lot_size,
                        Instrument.instrument_type,
                        Instrument.option_type,
                        Instrument.freeze_qty,
                        Instrument.active,
                    )
                )
            ).all()
            existing: dict[tuple[str, str], tuple[int, tuple[Any, ...], bool]] = {}
            for r in existing_rows:
                key_tuple = (
                    r.symbol,
                    r.name,
                    r.expiry,
                    Decimal(r.strike).normalize() if r.strike is not None else None,
                    Decimal(r.tick_size).normalize() if r.tick_size is not None else None,
                    r.lot_size,
                    r.instrument_type,
                    r.option_type,
                    r.freeze_qty,
                )
                existing[(r.exch_seg, r.token)] = (r.id, key_tuple, r.active)

            to_insert: list[dict[str, Any]] = []
            to_update: list[dict[str, Any]] = []
            seen_ids: list[int] = []
            for p in parsed:
                row = {
                    "exch_seg": p.exch_seg,
                    "token": p.token,
                    "symbol": p.symbol,
                    "name": p.name,
                    "expiry": p.expiry,
                    "strike": p.strike,
                    "tick_size": p.tick_size,
                    "lot_size": p.lot_size,
                    "instrument_type": p.instrument_type,
                    "option_type": p.option_type,
                    "freeze_qty": p.freeze_qty,
                    "raw_strike": p.raw_strike,
                    "raw_tick_size": p.raw_tick_size,
                    "active": True,
                    "last_seen_version_id": vid,
                }
                hit = existing.get((p.exch_seg, p.token))
                if hit is None:
                    row["first_seen_version_id"] = vid
                    to_insert.append(row)
                else:
                    iid, key_tuple, was_active = hit
                    seen_ids.append(iid)
                    if key_tuple != p.compare_key() or not was_active:
                        to_update.append({"id": iid, **row})
            for chunk_start in range(0, len(to_insert), 5000):
                await db.execute(insert(Instrument), to_insert[chunk_start : chunk_start + 5000])
            for chunk_start in range(0, len(to_update), 5000):
                await db.execute(update(Instrument), to_update[chunk_start : chunk_start + 5000])
            inserted, updated = len(to_insert), len(to_update)
            # Touch last_seen for unchanged rows in bulk.
            unchanged_ids = sorted(set(seen_ids) - {u["id"] for u in to_update})
            for i in range(0, len(unchanged_ids), 900):
                await db.execute(
                    update(Instrument)
                    .where(Instrument.id.in_(unchanged_ids[i : i + 900]))
                    .values(last_seen_version_id=vid)
                )
            res = await db.execute(
                update(Instrument)
                .where(
                    and_(
                        Instrument.active.is_(True),
                        or_(Instrument.last_seen_version_id.is_(None), Instrument.last_seen_version_id != vid),
                    )
                )
                .values(active=False)
            )
            deactivated = res.rowcount or 0  # type: ignore[attr-defined]
            await db.commit()
        return {"inserted_count": inserted, "updated_count": updated, "deactivated_count": deactivated}

    async def version_info(self, vid: int | None = None) -> dict[str, Any]:
        async with self._db() as db:
            q = select(InstrumentMasterVersion)
            q = (
                q.where(InstrumentMasterVersion.id == vid)
                if vid
                else q.order_by(InstrumentMasterVersion.id.desc()).limit(1)
            )
            v = (await db.execute(q)).scalar_one_or_none()
            active = (
                await db.execute(select(func.count()).select_from(Instrument).where(Instrument.active.is_(True)))
            ).scalar_one()
        if v is None:
            return {"version": None, "active_instruments": active}
        return {
            "version": {
                "id": v.id,
                "status": v.status,
                "started_at": v.started_at.isoformat() if v.started_at else None,
                "finished_at": v.finished_at.isoformat() if v.finished_at else None,
                "sha256": v.sha256,
                "record_count": v.record_count,
                "rejected_count": v.rejected_count,
                "inserted_count": v.inserted_count,
                "updated_count": v.updated_count,
                "deactivated_count": v.deactivated_count,
                "error": v.error,
            },
            "active_instruments": active,
        }

    async def last_success_at(self) -> datetime | None:
        async with self._db() as db:
            v = (
                await db.execute(
                    select(InstrumentMasterVersion.finished_at)
                    .where(InstrumentMasterVersion.status.in_(("SUCCESS", "UNCHANGED")))
                    .order_by(InstrumentMasterVersion.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
        return v

    async def history(self, limit: int = 20) -> list[dict[str, Any]]:
        async with self._db() as db:
            rows = (
                (
                    await db.execute(
                        select(InstrumentMasterVersion).order_by(InstrumentMasterVersion.id.desc()).limit(limit)
                    )
                )
                .scalars()
                .all()
            )
        return [
            {
                "id": v.id,
                "status": v.status,
                "started_at": v.started_at.isoformat() if v.started_at else None,
                "finished_at": v.finished_at.isoformat() if v.finished_at else None,
                "record_count": v.record_count,
                "rejected_count": v.rejected_count,
                "inserted_count": v.inserted_count,
                "updated_count": v.updated_count,
                "deactivated_count": v.deactivated_count,
                "error": v.error,
            }
            for v in rows
        ]

    # ------------------------------------------------------------------ queries
    async def get(self, exch_seg: str, token: str) -> Instrument | None:
        async with self._db() as db:
            return (
                await db.execute(
                    select(Instrument).where(Instrument.exch_seg == exch_seg.upper(), Instrument.token == token)
                )
            ).scalar_one_or_none()

    async def find_index(self, exch_seg: str, name: str) -> Instrument | None:
        """Resolve an index (instrumenttype AMXIDX) by its master ``name`` (e.g. NIFTY, BANKNIFTY)."""
        async with self._db() as db:
            rows = (
                (
                    await db.execute(
                        select(Instrument).where(
                            Instrument.exch_seg == exch_seg.upper(),
                            Instrument.name == name.upper(),
                            Instrument.instrument_type == "AMXIDX",
                            Instrument.active.is_(True),
                        )
                    )
                )
                .scalars()
                .all()
            )
        if len(rows) > 1:
            log.warning("multiple index records for %s/%s; using none to avoid ambiguity", exch_seg, name)
            return None
        return rows[0] if rows else None

    async def search(
        self, q: str, *, exch_seg: str | None = None, instrument_type: str | None = None, limit: int = 30
    ) -> list[Instrument]:
        term = q.strip().upper()
        if len(term) < 2:
            return []
        stmt = select(Instrument).where(Instrument.active.is_(True))
        if exch_seg:
            stmt = stmt.where(Instrument.exch_seg == exch_seg.upper())
        if instrument_type is not None:
            stmt = stmt.where(Instrument.instrument_type == instrument_type.upper())
        like = f"{term}%"
        stmt = stmt.where(or_(func.upper(Instrument.symbol).like(like), Instrument.name.like(like)))
        stmt = stmt.order_by(Instrument.expiry.is_not(None), Instrument.expiry, Instrument.symbol).limit(limit)
        async with self._db() as db:
            return list((await db.execute(stmt)).scalars().all())

    async def option_expiries(self, underlying: str, exch_seg: str = "NFO", today: date | None = None) -> list[date]:
        today = today or datetime.now(tz=IST).date()
        async with self._db() as db:
            rows = (
                (
                    await db.execute(
                        select(Instrument.expiry)
                        .where(
                            Instrument.exch_seg == exch_seg,
                            Instrument.name == underlying.upper(),
                            Instrument.instrument_type == "OPTIDX",
                            Instrument.active.is_(True),
                            Instrument.expiry >= today,
                        )
                        .distinct()
                        .order_by(Instrument.expiry)
                    )
                )
                .scalars()
                .all()
            )
        return [r for r in rows if r is not None]

    async def option_contracts(self, underlying: str, expiry: date, exch_seg: str = "NFO") -> list[Instrument]:
        async with self._db() as db:
            return list(
                (
                    await db.execute(
                        select(Instrument)
                        .where(
                            Instrument.exch_seg == exch_seg,
                            Instrument.name == underlying.upper(),
                            Instrument.instrument_type == "OPTIDX",
                            Instrument.expiry == expiry,
                            Instrument.active.is_(True),
                        )
                        .order_by(Instrument.strike, Instrument.option_type)
                    )
                )
                .scalars()
                .all()
            )

    async def nearest_future(
        self, underlying: str, exch_seg: str = "NFO", today: date | None = None
    ) -> Instrument | None:
        today = today or datetime.now(tz=IST).date()
        async with self._db() as db:
            return (
                await db.execute(
                    select(Instrument)
                    .where(
                        Instrument.exch_seg == exch_seg,
                        Instrument.name == underlying.upper(),
                        Instrument.instrument_type == "FUTIDX",
                        Instrument.active.is_(True),
                        Instrument.expiry >= today,
                    )
                    .order_by(Instrument.expiry)
                    .limit(1)
                )
            ).scalar_one_or_none()


def instrument_to_dict(i: Instrument) -> dict[str, Any]:
    return {
        "exch_seg": i.exch_seg,
        "token": i.token,
        "symbol": i.symbol,
        "name": i.name,
        "expiry": i.expiry.isoformat() if i.expiry else None,
        "strike": float(i.strike) if i.strike is not None else None,
        "tick_size": float(i.tick_size) if i.tick_size is not None else None,
        "lot_size": i.lot_size,
        "instrument_type": i.instrument_type,
        "option_type": i.option_type,
        "freeze_qty": i.freeze_qty,
        "active": i.active,
    }
