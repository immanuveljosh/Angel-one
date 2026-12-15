"""Angel One connection API (/api/broker/angelone/*): credential storage, connect, test-connection,
disconnect, reconnect, status and profile. SmartAPI REST is mocked with respx; the WebSocket probe is
replaced by a stub so nothing leaves the machine."""

from __future__ import annotations

import json

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

from app.db.models import BrokerCredential
from app.main import create_app
from app.smartapi.constants import Route
from app.smartapi.ws_probe import probe_market_ws
from tests.conftest import fake_jwt
from tests.test_api import sign_in
from tests.test_session import LOGIN_OK, PROFILE_OK

API_KEY = "Kx9TestKey42"
PIN = "4321"
SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
P = "/api/broker/angelone"


@pytest.fixture
def client(db, monkeypatch):
    app = create_app()
    with TestClient(app, base_url="http://testserver") as c:
        cont = c.app.state.container

        async def no_feed() -> None:
            return None

        # Keep the real market/order feeds off the network in tests.
        monkeypatch.setattr(cont.feed, "restart", no_feed)
        monkeypatch.setattr(cont.feed, "start", lambda: None)
        monkeypatch.setattr(cont.order_feed, "start", lambda: None)
        monkeypatch.setattr(cont.order_feed, "stop", no_feed)
        csrf = sign_in(c)
        c.headers["X-CSRF-Token"] = csrf
        yield c


def save_all(c: TestClient) -> dict:
    r = c.put(
        f"{P}/credentials",
        json={"api_key": f" {API_KEY} ", "client_code": "a123456", "pin": PIN, "totp_secret": SECRET.lower()},
    )
    assert r.status_code == 200, r.text
    return r.json()


def assert_no_secrets(text: str) -> None:
    for secret in (API_KEY, PIN, SECRET, LOGIN_OK["data"]["jwtToken"], "refresh-token-111", "feed-token-111"):
        assert secret not in text, f"secret leaked: {secret[:6]}…"


def test_credentials_saved_encrypted_and_masked(client, db):
    view = save_all(client)
    assert view["complete"] is True
    assert view["api_key"] == {"configured": True, "masked": "****42", "source": "stored"}
    assert view["client_code"]["masked"] == "A1***56"
    assert view["pin"] == {"configured": True, "masked": "••••", "source": None}
    assert view["totp_secret"]["masked"] == "configured"
    assert_no_secrets(json.dumps(view))
    assert_no_secrets(client.get(f"{P}/credentials").text)
    # encrypted at rest
    import asyncio

    async def row():
        async with db() as s:
            return (await s.execute(select(BrokerCredential))).scalar_one()

    r = asyncio.run(row())
    for enc in (r.api_key_enc, r.pin_enc, r.totp_secret_enc):
        assert enc and API_KEY not in enc and SECRET not in enc and enc != PIN
    # stored key takes effect at runtime
    assert client.app.state.container.http.base_headers()["X-PrivateKey"] == API_KEY


def test_credential_validation(client):
    assert client.put(f"{P}/credentials", json={"pin": "1234"}).status_code == 400  # client code required first
    assert client.put(f"{P}/credentials", json={"client_code": "A1", "pin": "1234"}).status_code == 400
    assert client.put(f"{P}/credentials", json={"client_code": "A123456", "totp_secret": "123456"}).status_code == 400
    assert client.put(f"{P}/credentials", json={"client_code": "A123456", "pin": "12ab"}).status_code == 400
    assert client.put(f"{P}/credentials", json={"client_code": "A123456", "api_key": "has space"}).status_code == 400


def test_partial_update_keeps_other_values(client):
    save_all(client)
    v = client.put(f"{P}/credentials", json={"pin": "9999"}).json()
    assert v["complete"] is True and v["api_key"]["masked"] == "****42"


def test_connect_requires_saved_credentials(client):
    r = client.post(f"{P}/connect")
    # conftest provides SMARTAPI_API_KEY via the environment, so only the stored fields are missing
    assert r.status_code == 400 and "client_code, pin, totp_secret" in r.json()["message"]


def test_connect_success_uses_saved_credentials_and_server_totp(client, smartapi):
    save_all(client)
    login = smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    r = client.post(f"{P}/connect")
    assert r.status_code == 200, r.text
    st = r.json()
    assert st["state"] == "AUTHENTICATED" and st["state_label"] == "Authenticated" and st["authenticated"] is True
    # feeds are stubbed off in these tests, so the overall connection is still settling, not CONNECTED
    assert st["connection_state"] == "CONNECTING" and st["connected"] is False
    assert st["client_code"] == "A1***56" and st["user_name"] == "Test User" and st["authenticated_at"]
    assert st["api_key_verified_at"]
    assert_no_secrets(r.text)
    req = login.calls.last.request
    body = json.loads(req.content)
    assert body["clientcode"] == "A123456" and body["password"] == PIN
    totp = pyotp.TOTP(SECRET)
    assert any(totp.verify(body["totp"], valid_window=1) for _ in [0])
    assert req.headers["X-PrivateKey"] == API_KEY


def test_connect_rejected_is_auth_failed_never_connected(client, smartapi):
    save_all(client)
    smartapi.post(Route.LOGIN.value).respond(
        200, json={"status": False, "message": "Invalid totp", "errorcode": "AB1050", "data": None}
    )
    r = client.post(f"{P}/connect")
    assert r.status_code == 502 and r.json()["message"] == "Invalid totp"
    st = client.get(f"{P}/status").json()
    assert st["state"] == "AUTH_FAILED" and st["state_label"] == "Authentication failed" and st["connected"] is False
    assert st["connection_state"] == "AUTHENTICATION_FAILED" and st["authenticated"] is False
    assert st["last_error"]["code"] == "AB1050"


def test_test_connection_reports_rest_and_websocket_separately(client, smartapi, monkeypatch):
    save_all(client)
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)

    async def ws_fail(url, **kw):
        assert kw["feed_token"] == "feed-token-111" and kw["api_key"] == API_KEY
        return {
            "ok": False,
            "handshake": False,
            "heartbeat": False,
            "error": "handshake rejected: HTTP 401",
            "duration_ms": 5,
        }

    monkeypatch.setattr("app.api.angelone_routes.probe_market_ws", ws_fail)
    r = client.post(f"{P}/test-connection").json()
    assert r["rest"] == "passed" and r["websocket"] == "failed" and r["ok"] is False
    assert [s["name"] for s in r["steps"]][:3] == ["credentials", "authenticate", "api_key"]
    assert [s["status"] for s in r["steps"]] == ["passed"] * 6 + ["failed"]
    assert_no_secrets(json.dumps(r))

    async def ws_ok(url, **kw):
        return {"ok": True, "handshake": True, "heartbeat": True, "handshake_ms": 40, "pong_ms": 12, "duration_ms": 60}

    monkeypatch.setattr("app.api.angelone_routes.probe_market_ws", ws_ok)
    r = client.post(f"{P}/test-connection").json()
    assert r["ok"] is True and r["rest"] == "passed" and r["websocket"] == "passed"
    assert r["status"]["authenticated"] is True


INVALID_KEY = {"success": False, "message": "Invalid API Key", "errorCode": "AG8004", "data": ""}


def test_invalid_api_key_is_auth_failed_even_though_login_succeeds(client, smartapi):
    """Angel One accepts loginByPassword/getProfile with a wrong X-PrivateKey; only getRMS rejects it (AG8004)."""
    save_all(client)
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    smartapi.get(Route.RMS.value).respond(200, json=INVALID_KEY)
    r = client.post(f"{P}/connect")
    assert r.status_code == 502 and "Invalid API Key" in r.json()["message"]
    st = client.get(f"{P}/status").json()
    assert st["state"] == "AUTH_FAILED" and st["connected"] is False and st["last_error"]["code"] == "AG8004"
    assert st["authenticated_at"] is None and st["api_key_verified_at"] is None

    r = client.post(f"{P}/test-connection").json()
    by = {s["name"]: s["status"] for s in r["steps"]}
    assert by["authenticate"] == "passed" and by["api_key"] == "failed" and by["profile"] == "skipped"
    assert r["ok"] is False and r["rest"] == "failed" and r["websocket"] == "skipped"
    assert r["status"]["connected"] is False


def test_test_connection_stops_at_first_failure(client, smartapi):
    r = client.post(f"{P}/test-connection").json()
    assert r["steps"][0]["status"] == "failed" and {s["status"] for s in r["steps"][1:]} == {"skipped"}
    save_all(client)
    smartapi.post(Route.LOGIN.value).respond(
        200, json={"status": False, "message": "Invalid Password", "errorcode": "AB1000", "data": None}
    )
    r = client.post(f"{P}/test-connection").json()
    assert r["rest"] == "failed" and r["websocket"] == "skipped"
    assert r["steps"][1]["status"] == "failed" and "AB1000" in r["steps"][1]["detail"]


def test_profile_disconnect_and_reconnect(client, smartapi):
    save_all(client)
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK | {"data": PROFILE_OK["data"] | {"email": "x@y.z"}})
    smartapi.post(Route.LOGOUT.value).respond(200, json={"status": True, "message": "SUCCESS", "data": ""})
    assert client.get(f"{P}/profile").status_code == 409  # not connected
    client.post(f"{P}/connect")
    prof = client.get(f"{P}/profile").json()
    assert prof["client_code"] == "A1***56" and prof["exchanges"] == ["NSE", "NFO"] and "email" not in prof
    st = client.post(f"{P}/disconnect").json()
    assert st["state"] == "DISCONNECTED" and st["connected"] is False and st["authenticated_at"] is None
    # reconnect with no session -> fresh login using saved credentials
    st = client.post(f"{P}/reconnect").json()
    assert st["authenticated"] is True


def test_reconnect_renews_expired_token_via_refresh(client, smartapi):
    save_all(client)
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    jwt2 = fake_jwt(4102444801)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    ok = {"status": True, "data": {}}
    smartapi.get(Route.RMS.value).mock(
        side_effect=[
            __import__("httpx").Response(200, json=ok),  # login: key + session check
            # reconnect re-validates with getRMS; Angel One answers a dead token like this (seen live)
            __import__("httpx").Response(
                200, json={"status": False, "message": "Invalid Token", "errorcode": "AB1007"}
            ),
            __import__("httpx").Response(200, json=ok),  # check inside the refresh
            __import__("httpx").Response(200, json=ok),  # retried call
        ]
    )
    gen = smartapi.post(Route.GENERATE_TOKENS.value).respond(
        200, json={"status": True, "data": {"jwtToken": jwt2, "refreshToken": "r2", "feedToken": "feed-token-111"}}
    )
    client.post(f"{P}/connect")
    st = client.post(f"{P}/reconnect").json()
    assert gen.called and st["authenticated"] is True


def test_credential_changes_revoke_the_session_at_angel_one(client, smartapi):
    """Any real change (key, client code, PIN, TOTP secret) logs out at Angel One with the OLD key first
    (a JWT only works with the key it was issued for); re-saving identical values keeps the session."""
    save_all(client)
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    logout = smartapi.post(Route.LOGOUT.value).respond(200, json={"status": True, "message": "SUCCESS", "data": ""})
    for change in ({"pin": "9999"}, {"totp_secret": "KRSXG5CTMVRXEZLU"}, {"api_key": "Another1Key"}):
        assert client.post(f"{P}/connect").json()["authenticated"] is True
        # same values again: nothing changed, session kept, no logout
        client.put(f"{P}/credentials", json={"pin": PIN, "api_key": API_KEY, "client_code": "A123456"})
        assert client.get(f"{P}/status").json()["authenticated"] is True
        calls_before = logout.call_count
        client.put(f"{P}/credentials", json=change)
        st = client.get(f"{P}/status").json()
        assert st["authenticated"] is False and st["state"] == "REAUTH_REQUIRED"
        assert st["connection_state"] == "REAUTHENTICATION_REQUIRED"
        assert "credentials changed" in st["last_error"]["message"]
        assert logout.call_count == calls_before + 1
        assert logout.calls.last.request.headers["X-PrivateKey"] == API_KEY  # old key used to revoke
        save_all(client)  # restore the original values for the next round


def test_invalid_credentials_are_rejected_before_the_session_is_touched(client, smartapi):
    save_all(client)
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    logout = smartapi.post(Route.LOGOUT.value).respond(200, json={"status": True, "data": ""})
    client.post(f"{P}/connect")
    assert client.put(f"{P}/credentials", json={"pin": "12ab"}).status_code == 400
    assert client.get(f"{P}/status").json()["authenticated"] is True and not logout.called


def test_credentials_clear(client):
    save_all(client)
    v = client.delete(f"{P}/credentials").json()
    assert v["complete"] is False and v["client_code"]["configured"] is False and v["pin"]["configured"] is False
    # the stored key is gone; the environment key (from conftest) is used again
    assert v["api_key"]["source"] == "environment"
    assert client.app.state.container.http.base_headers()["X-PrivateKey"] == "TESTAPIKEY1"


async def test_ws_probe_requires_pong_and_reports_rejection():
    class FakeWS:
        def __init__(self, replies):
            self.replies = list(replies)
            self.sent = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def send(self, m):
            self.sent.append(m)

        async def recv(self):
            return self.replies.pop(0)

    ws = FakeWS(["pong"])
    seen = {}

    def connect_ok(url, **kw):
        seen.update(kw["additional_headers"])
        return ws

    r = await probe_market_ws(
        "wss://x", api_key="K", client_code="C", jwt_token="J", feed_token="F", connect=connect_ok
    )
    assert r["ok"] and r["heartbeat"] and ws.sent == ["ping"]
    assert seen == {"Authorization": "Bearer J", "x-api-key": "K", "x-client-code": "C", "x-feed-token": "F"}

    def connect_rejected(url, **kw):
        raise InvalidStatus(Response(401, "Unauthorized", __import__("websockets").datastructures.Headers()))

    r = await probe_market_ws(
        "wss://x", api_key="K", client_code="C", jwt_token="J", feed_token="F", connect=connect_rejected
    )
    assert r["ok"] is False and r["http_status"] == 401 and "401" in r["error"]

    class Silent(FakeWS):
        async def recv(self):
            import asyncio

            await asyncio.sleep(5)

    r = await probe_market_ws(
        "wss://x",
        api_key="K",
        client_code="C",
        jwt_token="J",
        feed_token="F",
        connect=lambda u, **k: Silent([]),
        timeout_s=0.2,
    )
    assert r["ok"] is False and r["handshake"] is True and r["heartbeat"] is False and "timeout" in r["error"]
