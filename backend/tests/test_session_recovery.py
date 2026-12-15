"""Session management for production: login guard (no repeated/rapid/concurrent logins), restore after
restart never revives an invalid session, the watcher never logs in, REST health is tracked separately
from authentication, and the overall connection state is derived honestly. SmartAPI mocked with respx."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import update

from app.db.models import BrokerCredential, BrokerSession
from app.smartapi.constants import Route
from app.smartapi.errors import BrokerRejectedError, RateLimitedError
from app.smartapi.session import IST, BrokerState
from app.smartapi.ws_feed import FeedState
from tests.test_angelone import P, client, save_all  # noqa: F401 - fixture
from tests.test_session import EXPIRED, LOGIN_OK, PROFILE_OK, Clock, make_mgr

REJECT = {"status": False, "message": "Invalid totp", "errorcode": "AB1050", "data": None}


async def _login(mgr):
    return await mgr.login(client_code="A123456", pin="1234", totp="123456")


# ------------------------------------------------------------------ login guard
async def test_min_interval_between_logins(settings, db, smartapi):
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    clock = Clock(datetime(2026, 12, 15, 10, 0, tzinfo=IST))
    mgr, http = make_mgr(settings.model_copy(update={"login_min_interval_seconds": 5.0}), db, clock)
    await _login(mgr)
    clock.t += timedelta(seconds=2)
    with pytest.raises(RateLimitedError, match="wait 3s"):
        await _login(mgr)
    assert mgr.state == BrokerState.AUTHENTICATED  # the refused attempt changed nothing
    clock.t += timedelta(seconds=4)
    await _login(mgr)
    await http.aclose()


async def test_concurrent_login_is_refused(settings, db, smartapi):
    async def slow_login(request):
        await asyncio.sleep(0.2)
        return httpx.Response(200, json=LOGIN_OK)

    login = smartapi.post(Route.LOGIN.value).mock(side_effect=slow_login)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    mgr, http = make_mgr(settings, db)
    first = asyncio.create_task(_login(mgr))
    await asyncio.sleep(0.05)
    with pytest.raises(RateLimitedError, match="already in progress"):
        await _login(mgr)
    await first
    assert login.call_count == 1 and mgr.state == BrokerState.AUTHENTICATED
    await http.aclose()


async def test_repeated_rejections_block_further_logins(settings, db, smartapi):
    login = smartapi.post(Route.LOGIN.value).respond(200, json=REJECT)
    clock = Clock(datetime(2026, 12, 15, 10, 0, tzinfo=IST))
    s = settings.model_copy(update={"login_max_consecutive_failures": 3, "login_failure_cooldown_seconds": 900})
    mgr, http = make_mgr(s, db, clock)
    for _ in range(3):
        with pytest.raises(BrokerRejectedError):
            await _login(mgr)
    assert mgr.state == BrokerState.AUTH_FAILED and mgr.login_failures == 3
    with pytest.raises(RateLimitedError, match="blocked after 3 consecutive rejected attempts"):
        await _login(mgr)
    assert login.call_count == 3  # the blocked attempt never reached Angel One
    assert mgr.status()["login_guard"]["blocked_until"] is not None
    # credential change (route calls reset_login_guard) or the cooldown lifts the block
    mgr.reset_login_guard()
    with pytest.raises(BrokerRejectedError):
        await _login(mgr)
    assert login.call_count == 4
    clock.t += timedelta(seconds=901)
    with pytest.raises(BrokerRejectedError):
        await _login(mgr)
    await http.aclose()


async def test_success_resets_failures_and_throttle_403_does_not_count(settings, db, smartapi):
    route = smartapi.post(Route.LOGIN.value)
    route.side_effect = [
        httpx.Response(200, json=REJECT),
        httpx.Response(403, text="<html>Forbidden</html>"),  # Angel One throttling, not a verdict
        httpx.Response(200, json=LOGIN_OK),
    ]
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    mgr, http = make_mgr(settings, db)
    with pytest.raises(BrokerRejectedError):
        await _login(mgr)
    with pytest.raises(RateLimitedError):
        await _login(mgr)
    assert mgr.login_failures == 1 and mgr.state == BrokerState.DISCONNECTED
    await _login(mgr)
    assert mgr.login_failures == 0
    await http.aclose()


def test_api_returns_429_for_guarded_logins(client, smartapi, monkeypatch):  # noqa: F811
    save_all(client)
    smartapi.post(Route.LOGIN.value).respond(200, json=REJECT)
    cont = client.app.state.container
    monkeypatch.setattr(cont.settings, "login_max_consecutive_failures", 2)
    assert client.post(f"{P}/connect").status_code == 502
    assert client.post(f"{P}/connect").status_code == 502
    r = client.post(f"{P}/connect")
    assert r.status_code == 429 and "blocked" in r.json()["message"]
    st = client.get(f"{P}/status").json()
    assert st["login_guard"]["consecutive_failures"] == 2 and st["login_guard"]["blocked_until"]
    # saving changed credentials lifts the block
    client.put(f"{P}/credentials", json={"pin": "8642"})
    assert client.get(f"{P}/status").json()["login_guard"]["blocked_until"] is None


# ------------------------------------------------------------------ restore after restart
async def _persisted_session(settings, db, smartapi):
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    mgr, http = make_mgr(settings, db)
    await _login(mgr)
    await http.aclose()


async def test_restore_revalidates_and_restores_a_valid_session(settings, db, smartapi):
    profile = smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    await _persisted_session(settings, db, smartapi)
    mgr, http = make_mgr(settings, db)
    calls_before = profile.call_count
    await mgr.restore()
    assert mgr.state == BrokerState.AUTHENTICATED and profile.call_count == calls_before + 1
    await http.aclose()


async def test_restore_does_not_revive_a_rejected_session(settings, db, smartapi):
    profile = smartapi.get(Route.PROFILE.value)
    profile.side_effect = [httpx.Response(200, json=PROFILE_OK), httpx.Response(200, json=EXPIRED)]
    smartapi.post(Route.GENERATE_TOKENS.value).respond(
        200, json={"status": False, "message": "Invalid Refresh Token", "errorcode": "AB8050"}
    )
    await _persisted_session(settings, db, smartapi)
    mgr, http = make_mgr(settings, db)
    await mgr.restore()
    assert mgr.state == BrokerState.REAUTH_REQUIRED and mgr.feed_credentials() is None
    # the ended session is not picked up again on the next restart
    mgr2, http2 = make_mgr(settings, db)
    await mgr2.restore()
    assert mgr2.state == BrokerState.DISCONNECTED
    await http.aclose()
    await http2.aclose()


async def test_restore_refuses_undecryptable_or_foreign_sessions(settings, db, smartapi):
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    await _persisted_session(settings, db, smartapi)
    async with db() as s:  # encrypted with a key this deployment does not have
        foreign = Fernet(Fernet.generate_key()).encrypt(b"x").decode()
        await s.execute(update(BrokerSession).values(jwt_token_enc=foreign))
        await s.commit()
    mgr, http = make_mgr(settings, db)
    await mgr.restore()
    assert mgr.state == BrokerState.REAUTH_REQUIRED and "could not be decrypted" in mgr.last_error["message"]
    await http.aclose()

    await _persisted_session(settings, db, smartapi)
    async with db() as s:  # the saved client code was changed while the app was down
        await s.execute(update(BrokerCredential).values(client_code="B999999"))
        await s.commit()
    mgr, http = make_mgr(settings, db)
    await mgr.restore()
    assert mgr.state == BrokerState.REAUTH_REQUIRED and "differs" in mgr.last_error["message"]
    await http.aclose()


async def test_restore_after_midnight_requires_login(settings, db, smartapi):
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    await _persisted_session(settings, db, smartapi)
    after = Clock(datetime.now(tz=IST) + timedelta(days=1, hours=1))
    login = smartapi.post(Route.LOGIN.value)
    calls = login.call_count
    mgr, http = make_mgr(settings, db, after)
    await mgr.restore()
    assert mgr.state == BrokerState.REAUTH_REQUIRED and login.call_count == calls  # no automatic login
    await http.aclose()


# ------------------------------------------------------------------ watcher + REST health
async def test_watcher_tracks_rest_health_and_never_logs_in(settings, db, smartapi):
    login = smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    rms_ok = httpx.Response(200, json={"status": True, "data": {}})
    profile = smartapi.get(Route.RMS.value)  # the health check uses getRMS (it rejects dead sessions)
    profile.side_effect = [
        rms_ok,  # login: key + session check
        httpx.ConnectError("network down"),
        httpx.ConnectError("network down"),
        httpx.ConnectError("network down"),  # 3 attempts by the HTTP client
        rms_ok,  # network back
    ]
    clock = Clock(datetime(2026, 12, 15, 10, 0, tzinfo=IST))
    mgr, http = make_mgr(settings.model_copy(update={"rest_health_check_seconds": 60}), db, clock)
    await _login(mgr)
    await mgr.watch_once()  # health check not due yet
    assert profile.call_count == 1
    clock.t += timedelta(seconds=61)
    await mgr.watch_once()
    assert mgr.api_reachable is False and mgr.state == BrokerState.AUTHENTICATED  # auth unchanged
    await mgr.watch_once()  # unreachable -> re-checked on every pass
    assert mgr.api_reachable is True
    clock.t = datetime(2026, 12, 16, 0, 0, 1, tzinfo=IST)
    await mgr.watch_once()
    assert mgr.state == BrokerState.REAUTH_REQUIRED
    await mgr.watch_once()
    assert login.call_count == 1  # never an automatic login
    await http.aclose()


# ------------------------------------------------------------------ overall connection state
def _healthy(cont):
    now = time.time()
    cont.feed.state = FeedState.CONNECTED
    cont.feed.connected_at = cont.feed.last_message_at = now
    cont.order_feed.state = "CONNECTED"
    cont.order_feed.connected_at = cont.order_feed.last_message_at = now
    cont.session.state_changed_at = datetime.now(tz=IST) - timedelta(minutes=5)
    cont.session.api_reachable = True


def test_connection_state_separates_auth_from_network(client, smartapi):  # noqa: F811
    cont = client.app.state.container
    st = client.get(f"{P}/status").json()
    assert st["connection_state"] == "DISCONNECTED" and st["authenticated"] is False

    save_all(client)
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    client.post(f"{P}/connect")
    _healthy(cont)
    st = client.get(f"{P}/status").json()
    assert st["connection_state"] == "CONNECTED" and st["connected"] and st["degraded_reasons"] == []

    cont.session.api_reachable = False  # REST unreachable: still authenticated, but DEGRADED
    st = client.get(f"{P}/status").json()
    assert st["connection_state"] == "DEGRADED" and st["connected"] is False
    assert st["authenticated"] is True and st["state"] == "AUTHENTICATED"
    assert st["degraded_reasons"] == ["REST API unreachable"] and st["rest"]["reachable"] is False

    _healthy(cont)
    cont.feed.last_message_at = time.time() - 120  # market feed silent: stale
    st = client.get(f"{P}/status").json()
    assert st["connection_state"] == "DEGRADED" and "market feed stale" in st["degraded_reasons"][0]
    assert st["websocket"]["market_feed"]["stale"] is True and st["websocket"]["order_feed"]["stale"] is False

    _healthy(cont)
    cont.order_feed.state = "RECONNECTING"
    cont.order_feed.last_error = "ConnectionClosedError"
    st = client.get(f"{P}/status").json()
    assert st["degraded_reasons"] == ["order-update feed reconnecting: ConnectionClosedError"]
    assert st["websocket"]["market_feed"]["state"] == "CONNECTED"

    _healthy(cont)
    cont.session.state = BrokerState.API_UNAVAILABLE  # restored tokens not yet re-validated
    assert client.get(f"{P}/status").json()["connection_state"] == "DEGRADED"
    cont.session.state = BrokerState.REAUTH_REQUIRED
    assert client.get(f"{P}/status").json()["connection_state"] == "REAUTHENTICATION_REQUIRED"
    legacy = client.get("/api/broker/status").json()
    assert legacy["connection_state"] == "REAUTHENTICATION_REQUIRED" and "degraded_reasons" in legacy


# ------------------------------------------------------------------ behaviour of a logged-out session (seen live)
INVALID_TOKEN = {"status": False, "message": "Invalid Token", "errorcode": "AB1007", "data": None}


async def test_restore_of_a_session_logged_out_elsewhere_requires_reauth(settings, db, smartapi):
    """Live behaviour: after logout, getProfile and generateTokens still succeed but getRMS answers
    "Invalid Token" (AB1007). Restore must end in REAUTH_REQUIRED, not CONNECTED and not AUTH_FAILED."""
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    await _persisted_session(settings, db, smartapi)
    rms = smartapi.get(Route.RMS.value).respond(200, json=INVALID_TOKEN)
    gen = smartapi.post(Route.GENERATE_TOKENS.value).respond(
        200, json={"status": True, "data": {"jwtToken": "eyJnew.x.y", "refreshToken": "r2", "feedToken": "f2"}}
    )
    mgr, http = make_mgr(settings, db)
    rms_before = rms.call_count  # respx keeps the login's getRMS call in this route's history
    await mgr.restore()
    assert gen.call_count == 1 and rms.call_count - rms_before == 2  # one refresh, re-checked once, no loop
    assert mgr.state == BrokerState.REAUTH_REQUIRED and not mgr.is_authenticated
    async with db() as s:  # the ended session's tokens are wiped from the database
        row = (await s.execute(__import__("sqlalchemy").select(BrokerSession))).scalars().all()[-1]
    assert row.active is False and row.jwt_token_enc == "" and row.refresh_token_enc == ""
    await http.aclose()


async def test_health_check_ends_a_session_that_stays_rejected_after_refresh(settings, db, smartapi):
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    rms = smartapi.get(Route.RMS.value)
    rms.side_effect = [
        httpx.Response(200, json={"status": True, "data": {}}),  # login
        httpx.Response(200, json=INVALID_TOKEN),  # health check: dead session
        httpx.Response(200, json=INVALID_TOKEN),  # check inside the refresh
    ]
    smartapi.post(Route.GENERATE_TOKENS.value).respond(
        200, json={"status": True, "data": {"jwtToken": "eyJnew.x.y", "refreshToken": "r2", "feedToken": "f2"}}
    )
    clock = Clock(datetime(2026, 12, 15, 10, 0, tzinfo=IST))
    mgr, http = make_mgr(settings, db, clock)
    await _login(mgr)
    clock.t += timedelta(minutes=5)
    await mgr.watch_once()
    assert mgr.state == BrokerState.REAUTH_REQUIRED and mgr.feed_credentials() is None
    await http.aclose()


def test_invalid_token_message_is_a_session_error():
    from app.smartapi.errors import SessionExpiredError, classify

    err = classify(http_status=200, body=INVALID_TOKEN, text="", route="/rest/secure/angelbroking/user/v1/getRMS")
    assert isinstance(err, SessionExpiredError)
    other = classify(
        http_status=200,
        body={"status": False, "message": "Invalid client ID or MPIN", "errorcode": "AB1007"},
        text="",
        route="/rest/auth/angelbroking/user/v1/loginByPassword",
    )
    assert not isinstance(other, SessionExpiredError)
