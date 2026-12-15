from __future__ import annotations

import logging
from datetime import datetime, timedelta

import httpx
import pytest

from app.smartapi.constants import Route
from app.smartapi.errors import BrokerRejectedError, NotAuthenticatedError, RateLimitedError, SessionExpiredError
from app.smartapi.http_client import SmartApiHttp
from app.smartapi.rate_limiter import RateLimiter, limits_from_settings
from app.smartapi.session import IST, BrokerSessionManager, BrokerState, next_ist_midnight
from tests.conftest import fake_jwt

JWT1, JWT2 = fake_jwt(4102444800), fake_jwt(4102444801)
LOGIN_OK = {
    "status": True,
    "message": "SUCCESS",
    "errorcode": "",
    "data": {"jwtToken": JWT1, "refreshToken": "refresh-token-111", "feedToken": "feed-token-111"},
}
PROFILE_OK = {
    "status": True,
    "message": "SUCCESS",
    "errorcode": "",
    "data": {
        "clientcode": "A123456",
        "name": "Test User",
        "exchanges": ["NSE", "NFO"],
        "products": ["INTRADAY"],
        "lastlogintime": "",
        "brokerid": "B2C",
        "email": "secret@example.com",
        "mobileno": "9999999999",
    },
}
EXPIRED = {"status": False, "message": "Invalid Token", "errorcode": "AG8001", "data": None}


class Clock:
    def __init__(self, t: datetime) -> None:
        self.t = t

    def __call__(self) -> datetime:
        return self.t


def make_mgr(settings, db, clock=None):
    limiter = RateLimiter(limits_from_settings(settings), max_wait=30)
    http = SmartApiHttp(settings, limiter)
    return BrokerSessionManager(settings, http, db, clock=clock or (lambda: datetime.now(tz=IST))), http


async def test_login_sets_authenticated_only_after_profile(settings, db, smartapi):
    login = smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    prof = smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    mgr, http = make_mgr(settings, db)
    events = []

    async def on(e):
        events.append(e)

    mgr.add_listener(on)
    st = await mgr.login(client_code="a123456", pin="1234", totp="123456")
    assert st["state"] == BrokerState.AUTHENTICATED
    assert login.called and prof.called
    sent = login.calls[0].request
    assert sent.headers["X-PrivateKey"] == "TESTAPIKEY1"
    assert sent.headers["X-UserType"] == "USER" and sent.headers["X-SourceID"] == "WEB"
    assert sent.headers["X-ClientPublicIP"] == "203.0.113.10"
    assert "Authorization" not in sent.headers
    assert prof.calls[0].request.headers["Authorization"] == f"Bearer {JWT1}"
    assert events == ["authenticated"]
    # profile exposes no email/mobile
    assert "email" not in st["profile"] and "mobileno" not in st["profile"]
    assert mgr.feed_credentials() == ("A123456", JWT1, "feed-token-111")
    await http.aclose()


async def test_login_rejected_never_reports_connected(settings, db, smartapi):
    smartapi.post(Route.LOGIN.value).respond(
        200, json={"status": False, "message": "Invalid totp", "errorcode": "AB1050", "data": None}
    )
    mgr, http = make_mgr(settings, db)
    with pytest.raises(BrokerRejectedError):
        await mgr.login(client_code="A123456", pin="1234", totp="000000")
    assert mgr.state == BrokerState.AUTH_FAILED
    assert mgr.status()["last_error"]["message"] == "Invalid totp"
    assert mgr.feed_credentials() is None
    await http.aclose()


async def test_login_profile_mismatch_is_rejected(settings, db, smartapi):
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json={"status": True, "data": {"clientcode": "OTHER"}})
    mgr, http = make_mgr(settings, db)
    with pytest.raises(BrokerRejectedError):
        await mgr.login(client_code="A123456", pin="1234", totp="123456")
    assert mgr.state == BrokerState.AUTH_FAILED
    assert mgr.feed_credentials() is None
    await http.aclose()


async def test_api_unavailable_state(settings, db, smartapi):
    smartapi.post(Route.LOGIN.value).mock(side_effect=httpx.ConnectError("boom"))
    mgr, http = make_mgr(settings, db)
    with pytest.raises(Exception):
        await mgr.login(client_code="A123456", pin="1234", totp="123456")
    assert mgr.state == BrokerState.API_UNAVAILABLE
    await http.aclose()


async def test_expired_token_is_refreshed_and_call_retried(settings, db, smartapi):
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    rms = smartapi.get(Route.RMS.value)
    rms.side_effect = [
        httpx.Response(200, json={"status": True, "data": {}}),  # API-key check during login
        httpx.Response(403, json=EXPIRED),
        httpx.Response(200, json={"status": True, "data": {}}),  # session check after the refresh
        httpx.Response(200, json={"status": True, "data": {"net": "100"}}),
    ]
    refresh = smartapi.post(Route.GENERATE_TOKENS.value).respond(
        200,
        json={
            "status": True,
            "data": {"jwtToken": JWT2, "refreshToken": "refresh-token-222", "feedToken": "feed-token-222"},
        },
    )
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    mgr, http = make_mgr(settings, db)
    events = []

    async def on(e):
        events.append(e)

    mgr.add_listener(on)
    await mgr.login(client_code="A123456", pin="1234", totp="123456")
    data = await mgr.call("GET", Route.RMS)
    assert data == {"net": "100"}
    assert refresh.called
    body = refresh.calls[0].request.content
    assert b"refresh-token-111" in body
    assert rms.calls[3].request.headers["Authorization"] == f"Bearer {JWT2}"
    assert mgr.state == BrokerState.AUTHENTICATED
    assert "feed_token_changed" in events
    await http.aclose()


async def test_refresh_failure_requires_reauth(settings, db, smartapi):
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    smartapi.get(Route.RMS.value).mock(
        side_effect=[httpx.Response(200, json={"status": True, "data": {}}), httpx.Response(403, json=EXPIRED)]
    )
    smartapi.post(Route.GENERATE_TOKENS.value).respond(
        200, json={"status": False, "message": "Refresh Token Expired", "errorcode": "AB8051", "data": None}
    )
    mgr, http = make_mgr(settings, db)
    await mgr.login(client_code="A123456", pin="1234", totp="123456")
    with pytest.raises(SessionExpiredError):
        await mgr.call("GET", Route.RMS)
    assert mgr.state == BrokerState.REAUTH_REQUIRED
    assert mgr.feed_credentials() is None
    with pytest.raises(NotAuthenticatedError):
        await mgr.call("GET", Route.RMS)
    await http.aclose()


async def test_midnight_expiry_is_enforced_locally(settings, db, smartapi):
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    rms = smartapi.get(Route.RMS.value).respond(200, json={"status": True, "data": {}})
    clock = Clock(datetime(2026, 12, 15, 23, 50, tzinfo=IST))
    mgr, http = make_mgr(settings, db, clock)
    await mgr.login(client_code="A123456", pin="1234", totp="123456")
    assert mgr.session_expires_at == datetime(2026, 12, 16, 0, 0, tzinfo=IST)
    clock.t = datetime(2026, 12, 16, 0, 0, 5, tzinfo=IST)
    with pytest.raises(SessionExpiredError):
        await mgr.call("GET", Route.RMS)
    assert rms.call_count == 1  # only the login API-key check; nothing sent with an expired session
    assert mgr.state == BrokerState.REAUTH_REQUIRED
    await http.aclose()


async def test_session_survives_restart_and_is_revalidated(settings, db, smartapi):
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    prof = smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    mgr, http = make_mgr(settings, db)
    await mgr.login(client_code="A123456", pin="1234", totp="123456")
    await http.aclose()

    mgr2, http2 = make_mgr(settings, db)
    assert mgr2.state == BrokerState.DISCONNECTED
    calls_before = prof.call_count
    await mgr2.restore()
    assert mgr2.state == BrokerState.AUTHENTICATED
    assert prof.call_count == calls_before + 1  # re-validated with the broker, not assumed
    assert mgr2.feed_credentials() == ("A123456", JWT1, "feed-token-111")
    await http2.aclose()


async def test_restore_of_expired_session_requires_reauth(settings, db, smartapi):
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    clock = Clock(datetime(2026, 12, 15, 10, 0, tzinfo=IST))
    mgr, http = make_mgr(settings, db, clock)
    await mgr.login(client_code="A123456", pin="1234", totp="123456")
    await http.aclose()
    clock2 = Clock(datetime(2026, 12, 16, 9, 0, tzinfo=IST))
    mgr2, http2 = make_mgr(settings, db, clock2)
    await mgr2.restore()
    assert mgr2.state == BrokerState.REAUTH_REQUIRED
    await http2.aclose()


async def test_tokens_encrypted_at_rest(settings, db, smartapi):
    from sqlalchemy import select

    from app.db.models import BrokerSession

    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    mgr, http = make_mgr(settings, db)
    await mgr.login(client_code="A123456", pin="1234", totp="123456")
    async with db() as s:
        row = (await s.execute(select(BrokerSession))).scalar_one()
    for col in (row.jwt_token_enc, row.refresh_token_enc, row.feed_token_enc):
        assert JWT1 not in col and "refresh-token-111" not in col and "feed-token-111" not in col
    await http.aclose()


async def test_tokens_redacted_from_logs(settings, db, smartapi, caplog):
    from app.logging_setup import RedactionFilter

    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    mgr, http = make_mgr(settings, db)
    await mgr.login(client_code="A123456", pin="987654", totp="123456")
    rec = logging.LogRecord(
        "x",
        logging.INFO,
        "",
        0,
        "jwt=%s refresh=%s pin=%s key=%s",
        (JWT1, "refresh-token-111", "987654", "TESTAPIKEY1"),
        None,
    )
    RedactionFilter().filter(rec)
    out = rec.getMessage()
    for secret in (JWT1, "refresh-token-111", "987654", "TESTAPIKEY1"):
        assert secret not in out
    await http.aclose()


def test_next_midnight():
    assert next_ist_midnight(datetime(2026, 12, 15, 23, 59, tzinfo=IST)) == datetime(2026, 12, 16, tzinfo=IST)
    assert next_ist_midnight(datetime(2026, 12, 15, 0, 0, tzinfo=IST)) - datetime(
        2026, 12, 15, tzinfo=IST
    ) == timedelta(days=1)


async def test_login_403_non_json_is_throttling_not_auth_failure(settings, db, smartapi):
    """Seen live: rapid repeated logins get a non-JSON HTTP 403 from Angel One."""
    smartapi.post(Route.LOGIN.value).respond(403, text="<html>Forbidden</html>")
    mgr, http = make_mgr(settings, db)
    with pytest.raises(RateLimitedError):
        await mgr.login(client_code="A123456", pin="1234", totp="123456")
    assert mgr.state == BrokerState.DISCONNECTED
    assert "too many logins" in mgr.last_error["message"]
    await http.aclose()
