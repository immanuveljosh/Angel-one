"""Orders (safety), historical engine, option chain and quote normalisation."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import orjson
import pytest
from sqlalchemy import select

from app.db.models import AuditLog, OrderRecord
from app.services.historical import HistoricalService, split_range, validate_candle
from app.services.instruments import InstrumentService
from app.services.market_data import market_session_status, normalize_quote
from app.services.market_hub import MarketHub
from app.services.options import GreeksService, OptionChainService, moneyness, pick_atm
from app.services.orders import OrderService, PlaceOrderRequest, tag_for
from app.smartapi.constants import CandleInterval, QuoteMode, Route
from app.smartapi.errors import InputError, TradingDisabledError
from app.smartapi.http_client import SmartApiHttp
from app.smartapi.rate_limiter import RateLimiter, limits_from_settings
from app.smartapi.session import IST, BrokerSessionManager
from tests.test_instruments import BANK_IDX, NIFTY_CE, NIFTY_IDX, opt
from tests.test_session import LOGIN_OK, PROFILE_OK
from tests.test_ws_decoder import build_packet


async def logged_in(settings, db, smartapi):
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    http = SmartApiHttp(settings, RateLimiter(limits_from_settings(settings), max_wait=30))
    mgr = BrokerSessionManager(settings, http, db)
    await mgr.login(client_code="A123456", pin="1234", totp="123456")
    return mgr, http


# ------------------------------------------------------------------ orders
def order(**kw):
    base = {
        "tradingsymbol": "NIFTY29DEC2630000CE",
        "symboltoken": "35235",
        "exchange": "NFO",
        "transactiontype": "BUY",
        "ordertype": "LIMIT",
        "producttype": "CARRYFORWARD",
        "quantity": 65,
        "price": "10.05",
    }
    return PlaceOrderRequest(**(base | kw))


async def test_orders_blocked_by_default_and_audited(settings, db, smartapi):
    assert settings.live_trading_enabled is False and settings.trading_allowed is False
    inst = InstrumentService(settings, db)
    await inst.sync(orjson.dumps([NIFTY_CE]))
    mgr, http = await logged_in(settings, db, smartapi)
    place = smartapi.post(Route.PLACE_ORDER.value).respond(200, json={"status": True, "data": {"orderid": "1"}})
    svc = OrderService(settings, mgr, inst, db)
    with pytest.raises(TradingDisabledError):
        await svc.place(order(), idempotency_key="key-00000001", actor="owner")
    assert not place.called  # nothing was sent to the broker
    async with db() as s:
        rec = (await s.execute(select(OrderRecord))).scalar_one()
        audit = (await s.execute(select(AuditLog).where(AuditLog.action == "order.place"))).scalar_one()
    assert rec.local_state == "BLOCKED" and audit.outcome == "blocked"
    # same key again: returns the existing record, no new submission
    again = await svc.place(order(), idempotency_key="key-00000001", actor="owner")
    assert again["duplicate_request"] is True and again["local_state"] == "BLOCKED"
    await http.aclose()


async def test_order_validation_uses_master_data(settings, db):
    inst = InstrumentService(settings, db)
    await inst.sync(orjson.dumps([NIFTY_CE]))
    svc = OrderService(settings, None, inst, db)  # type: ignore[arg-type]
    assert (await svc.validate_place(order()))["lot_size"] == 65
    with pytest.raises(InputError, match="multiple of the lot size"):
        await svc.validate_place(order(quantity=10))
    with pytest.raises(InputError, match="tick size"):
        await svc.validate_place(order(price="10.03"))
    with pytest.raises(InputError, match="freeze"):
        await svc.validate_place(order(quantity=65 * 30))
    with pytest.raises(InputError, match="does not match"):
        await svc.validate_place(order(tradingsymbol="NIFTYX"))
    with pytest.raises(InputError, match="price must be 0"):
        await svc.validate_place(order(ordertype="MARKET"))
    with pytest.raises(InputError, match="variety STOPLOSS"):
        await svc.validate_place(order(ordertype="STOPLOSS_LIMIT", triggerprice="10"))
    with pytest.raises(InputError, match="not found"):
        await svc.validate_place(order(symboltoken="1"))


async def test_live_order_status_is_synced_not_assumed(settings, db, smartapi, monkeypatch):
    monkeypatch.setattr(settings, "live_trading_enabled", True)
    monkeypatch.setattr(settings, "trading_mode", "LIVE")
    assert settings.trading_allowed
    inst = InstrumentService(settings, db)
    await inst.sync(orjson.dumps([NIFTY_CE]))
    mgr, http = await logged_in(settings, db, smartapi)
    place = smartapi.post(Route.PLACE_ORDER.value).respond(
        200,
        json={
            "status": True,
            "message": "SUCCESS",
            "data": {"script": "X", "orderid": "231010000000970", "uniqueorderid": "05ebf91b"},
        },
    )
    details = smartapi.get("/rest/secure/angelbroking/order/v1/details/05ebf91b").respond(
        200,
        json={
            "status": True,
            "data": {
                "orderid": "231010000000970",
                "uniqueorderid": "05ebf91b",
                "status": "rejected",
                "orderstatus": "rejected",
                "text": "Insufficient Funds",
                "filledshares": "0",
                "averageprice": 0,
            },
        },
    )
    svc = OrderService(settings, mgr, inst, db)
    res = await svc.place(order(), idempotency_key="key-00000002", actor="owner")
    assert place.called and details.called
    sent = orjson.loads(place.calls[0].request.content)
    assert sent["ordertag"] == tag_for("key-00000002") and len(sent["ordertag"]) < 20
    assert sent["quantity"] == "65" and sent["price"] == "10.05"
    assert res["local_state"] == "SUBMITTED"
    assert res["broker_status"] == "rejected"  # broker accepted the request but REJECTED the order
    assert res["broker_status_text"] == "Insufficient Funds"
    await http.aclose()


async def test_timeout_on_submit_is_uncertain_not_retried(settings, db, smartapi, monkeypatch):
    import httpx

    monkeypatch.setattr(settings, "live_trading_enabled", True)
    monkeypatch.setattr(settings, "trading_mode", "LIVE")
    inst = InstrumentService(settings, db)
    await inst.sync(orjson.dumps([NIFTY_CE]))
    mgr, http = await logged_in(settings, db, smartapi)
    place = smartapi.post(Route.PLACE_ORDER.value).mock(side_effect=httpx.ReadTimeout("slow"))
    svc = OrderService(settings, mgr, inst, db)
    with pytest.raises(Exception):
        await svc.place(order(), idempotency_key="key-00000003", actor="owner")
    assert place.call_count == 1  # never retried automatically
    async with db() as s:
        rec = (await s.execute(select(OrderRecord))).scalar_one()
    assert rec.local_state == "SUBMIT_UNCERTAIN"
    smartapi.get(Route.ORDER_BOOK.value).respond(
        200,
        json={
            "status": True,
            "data": [
                {"orderid": "999", "uniqueorderid": "u-999", "ordertag": tag_for("key-00000003"), "orderstatus": "open"}
            ],
        },
    )
    synced = await svc.sync(rec.id)
    assert synced["broker_order_id"] == "999" and synced["broker_status"] == "open"
    await http.aclose()


# ------------------------------------------------------------------ historical
def test_split_range_respects_documented_max_days():
    a = datetime(2026, 1, 1, 9, 15, tzinfo=IST)
    b = datetime(2026, 6, 1, 15, 30, tzinfo=IST)
    chunks = split_range(a, b, CandleInterval.ONE_MINUTE)
    assert all((y - x).days <= 30 for x, y in chunks)
    assert chunks[0][0] == a and chunks[-1][1] == b
    assert len(split_range(a, b, CandleInterval.ONE_DAY)) == 1


def test_candle_validation():
    good = validate_candle(["2023-09-06T11:15:00+05:30", 19571.2, 19573.35, 19534.4, 19552.05, 0])
    assert good and good["close"] == Decimal("19552.05")
    assert validate_candle(["2023-09-06T11:15:00", 1, 2, 0.5, 1, 0]) is None  # no offset
    assert validate_candle(["2023-09-06T11:15:00+05:30", 10, 9, 8, 9.5, 0]) is None  # high < open
    assert validate_candle(["bad", 1, 1, 1, 1, 1]) is None
    assert validate_candle([1, 2]) is None


async def test_historical_fetch_dedupe_and_cache(settings, db, smartapi):
    mgr, http = await logged_in(settings, db, smartapi)
    rows = [
        ["2026-12-01T09:15:00+05:30", 100, 101, 99, 100.5, 10],
        ["2026-12-01T09:15:00+05:30", 100, 101, 99, 100.5, 10],  # duplicate
        ["2026-12-01T09:16:00+05:30", 100.5, 102, 100, 101, 12],
        ["2026-12-01T09:17:00+05:30", 100, 90, 95, 96, 1],
    ]  # invalid (high < open)
    route = smartapi.post(Route.CANDLES.value).respond(200, json={"status": True, "data": rows})
    svc = HistoricalService(mgr, db)
    a, b = datetime(2026, 12, 1, 9, 15, tzinfo=IST), datetime(2026, 12, 1, 9, 20, tzinfo=IST)
    r1 = await svc.candles("NSE", "99926000", "ONE_MINUTE", a, b)
    assert [c["close"] for c in r1["candles"]] == [100.5, 101.0]
    assert r1["rejected_records"] == 1 and r1["served_from_cache"] is False
    body = orjson.loads(route.calls[0].request.content)
    assert body == {
        "exchange": "NSE",
        "symboltoken": "99926000",
        "interval": "ONE_MINUTE",
        "fromdate": "2026-12-01 09:15",
        "todate": "2026-12-01 09:20",
    }
    r2 = await svc.candles("NSE", "99926000", "ONE_MINUTE", a, b)
    assert r2["served_from_cache"] is True and route.call_count == 1 and len(r2["candles"]) == 2
    await http.aclose()


def test_historical_request_validation(settings):
    svc = HistoricalService(None, None)  # type: ignore[arg-type]
    now = datetime(2026, 12, 15, 12, 0, tzinfo=IST)
    with pytest.raises(InputError):
        svc.validate_request("XYZ", "1", "ONE_MINUTE", now, now, now)
    with pytest.raises(InputError):
        svc.validate_request("NSE", "1", "TWO_MINUTE", datetime(2026, 12, 1, tzinfo=IST), now, now)
    with pytest.raises(InputError):
        svc.validate_request("NSE", "1", "ONE_DAY", now, datetime(2026, 12, 1, tzinfo=IST), now)
    _, iv, _s, e = svc.validate_request(
        "nse", "1", "TEN_MINUTE", datetime(2026, 12, 1, tzinfo=IST), datetime(2027, 1, 1, tzinfo=IST), now
    )
    assert iv == CandleInterval.TEN_MINUTE and e == now  # future end clamped to now


# ------------------------------------------------------------------ options
def test_atm_and_moneyness():
    strikes = [24000.0, 24050.0, 24100.0]
    assert pick_atm(strikes, 24060) == 24050.0
    assert pick_atm(strikes, 24075) == 24050.0  # tie -> lower strike
    assert pick_atm(strikes, None) is None
    assert moneyness("CE", 24000, 24060) == "ITM" and moneyness("PE", 24000, 24060) == "OTM"
    assert moneyness("CE", 24100, 24060) == "OTM" and moneyness("PE", 24100, 24060) == "ITM"
    assert moneyness("CE", 24100, None) is None


async def test_option_chain_from_master_ticks_and_greeks(settings, db, smartapi):
    inst = InstrumentService(settings, db)
    rows = [NIFTY_IDX, BANK_IDX]
    tok = 2000
    for k in range(24000, 24501, 50):
        for side in ("CE", "PE"):
            rows.append(opt(str(tok), k, side))
            tok += 1
    await inst.sync(orjson.dumps(rows))
    hub = MarketHub(stale_seconds=15)
    from app.smartapi.ws_decoder import decode_packet

    await hub.on_tick(decode_packet(build_packet(2, 1, "99926000", ltp=2_421_010)))  # spot 24210.10
    await hub.on_tick(decode_packet(build_packet(3, 2, "2008", ltp=21_000)))  # 24200 CE
    mgr, http = await logged_in(settings, db, smartapi)
    greek_route = smartapi.post(Route.OPTION_GREEK.value).respond(
        200,
        json={
            "status": True,
            "data": [
                {
                    "name": "NIFTY",
                    "expiry": "30DEC2099",
                    "strikePrice": "24200.000000",
                    "optionType": "CE",
                    "delta": "0.52",
                    "gamma": "0.0012",
                    "theta": "-9.1",
                    "vega": "4.2",
                    "impliedVolatility": "12.5",
                    "tradeVolume": "100.00",
                }
            ],
        },
    )
    svc = OptionChainService(settings, inst, hub, GreeksService(settings, mgr))
    with pytest.raises(InputError):
        await svc.chain("NIFTY", "2099-12-31")  # not an expiry in the master
    chain = await svc.chain("NIFTY", None, strikes_each_side=2)
    assert chain["expiry"] == "2099-12-30" and chain["expiry_code"] == "30DEC2099"
    assert chain["atm_strike"] == 24200.0
    assert [r["strike"] for r in chain["rows"]] == [24100.0, 24150.0, 24200.0, 24250.0, 24300.0]
    atm = chain["rows"][2]
    assert atm["is_atm"] and atm["ce"]["moneyness"] == "ITM" and atm["pe"]["moneyness"] == "OTM"
    assert atm["ce"]["quote"]["ltp"] == 210.0 and atm["ce"]["quote"]["open_interest"] == 987654
    assert atm["ce"]["greeks"]["delta"] == 0.52 and atm["ce"]["greeks"]["iv"] == 12.5
    assert atm["pe"]["greeks"] is None  # not returned by the API -> not invented
    assert atm["ce"]["oi_change"] is None and "oi_change" in chain["unavailable_fields"]
    assert atm["ce"]["lot_size"] == 65
    assert orjson.loads(greek_route.calls[0].request.content) == {"name": "NIFTY", "expirydate": "30DEC2099"}
    await svc.chain("NIFTY", None, strikes_each_side=2)
    assert greek_route.call_count == 1  # cached within greeks_cache_seconds
    await http.aclose()


async def test_chain_without_spot_has_no_atm(settings, db):
    inst = InstrumentService(settings, db)
    await inst.sync(orjson.dumps([NIFTY_IDX, opt("1", 24000, "CE"), opt("2", 24000, "PE")]))
    svc = OptionChainService(settings, inst, MarketHub(15), None)  # type: ignore[arg-type]
    chain = await svc.chain("NIFTY", None, include_greeks=False)
    assert chain["atm_strike"] is None and chain["rows"][0]["ce"]["moneyness"] is None
    assert chain["rows"][0]["ce"]["quote"] is None


# ------------------------------------------------------------------ quote normalisation + freshness
def test_full_quote_normalisation_keeps_missing_fields_none():
    rec = {
        "exchange": "NSE",
        "tradingSymbol": "SBIN-EQ",
        "symbolToken": "3045",
        "ltp": 571.8,
        "open": 568.2,
        "high": 574,
        "low": 567,
        "close": 566.95,
        "lastTradeQty": 1,
        "exchFeedTime": "21-Mar-2024 15:29:59",
        "netChange": 4.85,
        "percentChange": 0.86,
        "tradeVolume": 100,
        "totBuyQuan": 0,
        "depth": {"buy": [{"price": 571.8, "quantity": 10, "orders": 1}], "sell": []},
    }
    q = normalize_quote(rec, QuoteMode.FULL)
    assert q["ltp"] == 571.8 and q["net_change"] == 4.85 and q["volume"] == 100
    assert q["open_interest"] is None and q["avg_price"] is None and q["upper_circuit"] is None
    assert q["bids"] == [{"price": 571.8, "quantity": 10, "orders": 1}] and q["asks"] == []
    assert q["source"] == "smartapi_quote"


async def test_hub_marks_stale_data(monkeypatch):
    from app.smartapi.ws_decoder import decode_packet

    hub = MarketHub(stale_seconds=15)
    await hub.on_tick(decode_packet(build_packet(1, 1, "99926000", ltp=100)))
    assert hub.latest("NSE", "99926000")["stale"] is False
    import time as _t

    real = _t.time
    monkeypatch.setattr("app.services.market_hub.time.time", lambda: real() + 30)
    assert hub.latest("NSE", "99926000")["stale"] is True
    hub.clear()
    assert hub.latest("NSE", "99926000") is None


def test_market_session_schedule():
    assert market_session_status(datetime(2026, 12, 15, 10, 0, tzinfo=IST))["phase"] == "OPEN"
    assert market_session_status(datetime(2026, 12, 15, 16, 0, tzinfo=IST))["phase"] == "CLOSED"
    assert market_session_status(datetime(2026, 12, 19, 10, 0, tzinfo=IST))["phase"] == "CLOSED_WEEKEND"
    assert market_session_status(datetime(2026, 12, 15, 9, 5, tzinfo=IST))["phase"] == "PRE_OPEN"


def test_no_strategy_or_signal_code_exists():
    """Guard: the code base must not contain trading-strategy / signal generation logic."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    banned = (
        "buy_signal",
        "sell_signal",
        "entry_condition",
        "exit_condition",
        "strategy_engine",
        "auto_trade",
        "recommendation",
    )
    for f in root.rglob("*.py"):
        text = f.read_text(encoding="utf-8").lower()
        for word in banned:
            assert word not in text, f"{word} found in {f}"
