"""HTTP + browser WebSocket API tests (real FastAPI app, real lifespan, mocked SmartAPI)."""

from __future__ import annotations

import orjson
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.main import create_app
from app.services.instruments import InstrumentService
from tests.conftest import OWNER_PASSWORD
from tests.test_instruments import NIFTY_CE, NIFTY_IDX


@pytest.fixture
def client(db):
    app = create_app()
    with TestClient(app, base_url="http://testserver") as c:
        yield c


def sign_in(c: TestClient) -> str:
    r = c.post("/api/auth/login", json={"username": "owner", "password": OWNER_PASSWORD})
    assert r.status_code == 200, r.text
    return c.cookies["nt_csrf"]


def test_health_endpoints(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    r = client.get("/readyz")
    assert r.status_code == 503 and r.json()["checks"]["instruments"] == "not_loaded"


def test_everything_requires_owner_session(client):
    for path in (
        "/api/broker/status",
        "/api/market/dashboard",
        "/api/account/funds",
        "/api/diagnostics",
        "/api/options/chain",
        "/api/watchlist",
    ):
        assert client.get(path).status_code == 401, path


def test_owner_login_cookie_flags_and_csrf(client):
    r = client.post("/api/auth/login", json={"username": "owner", "password": "wrong"})
    assert r.status_code == 401
    r = client.post("/api/auth/login", json={"username": "owner", "password": OWNER_PASSWORD})
    assert r.status_code == 200
    set_cookie = "; ".join(r.headers.get_list("set-cookie")).lower()
    assert "nt_session=" in set_cookie and "httponly" in set_cookie and "samesite=strict" in set_cookie
    csrf = client.cookies["nt_csrf"]
    # state-changing request without CSRF header is refused
    assert client.post("/api/broker/logout").status_code == 403
    assert client.post("/api/broker/logout", headers={"X-CSRF-Token": "nope"}).status_code == 403
    assert client.post("/api/broker/logout", headers={"X-CSRF-Token": csrf}).status_code == 200


def test_login_throttle(client):
    from app.security.auth import throttle

    throttle._fail.clear()
    for _ in range(5):
        client.post("/api/auth/login", json={"username": "owner", "password": "bad"})
    r = client.post("/api/auth/login", json={"username": "owner", "password": OWNER_PASSWORD})
    assert r.status_code == 429
    throttle._fail.clear()


def test_broker_not_connected_is_explicit(client):
    sign_in(client)
    st = client.get("/api/broker/status").json()
    assert st["state"] == "DISCONNECTED" and st["profile"] is None
    r = client.get("/api/account/funds")
    assert r.status_code == 409
    body = r.json()
    assert body["error"] == "NotAuthenticatedError" and body["broker_state"] == "DISCONNECTED"


async def _seed(db, settings):
    await InstrumentService(settings, db).sync(orjson.dumps([NIFTY_IDX, NIFTY_CE]))


def test_order_endpoints_disabled_by_default(client, db, settings):
    import asyncio

    asyncio.get_event_loop_policy()
    client.portal.call(_seed, db, settings)  # run in the app's event loop
    csrf = sign_in(client)
    assert client.get("/api/orders/trading-status").json()["order_routing_allowed"] is False
    payload = {
        "tradingsymbol": "NIFTY29DEC2630000CE",
        "symboltoken": "35235",
        "exchange": "NFO",
        "transactiontype": "BUY",
        "ordertype": "LIMIT",
        "producttype": "CARRYFORWARD",
        "quantity": 65,
        "price": "10.05",
    }
    r = client.post("/api/orders/place", json=payload, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400 and "Idempotency-Key" in r.json()["message"]
    r = client.post(
        "/api/orders/place", json=payload, headers={"X-CSRF-Token": csrf, "Idempotency-Key": "abcdef123456"}
    )
    assert r.status_code == 403 and r.json()["error"] == "TradingDisabledError"
    r = client.post("/api/orders/validate", json=payload | {"quantity": 10}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400 and "lot size" in r.json()["message"]
    audit = client.get("/api/audit").json()
    assert any(a["action"] == "order.place" and a["outcome"] == "blocked" for a in audit)


def test_diagnostics_contains_no_secrets(client, settings):
    sign_in(client)
    r = client.get("/api/diagnostics")
    assert r.status_code == 200
    text = r.text
    for secret in (
        "TESTAPIKEY1",
        settings.app_session_secret.get_secret_value(),
        settings.credentials_encryption_key.get_secret_value(),
        OWNER_PASSWORD,
    ):
        assert secret not in text
    d = r.json()
    assert d["trading"]["order_routing_allowed"] is False
    assert d["market_feed"]["state"] == "STOPPED"


def test_browser_ws_requires_ticket_and_origin(client, db, settings):
    client.portal.call(_seed, db, settings)
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws/market?ticket=bogus") as ws:
            ws.receive_text()
    assert exc.value.code == 4401
    csrf = sign_in(client)
    ticket = client.post("/api/auth/ws-ticket", headers={"X-CSRF-Token": csrf}).json()["ticket"]
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(f"/ws/market?ticket={ticket}", headers={"origin": "https://evil.example"}) as ws:
            ws.receive_text()
    assert exc.value.code == 4403
    ticket = client.post("/api/auth/ws-ticket", headers={"X-CSRF-Token": csrf}).json()["ticket"]
    with client.websocket_connect(f"/ws/market?ticket={ticket}", headers={"origin": "http://localhost:3000"}) as ws:
        status = orjson.loads(ws.receive_text())
        assert status["type"] == "status" and status["broker_state"] == "DISCONNECTED"
        ws.send_text(
            orjson.dumps(
                {
                    "type": "subscribe",
                    "group": "chain",
                    "items": [
                        {"exch_seg": "NFO", "token": "35235", "mode": "SNAP_QUOTE"},
                        {"exch_seg": "NFO", "token": "424242", "mode": "LTP"},
                    ],
                }
            ).decode()
        )
        msgs = [orjson.loads(ws.receive_text()) for _ in range(2)]
        types = {m["type"] for m in msgs}
        assert "subscribed" in types
        err = next(m for m in msgs if m["type"] == "error")
        assert err["items"] == ["NFO:424242"]
        assert next(m for m in msgs if m["type"] == "subscribed")["count"] == 1
    # ticket is single-use
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/market?ticket={ticket}") as ws:
            ws.receive_text()


def test_option_chain_endpoint_without_broker(client, db, settings):
    client.portal.call(_seed, db, settings)
    sign_in(client)
    r = client.get("/api/options/expiries?underlying=NIFTY")
    assert r.status_code == 200 and r.json()["expiries"] == ["2026-12-29"]
    r = client.get("/api/options/chain?underlying=NIFTY")
    assert r.status_code == 200
    body = r.json()
    assert body["atm_strike"] is None and body["spot"]["quote"] is None
    assert body["rows"][0]["ce"]["quote"] is None  # DATA UNAVAILABLE, never fabricated
    assert client.get("/api/options/chain?underlying=FOO").status_code == 400


def test_security_headers(client):
    r = client.get("/healthz")
    assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
