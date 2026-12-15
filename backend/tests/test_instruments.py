from __future__ import annotations

from datetime import date
from decimal import Decimal

import orjson
import pytest

from app.services.instruments import (
    InstrumentService,
    format_expiry,
    parse_master,
    parse_master_expiry,
    parse_record,
)

# Records copied verbatim from the live OpenAPIScripMaster.json (Dec 2026).
NIFTY_IDX = {
    "token": "99926000",
    "symbol": "Nifty 50",
    "name": "NIFTY",
    "expiry": "",
    "strike": "0.000000",
    "lotsize": "1",
    "instrumenttype": "AMXIDX",
    "exch_seg": "NSE",
    "tick_size": "0.000000",
    "freeze_qty": "0",
    "is_cas_enabled": False,
}
BANK_IDX = {
    "token": "99926009",
    "symbol": "Nifty Bank",
    "name": "BANKNIFTY",
    "expiry": "",
    "strike": "0.000000",
    "lotsize": "1",
    "instrumenttype": "AMXIDX",
    "exch_seg": "NSE",
    "tick_size": "0.000000",
    "freeze_qty": "0",
    "is_cas_enabled": False,
}
NIFTY_CE = {
    "token": "35235",
    "symbol": "NIFTY29DEC2630000CE",
    "name": "NIFTY",
    "expiry": "29DEC2026",
    "strike": "3000000.000000",
    "lotsize": "65",
    "instrumenttype": "OPTIDX",
    "exch_seg": "NFO",
    "tick_size": "5.000000",
    "freeze_qty": "1801",
    "is_cas_enabled": False,
}
NIFTY_FUT = {
    "token": "58875",
    "symbol": "NIFTY29DEC26FUT",
    "name": "NIFTY",
    "expiry": "29DEC2026",
    "strike": "-1.000000",
    "lotsize": "65",
    "instrumenttype": "FUTIDX",
    "exch_seg": "NFO",
    "tick_size": "10.000000",
    "freeze_qty": "1801",
    "is_cas_enabled": False,
}
CDS_OPT = {
    "token": "1",
    "symbol": "JPYINR27JAN54.25PE",
    "name": "JPYINR",
    "expiry": "27JAN2027",
    "strike": "542500000.000000",
    "lotsize": "1",
    "instrumenttype": "OPTCUR",
    "exch_seg": "CDS",
    "tick_size": "25000.000000",
    "freeze_qty": "0",
    "is_cas_enabled": False,
}
NCDEX = {
    "token": "CASTOR19MAR2027",
    "symbol": "CASTOR19MAR2027",
    "name": "CASTOR",
    "expiry": "19MAR2027",
    "strike": "-1.000000",
    "lotsize": "5",
    "instrumenttype": "FUTCOM",
    "exch_seg": "NCDEX",
    "tick_size": "100.000000",
    "freeze_qty": "0",
    "is_cas_enabled": False,
}
SBIN = {
    "token": "3045",
    "symbol": "SBIN-EQ",
    "name": "SBIN",
    "expiry": "",
    "strike": "-1.000000",
    "lotsize": "1",
    "instrumenttype": "",
    "exch_seg": "NSE",
    "tick_size": "10.000000",
    "freeze_qty": "83076",
    "is_cas_enabled": True,
}


def opt(token: str, strike: int, side: str, expiry: str = "30DEC2099") -> dict:
    return {
        "token": token,
        "symbol": f"NIFTY{expiry[:5]}{expiry[-2:]}{strike}{side}",
        "name": "NIFTY",
        "expiry": expiry,
        "strike": f"{strike * 100}.000000",
        "lotsize": "65",
        "instrumenttype": "OPTIDX",
        "exch_seg": "NFO",
        "tick_size": "5.000000",
        "freeze_qty": "1801",
        "is_cas_enabled": False,
    }


def test_expiry_format():
    assert parse_master_expiry("29DEC2026") == date(2026, 12, 29)
    assert parse_master_expiry("") is None
    assert format_expiry(date(2024, 1, 25)) == "25JAN2024"  # optionGreek format from docs
    with pytest.raises(ValueError):
        parse_master_expiry("2026-12-29")


def test_option_scaling_and_type():
    p = parse_record(NIFTY_CE)
    assert p.strike == Decimal("30000") and p.tick_size == Decimal("0.05")
    assert p.lot_size == 65 and p.option_type == "CE" and p.expiry == date(2026, 12, 29)
    assert p.freeze_qty == 1801


def test_currency_scaling():
    p = parse_record(CDS_OPT)
    assert p.strike == Decimal("54.25") and p.tick_size == Decimal("0.0025") and p.option_type == "PE"


def test_non_option_fields():
    f = parse_record(NIFTY_FUT)
    assert f.strike is None and f.option_type is None and f.tick_size == Decimal("0.1")
    assert parse_record(SBIN).tick_size == Decimal("0.1")
    idx = parse_record(NIFTY_IDX)
    assert idx.tick_size is None and idx.strike is None and idx.freeze_qty is None


def test_alphanumeric_ncdex_token_accepted():
    assert parse_record(NCDEX).token == "CASTOR19MAR2027"


def test_invalid_and_duplicate_records_rejected():
    bad_lot = dict(NIFTY_CE, token="1", lotsize="0")
    no_side = dict(NIFTY_CE, token="2", symbol="NIFTY29DEC2630000XX")
    ok, rej = parse_master(orjson.dumps([NIFTY_CE, NIFTY_CE, bad_lot, no_side, "junk"]))
    assert len(ok) == 1
    reasons = {r["reason"] for r in rej}
    assert "duplicate (exch_seg, token)" in reasons
    assert "lotsize must be positive" in reasons
    assert any("CE/PE" in r for r in reasons)
    assert "record is not an object" in reasons


async def test_sync_versioning_upsert_and_deactivation(db, settings):
    svc = InstrumentService(settings, db)
    v1 = [NIFTY_IDX, BANK_IDX, NIFTY_CE, NIFTY_FUT, SBIN]
    r1 = await svc.sync(orjson.dumps(v1))
    assert r1["version"]["status"] == "SUCCESS" and r1["version"]["inserted_count"] == 5
    assert r1["active_instruments"] == 5

    r_same = await svc.sync(orjson.dumps(v1))
    assert r_same["version"]["status"] == "UNCHANGED"

    changed_ce = dict(NIFTY_CE, lotsize="75")
    r2 = await svc.sync(orjson.dumps([NIFTY_IDX, BANK_IDX, changed_ce, SBIN]))
    assert r2["version"]["updated_count"] == 1
    assert r2["version"]["deactivated_count"] == 1  # the future disappeared
    ce = await svc.get("NFO", "35235")
    assert ce is not None and ce.lot_size == 75 and ce.active
    fut = await svc.get("NFO", "58875")
    assert fut is not None and fut.active is False  # kept for history, not deleted
    assert len(await svc.history()) == 3


async def test_index_resolution_and_option_queries(db, settings):
    svc = InstrumentService(settings, db)
    rows = [NIFTY_IDX, BANK_IDX] + [
        opt(str(1000 + i), 24000 + 50 * (i // 2), "CE" if i % 2 == 0 else "PE", expiry="15DEC2026") for i in range(10)
    ]
    rows.append(opt("9999", 24000, "CE", expiry="29DEC2026"))
    await svc.sync(orjson.dumps(rows))
    idx = await svc.find_index("NSE", "NIFTY")
    assert idx is not None and idx.token == "99926000"
    assert (await svc.find_index("NSE", "BANKNIFTY")).token == "99926009"
    exps = await svc.option_expiries("NIFTY", today=date(2026, 12, 15))
    assert exps == [date(2026, 12, 15), date(2026, 12, 29)]
    assert await svc.option_expiries("NIFTY", today=date(2026, 12, 16)) == [date(2026, 12, 29)]
    contracts = await svc.option_contracts("NIFTY", date(2026, 12, 15))
    assert len(contracts) == 10
    found = await svc.search("NIFTY15DEC")
    assert found and all(i.symbol.startswith("NIFTY15DEC") for i in found)
