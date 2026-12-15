"""Security checks: secrets never in logs, API responses or a database dump; encryption-key rotation;
startup validation of the key configuration. SmartAPI is mocked with respx (nothing leaves the machine)."""

from __future__ import annotations

import io
import json
import logging
import sqlite3

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.config import Settings, get_settings
from app.logging_setup import RedactionFilter
from app.security import crypto
from app.services.key_rotation import rotate_encryption_key, undecryptable_values
from app.smartapi.constants import Route
from tests.conftest import DB_PATH, fake_jwt
from tests.test_angelone import API_KEY, PIN, SECRET, P, client, save_all  # noqa: F401 - fixture
from tests.test_session import LOGIN_OK, PROFILE_OK

JWT2 = fake_jwt(4102444801)
TOKENS = (LOGIN_OK["data"]["jwtToken"], "refresh-token-111", "feed-token-111", JWT2, "refresh-token-222")
PII = (PROFILE_OK["data"]["email"], PROFILE_OK["data"]["mobileno"])
SECRETS = (API_KEY, SECRET, *TOKENS)


def _run_full_flow(c, smartapi, monkeypatch) -> None:
    """Save credentials, connect, refresh tokens, test-connection, fetch profile, log out."""
    save_all(c)
    smartapi.post(Route.LOGIN.value).respond(200, json=LOGIN_OK)
    smartapi.get(Route.PROFILE.value).respond(200, json=PROFILE_OK)
    smartapi.post(Route.GENERATE_TOKENS.value).respond(
        200, json={"status": True, "data": {"jwtToken": JWT2, "refreshToken": "refresh-token-222", "feedToken": "f2"}}
    )
    smartapi.post(Route.LOGOUT.value).respond(200, json={"status": True, "message": "SUCCESS", "data": ""})

    async def ws_ok(url, **kw):
        return {"ok": True, "handshake": True, "heartbeat": True, "handshake_ms": 4, "pong_ms": 1, "duration_ms": 5}

    monkeypatch.setattr("app.api.angelone_routes.probe_market_ws", ws_ok)
    assert c.post(f"{P}/connect").status_code == 200
    cont = c.app.state.container
    c.portal.call(cont.session._refresh_tokens)
    assert c.post(f"{P}/test-connection").json()["ok"] is True


def test_secrets_never_reach_the_log_output(client, smartapi, monkeypatch):  # noqa: F811
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)  # same filter as the production handler (configure_logging)
    handler.addFilter(RedactionFilter())
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    for name in ("httpx", "httpcore", "app"):
        logging.getLogger(name).setLevel(logging.DEBUG)
    try:
        _run_full_flow(client, smartapi, monkeypatch)
        client.post(f"{P}/disconnect")
        # an exception carrying a token, and an access-log line with a one-time WebSocket ticket
        try:
            raise RuntimeError(f"boom Authorization: Bearer {TOKENS[0]}")
        except RuntimeError:
            logging.getLogger("app.test").exception("failure with token")
        logging.getLogger("uvicorn.access").info('%s - "GET %s"', "127.0.0.1", "/ws/market?ticket=OneTimeTicket123")
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)
    out = buf.getvalue()
    assert "loginByPassword" in out or "broker state" in out  # the flow really logged something
    for s in (*SECRETS, PIN + '"', "OneTimeTicket123"):
        assert s not in out, f"secret leaked to logs: {s[:6]}…"


def test_api_responses_never_contain_secrets_or_tokens(client, smartapi, monkeypatch):  # noqa: F811
    _run_full_flow(client, smartapi, monkeypatch)
    bodies = [
        client.get(path).text
        for path in (
            f"{P}/status",
            f"{P}/credentials",
            f"{P}/profile",
            "/api/broker/status",
            "/api/broker/profile",
            "/api/diagnostics",
        )
    ]
    bodies.append(client.post(f"{P}/reconnect").text)
    bodies.append(client.post(f"{P}/disconnect").text)
    blob = "\n".join(bodies)
    for s in (*SECRETS, *PII):
        assert s not in blob, f"leaked in API response: {s[:6]}…"
    assert f'"{PIN}"' not in blob


def test_database_dump_contains_no_plaintext_secrets(client, smartapi, monkeypatch):  # noqa: F811
    """What a database backup contains: no credential, token or profile PII in clear text."""
    _run_full_flow(client, smartapi, monkeypatch)
    con = sqlite3.connect(DB_PATH)
    try:
        dump = "\n".join(con.iterdump())
    finally:
        con.close()
    assert "broker_credentials" in dump and "broker_sessions" in dump
    for s in (*SECRETS, *PII):
        assert s not in dump, f"plaintext in database dump: {s[:6]}…"
    assert f"'{PIN}'" not in dump


def _with_keys(monkeypatch, primary: str, previous: list[str]) -> None:
    s = get_settings().model_copy(
        update={
            "credentials_encryption_key": SecretStr(primary),
            "credentials_encryption_previous_keys": [SecretStr(k) for k in previous],
        }
    )
    monkeypatch.setattr(crypto, "get_settings", lambda: s)


def test_encryption_key_rotation(client, smartapi, monkeypatch, db):  # noqa: F811
    _run_full_flow(client, smartapi, monkeypatch)  # credentials + an active session encrypted with key A
    key_a = get_settings().credentials_encryption_key.get_secret_value()
    key_b = Fernet.generate_key().decode()

    _with_keys(monkeypatch, key_b, [])  # new key without the old one: nothing readable
    problems = client.portal.call(undecryptable_values, db)
    assert any("pin_enc" in p for p in problems) and any("jwt_token_enc" in p for p in problems)

    _with_keys(monkeypatch, key_b, [key_a])  # old key as previous: readable, then re-encrypted
    assert client.portal.call(undecryptable_values, db) == []
    counts = client.portal.call(rotate_encryption_key, db)
    assert counts["broker_credentials"] == 3 and counts["broker_sessions"] >= 3

    _with_keys(monkeypatch, key_b, [])  # old key removed: everything still decrypts
    assert client.portal.call(undecryptable_values, db) == []
    _with_keys(monkeypatch, key_a, [])  # and the old key alone no longer works
    assert client.portal.call(undecryptable_values, db)
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt(Fernet(key_b.encode()).encrypt(b"x").decode())


def _settings(**over) -> Settings:
    base = {
        "app_session_secret": SecretStr("s" * 48),
        "credentials_encryption_key": SecretStr(Fernet.generate_key().decode()),
    }
    return Settings(**(base | over))


def test_key_configuration_is_validated_at_startup():
    with pytest.raises(ValueError, match="not a valid Fernet key"):
        _settings(credentials_encryption_key=SecretStr("too-short"))
    with pytest.raises(ValueError, match="PREVIOUS_KEYS"):
        _settings(credentials_encryption_previous_keys="also-bad")
    k = Fernet.generate_key().decode()
    with pytest.raises(ValueError, match="must differ"):
        _settings(credentials_encryption_key=SecretStr(k), app_session_secret=SecretStr(k))
    with pytest.raises(ValueError, match="WS_STALE_SECONDS"):
        _settings(ws_heartbeat_seconds=25, ws_stale_seconds=20)
    a, b = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    s = _settings(credentials_encryption_previous_keys=f"{a}, {b}")
    assert [x.get_secret_value() for x in s.credentials_encryption_previous_keys] == [a, b]
    assert "Secret" in repr(s.credentials_encryption_previous_keys[0])  # never printed in clear


def test_key_fingerprint_is_not_the_key():
    fp = crypto.key_fingerprint()
    assert len(fp) == 12 and fp not in get_settings().credentials_encryption_key.get_secret_value()
    assert json.dumps(fp)


def test_only_the_active_session_keeps_tokens(client, smartapi, monkeypatch):  # noqa: F811
    """Ended or superseded sessions keep no tokens (Angel One's logout does not revoke every endpoint)."""
    _run_full_flow(client, smartapi, monkeypatch)  # test-connection logs in again -> first session superseded
    client.post(f"{P}/connect")
    con = sqlite3.connect(DB_PATH)
    try:
        rows = con.execute(
            "select active, jwt_token_enc, refresh_token_enc, feed_token_enc from broker_sessions"
        ).fetchall()
    finally:
        con.close()
    assert len(rows) >= 3 and sum(1 for r in rows if r[0]) == 1
    assert all(r[1] == r[2] == r[3] == "" for r in rows if not r[0])
    client.post(f"{P}/disconnect")
    con = sqlite3.connect(DB_PATH)
    try:
        assert con.execute("select count(*) from broker_sessions where jwt_token_enc != ''").fetchone()[0] == 0
    finally:
        con.close()
