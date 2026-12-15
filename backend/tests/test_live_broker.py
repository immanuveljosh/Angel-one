"""Opt-in live checks of the Angel One connection behaviour found while testing against the real API.

Never run by default (pytest is configured with ``-m 'not live'``). To run:

    LIVE_SMARTAPI_API_KEY=... LIVE_CLIENT_CODE=... LIVE_PIN=... LIVE_TOTP_SECRET=... \
        python -m pytest -m live -v tests/test_live_broker.py

Each test performs at most one or two logins and pauses between them: Angel One answers logins in quick
succession with a non-JSON HTTP 403. No order is sent; nothing is subscribed on the WebSocket.
"""

from __future__ import annotations

import asyncio
import os

import pyotp
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.smartapi.constants import Route
from app.smartapi.credentials import ApiKeyHolder
from app.smartapi.errors import BrokerRejectedError
from app.smartapi.http_client import SmartApiHttp
from app.smartapi.rate_limiter import RateLimiter, limits_from_settings
from app.smartapi.session import BrokerSessionManager, BrokerState
from app.smartapi.ws_probe import probe_market_ws

REQUIRED = ("LIVE_SMARTAPI_API_KEY", "LIVE_CLIENT_CODE", "LIVE_PIN", "LIVE_TOTP_SECRET")

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        any(not os.environ.get(k) for k in REQUIRED), reason=f"set {', '.join(REQUIRED)} to run live tests"
    ),
]


def _settings() -> Settings:
    return Settings(
        smartapi_api_key=SecretStr(os.environ["LIVE_SMARTAPI_API_KEY"]),
        smartapi_base_url=os.environ.get("LIVE_SMARTAPI_BASE_URL", "https://apiconnect.angelone.in"),
        live_trading_enabled=False,
    )


async def _login(mgr: BrokerSessionManager) -> None:
    await asyncio.sleep(3)  # space out logins
    await mgr.login(
        client_code=os.environ["LIVE_CLIENT_CODE"],
        pin=os.environ["LIVE_PIN"],
        totp=pyotp.TOTP(os.environ["LIVE_TOTP_SECRET"]).now(),
        actor="live-test",
    )


async def test_wrong_api_key_is_auth_failed_although_login_is_accepted(db) -> None:
    """loginByPassword and getProfile accept any X-PrivateKey; the getRMS check must reject it (AG8004)."""
    settings = _settings()
    key = ApiKeyHolder("NotARealKey1", "test")
    http = SmartApiHttp(settings, RateLimiter(limits_from_settings(settings)), api_key=key)
    mgr = BrokerSessionManager(settings, http, db, api_key=key)
    with pytest.raises(BrokerRejectedError) as exc:
        await _login(mgr)
    assert exc.value.code == "AG8004"
    assert mgr.state == BrokerState.AUTH_FAILED and not mgr.is_authenticated
    await http.aclose()


async def test_valid_login_api_key_profile_refresh_websocket_logout(db) -> None:
    settings = _settings()
    key = ApiKeyHolder(os.environ["LIVE_SMARTAPI_API_KEY"], "test")
    http = SmartApiHttp(settings, RateLimiter(limits_from_settings(settings)), api_key=key)
    mgr = BrokerSessionManager(settings, http, db, api_key=key)
    await _login(mgr)
    assert mgr.state == BrokerState.AUTHENTICATED and mgr.api_key_verified_at is not None

    profile = await mgr.call("GET", Route.PROFILE)
    assert str(profile["clientcode"]).upper() == os.environ["LIVE_CLIENT_CODE"].upper()

    await mgr._refresh_tokens()  # generateTokens with the live refresh token
    assert mgr.state == BrokerState.AUTHENTICATED
    await mgr.call("GET", Route.PROFILE)

    creds = mgr.feed_credentials()
    assert creds is not None
    client_code, jwt_token, feed_token = creds
    probe = await probe_market_ws(
        settings.smartapi_ws_url,
        api_key=key.get() or "",
        client_code=client_code,
        jwt_token=jwt_token,
        feed_token=feed_token,
    )
    assert probe["handshake"] and probe["heartbeat"] and probe["ok"], probe.get("error")

    await mgr.logout(actor="live-test")
    assert mgr.state == BrokerState.DISCONNECTED and mgr.feed_credentials() is None
    await http.aclose()
