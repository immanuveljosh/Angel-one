"""Opt-in acceptance tests against the REAL Angel One SmartAPI.

Never run by default (pytest is configured with ``-m 'not live'``). To run:

    LIVE_SMARTAPI_API_KEY=... LIVE_CLIENT_CODE=... LIVE_PIN=... LIVE_TOTP_SECRET=... \
        python -m pytest -m live -v tests/test_live.py

Optional: LIVE_CLIENT_PUBLIC_IP (static IP registered with the key).

What is verified (read-only; no order is ever sent to the broker):
login (loginByPassword + TOTP) -> getProfile validation -> instrument master import ->
NIFTY index resolution by name -> Market Quote LTP/OHLC/FULL -> getCandleData ->
optionGreek -> WebSocket V2 connection and tick decoding -> getRMS / books ->
order routing blocked while trading is disabled -> encrypted token storage -> logout.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pyotp
import pytest
import pytest_asyncio
from pydantic import SecretStr
from sqlalchemy import select

from app.config import Settings
from app.container import Container
from app.db.models import BrokerSession
from app.services.orders import PlaceOrderRequest
from app.smartapi.constants import QuoteMode
from app.smartapi.credentials import mask
from app.smartapi.errors import TradingDisabledError
from app.smartapi.session import BrokerState

IST = ZoneInfo("Asia/Kolkata")
REQUIRED = ("LIVE_SMARTAPI_API_KEY", "LIVE_CLIENT_CODE", "LIVE_PIN", "LIVE_TOTP_SECRET")

pytestmark = [
    pytest.mark.live,
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.skipif(
        any(not os.environ.get(k) for k in REQUIRED), reason=f"set {', '.join(REQUIRED)} to run live tests"
    ),
]


@pytest_asyncio.fixture(loop_scope="module", scope="module")
async def live() -> Container:  # type: ignore[misc]
    settings = Settings(
        smartapi_api_key=SecretStr(os.environ["LIVE_SMARTAPI_API_KEY"]),
        smartapi_base_url=os.environ.get("LIVE_SMARTAPI_BASE_URL", "https://apiconnect.angelone.in"),
        smartapi_client_public_ip=os.environ.get("LIVE_CLIENT_PUBLIC_IP") or None,
        instrument_auto_sync=False,
        live_trading_enabled=False,
    )
    c = Container(settings)
    await c.start()
    await c.instruments.sync()
    yield c
    if c.session.is_authenticated:
        await c.session.logout(actor="live-test")
    await c.stop()


async def test_01_login_validates_with_profile(live: Container) -> None:
    code = os.environ["LIVE_CLIENT_CODE"]
    totp = pyotp.TOTP(os.environ["LIVE_TOTP_SECRET"]).now()
    await live.session.login(client_code=code, pin=os.environ["LIVE_PIN"], totp=totp, actor="live-test")
    st = live.session.status()
    assert st["state"] == BrokerState.AUTHENTICATED
    assert st["client_code"] == mask(code)  # status never exposes the full client code
    assert st["api_key_verified_at"] is not None  # getRMS accepted the API key
    assert live.session.profile and live.session.profile.get("clientcode") == code
    assert st["session_expires_at"] is not None


async def test_02_tokens_encrypted_at_rest(live: Container) -> None:
    creds = live.session.feed_credentials()
    assert creds is not None
    _, jwt, feed = creds
    assert len(jwt) > 20 and feed
    async with live.db() as db:
        row = (await db.execute(select(BrokerSession).where(BrokerSession.active.is_(True)))).scalars().first()
    assert row is not None
    for enc in (row.jwt_token_enc, row.refresh_token_enc, row.feed_token_enc):
        assert jwt[:20] not in enc and feed not in enc


async def test_03_master_resolves_nifty_by_name(live: Container) -> None:
    nifty = await live.instruments.find_index("NSE", "NIFTY")
    assert nifty is not None and nifty.instrument_type == "AMXIDX"
    expiries = await live.instruments.option_expiries("NIFTY")
    assert expiries, "no NIFTY option expiries in the official master"
    contracts = await live.instruments.option_contracts("NIFTY", expiries[0])
    assert contracts and all(c.lot_size > 0 for c in contracts)


@pytest.mark.parametrize("mode", [QuoteMode.LTP, QuoteMode.OHLC, QuoteMode.FULL])
async def test_04_quote_modes(live: Container, mode: QuoteMode) -> None:
    nifty = await live.instruments.find_index("NSE", "NIFTY")
    assert nifty is not None
    res = await live.market.quote([(nifty.exch_seg, nifty.token)], mode)
    assert res["fetched"], f"unfetched: {res['unfetched']}"
    q = res["fetched"][0]
    assert q["token"] == nifty.token and q["source"] == "smartapi_quote"
    assert isinstance(q["ltp"], float) and q["ltp"] > 0
    if mode != QuoteMode.LTP:
        assert q["high"] >= q["low"]
    await asyncio.sleep(1.1)  # quote API: 1 request/second (stricter documented value)


async def test_05_historical_candles(live: Container) -> None:
    nifty = await live.instruments.find_index("NSE", "NIFTY")
    assert nifty is not None
    end = datetime.now(tz=IST)
    res = await live.historical.candles("NSE", nifty.token, "ONE_DAY", end - timedelta(days=20), end)
    assert res["source"] == "smartapi_historical"
    assert res["candles"], "no daily candles in the last 20 days"
    for c in res["candles"]:
        assert c["high"] >= max(c["open"], c["close"]) and c["low"] <= min(c["open"], c["close"])


async def test_06_option_greeks_are_broker_values_or_reported_error(live: Container) -> None:
    exp = (await live.instruments.option_expiries("NIFTY"))[0]
    g = await live.greeks.get("NIFTY", exp, force=True)
    assert g["source"] == "smartapi_option_greek"
    assert g["count"] > 0 or g["error"] is not None  # never fabricated


async def test_07_websocket_feed_connects_and_decodes(live: Container) -> None:
    nifty = await live.instruments.find_index("NSE", "NIFTY")
    assert nifty is not None
    for _ in range(40):
        if live.feed.state.value == "CONNECTED":
            break
        await asyncio.sleep(0.5)
    assert live.feed.state.value == "CONNECTED", live.feed.snapshot()
    for _ in range(40):  # Angel One normally sends a snapshot packet right after subscribing
        if live.hub.latest(nifty.exch_seg, nifty.token):
            break
        await asyncio.sleep(0.5)
    snap = live.feed.snapshot()
    assert snap["decode_errors"] == 0
    tick = live.hub.latest(nifty.exch_seg, nifty.token)
    if tick is None:
        pytest.skip("feed connected but no NIFTY packet within 20s (market closed?)")
    assert tick["source"] == "smartapi_ws" and tick["ltp"] > 0


@pytest.mark.parametrize("resource", ["funds", "holdings", "positions", "orders", "trades"])
async def test_08_account_endpoints(live: Container, resource: str) -> None:
    res = await live.portfolio.get(resource, force=True)
    assert res["source"] == "smartapi"
    if resource == "funds":
        assert isinstance(res["data"], dict) and "net" in res["data"]
    else:
        assert res["data"] is None or isinstance(res["data"], list | dict)
    await asyncio.sleep(1.1)


async def test_09_orders_blocked_while_trading_disabled(live: Container) -> None:
    exp = (await live.instruments.option_expiries("NIFTY"))[0]
    c = (await live.instruments.option_contracts("NIFTY", exp))[0]
    req = PlaceOrderRequest(
        tradingsymbol=c.symbol,
        symboltoken=c.token,
        exchange="NFO",
        transactiontype="BUY",
        ordertype="MARKET",
        producttype="CARRYFORWARD",
        quantity=c.lot_size,
    )
    calls_before = len(live.http.journal_snapshot(1000))
    with pytest.raises(TradingDisabledError):
        await live.orders.place(req, idempotency_key=f"live-test-{datetime.now().timestamp():.0f}", actor="live-test")
    assert len(live.http.journal_snapshot(1000)) == calls_before, "an order request reached the broker"


async def test_10_logout(live: Container) -> None:
    await live.session.logout(actor="live-test")
    assert live.session.state == BrokerState.DISCONNECTED
