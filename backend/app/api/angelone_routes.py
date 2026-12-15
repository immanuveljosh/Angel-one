"""Angel One broker connection API: credentials, connect/test/disconnect/reconnect, status, profile.

All endpoints require the website owner session (cookie + CSRF for state-changing requests).
No response ever contains the JWT, refresh token, feed token, PIN, TOTP secret or full API key.
This module reuses the single BrokerSessionManager; it is not a second authentication system.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.deps import get_container
from app.container import Container
from app.security.auth import current_user
from app.smartapi.constants import Route
from app.smartapi.credentials import mask
from app.smartapi.errors import InputError, SmartApiError
from app.smartapi.session import BrokerState
from app.smartapi.ws_probe import probe_market_ws

router = APIRouter(prefix="/api/broker/angelone", tags=["broker-angelone"])
IST = ZoneInfo("Asia/Kolkata")

# Authentication state (does Angel One accept our session?) - independent of network health.
AUTH_LABELS: dict[str, str] = {
    BrokerState.DISCONNECTED: "Not logged in",
    BrokerState.CONNECTING: "Logging in",
    BrokerState.AUTHENTICATED: "Authenticated",
    BrokerState.AUTH_FAILED: "Authentication failed",
    BrokerState.TOKEN_EXPIRED: "Renewing access token",
    BrokerState.REAUTH_REQUIRED: "Reauthentication required",
    BrokerState.API_UNAVAILABLE: "Not verified (API unreachable)",
}
# Overall connection (authentication + REST + both WebSockets), see Container.connection_status.
CONNECTION_LABELS: dict[str, str] = {
    "DISCONNECTED": "Disconnected",
    "CONNECTING": "Connecting",
    "CONNECTED": "Connected",
    "DEGRADED": "Degraded",
    "REAUTHENTICATION_REQUIRED": "Reauthentication required",
    "AUTHENTICATION_FAILED": "Authentication failed",
}
ConnectionState = Literal[
    "DISCONNECTED", "CONNECTING", "CONNECTED", "DEGRADED", "REAUTHENTICATION_REQUIRED", "AUTHENTICATION_FAILED"
]


# ------------------------------------------------------------------------------------------------ models
class CredentialsIn(BaseModel):
    """Partial update: omitted/empty fields keep their stored value."""

    api_key: str | None = Field(default=None, max_length=128)
    client_code: str | None = Field(default=None, max_length=32)
    pin: str | None = Field(default=None, max_length=12)
    totp_secret: str | None = Field(default=None, max_length=128)


class CredentialField(BaseModel):
    configured: bool
    masked: str | None
    source: str | None = None


class CredentialsOut(BaseModel):
    api_key: CredentialField
    client_code: CredentialField
    pin: CredentialField
    totp_secret: CredentialField
    complete: bool
    updated_at: str | None


class FeedStatus(BaseModel):
    state: str
    connected_for_s: float | None
    last_message_age_s: float | None
    last_pong_age_s: float | None
    stale: bool
    reconnects: int
    last_error: str | None


class WebSocketStatus(BaseModel):
    market_feed: FeedStatus
    order_feed: FeedStatus
    auto_index_subscriptions: bool
    subscriptions: int
    duplicate_requests_skipped: int


class RestStatus(BaseModel):
    reachable: bool | None
    last_ok_at: str | None
    last_failure_at: str | None


class LoginGuard(BaseModel):
    consecutive_failures: int
    max_consecutive_failures: int
    blocked_until: str | None
    next_attempt_at: str | None
    in_progress: bool


class StatusOut(BaseModel):
    broker: str
    # overall verdict (authentication + network)
    connection_state: ConnectionState
    connection_label: str
    degraded_reasons: list[str]
    connected: bool  # connection_state == CONNECTED
    # authentication, independent of network health
    state: str
    state_label: str
    authenticated: bool
    client_code: str | None
    user_name: str | None
    authenticated_at: str | None
    session_expires_at: str | None
    seconds_to_session_expiry: int | None
    jwt_expires_at: str | None
    last_validated_at: str | None
    state_changed_at: str
    last_error: dict[str, Any] | None
    api_key_configured: bool
    api_key_source: str | None
    api_key_verified_at: str | None
    credentials_complete: bool
    header_warnings: list[str]
    login_guard: LoginGuard
    # connectivity
    api_reachable: bool | None
    rest: RestStatus
    websocket: WebSocketStatus


class ProfileOut(BaseModel):
    client_code: str | None
    name: str | None
    broker_id: str | None
    exchanges: list[str]
    products: list[str]
    last_login_time: str | None
    fetched_at: str


class TestStep(BaseModel):
    name: str
    status: Literal["passed", "failed", "skipped"]
    detail: str
    duration_ms: float | None = None
    data: dict[str, Any] | None = None


class TestConnectionOut(BaseModel):
    ok: bool
    rest: Literal["passed", "failed", "skipped"]
    websocket: Literal["passed", "failed", "skipped"]
    steps: list[TestStep]
    status: StatusOut


# ------------------------------------------------------------------------------------------------ helpers
def _feed_status(snap: dict[str, Any]) -> FeedStatus:
    return FeedStatus(
        state=str(snap["state"]),
        connected_for_s=snap.get("connected_for_s"),
        last_message_age_s=snap.get("last_message_age_s"),
        last_pong_age_s=snap.get("last_pong_age_s"),
        stale=bool(snap.get("stale")),
        reconnects=int(snap.get("reconnect_count") or 0),
        last_error=snap.get("last_error"),
    )


async def build_status(c: Container) -> StatusOut:
    st = c.session.status()
    conn = c.connection_status()
    fs = c.feed.snapshot()
    profile = st.get("profile") or {}
    return StatusOut(
        broker="Angel One",
        connection_state=conn["connection_state"],
        connection_label=CONNECTION_LABELS[conn["connection_state"]],
        degraded_reasons=conn["degraded_reasons"],
        connected=conn["connection_state"] == "CONNECTED",
        state=st["state"],
        state_label=AUTH_LABELS.get(st["state"], st["state"]),
        authenticated=c.session.is_authenticated,
        client_code=st["client_code"],
        user_name=profile.get("name"),
        authenticated_at=st["authenticated_at"],
        session_expires_at=st["session_expires_at"],
        seconds_to_session_expiry=st["seconds_to_session_expiry"],
        jwt_expires_at=st["jwt_expires_at"],
        last_validated_at=st["last_validated_at"],
        state_changed_at=st["state_changed_at"],
        last_error=st["last_error"],
        api_key_configured=st["api_key_configured"],
        api_key_source=st["api_key_source"],
        api_key_verified_at=st["api_key_verified_at"],
        credentials_complete=not await c.credentials.missing(),
        header_warnings=st["header_warnings"],
        login_guard=LoginGuard(**st["login_guard"]),
        api_reachable=st["api_reachable"],
        rest=RestStatus(
            reachable=st["api_reachable"],
            last_ok_at=st["last_rest_ok_at"],
            last_failure_at=st["last_rest_failure_at"],
        ),
        websocket=WebSocketStatus(
            market_feed=_feed_status(fs),
            order_feed=_feed_status(c.order_feed.snapshot()),
            auto_index_subscriptions=c.settings.ws_auto_subscribe_indices,
            subscriptions=int(fs.get("subscriptions") or 0),
            duplicate_requests_skipped=int(fs.get("duplicate_requests_skipped") or 0),
        ),
    )


def _profile_out(data: dict[str, Any]) -> ProfileOut:
    def as_list(v: Any) -> list[str]:
        return [str(x) for x in v] if isinstance(v, list) else []

    return ProfileOut(
        client_code=mask(str(data.get("clientcode") or "")),
        name=data.get("name"),
        broker_id=data.get("brokerid"),
        exchanges=as_list(data.get("exchanges")),
        products=as_list(data.get("products")),
        last_login_time=data.get("lastlogintime"),
        fetched_at=datetime.now(tz=IST).isoformat(),
    )


def _err(exc: Exception) -> str:
    if isinstance(exc, SmartApiError):
        d = exc.to_dict()
        code = f" [{d['code']}]" if d.get("code") else ""
        http = f" (HTTP {d['http_status']})" if d.get("http_status") else ""
        return f"{d['error']}: {d['message']}{code}{http}"
    return f"{type(exc).__name__}: {exc}"


async def _require_complete(c: Container) -> None:
    missing = await c.credentials.missing()
    if missing:
        raise InputError(f"save these credentials first: {', '.join(missing)}")


# ------------------------------------------------------------------------------------------------ routes
@router.get("/credentials", response_model=CredentialsOut)
async def get_credentials(c: Container = Depends(get_container), _u: str = Depends(current_user)) -> Any:
    return await c.credentials.view()


@router.put("/credentials", response_model=CredentialsOut)
async def save_credentials(
    body: CredentialsIn, c: Container = Depends(get_container), user: str = Depends(current_user)
) -> Any:
    fields = {
        "api_key": body.api_key or None,
        "client_code": body.client_code or None,
        "pin": body.pin or None,
        "totp_secret": body.totp_secret or None,
    }
    changed = await c.credentials.changed_fields(**fields)  # validates before anything else happens
    if changed and c.session.has_session_tokens:
        # Revoke the current session at Angel One while the old API key is still in place (a JWT only
        # works with the key it was issued for), then require a fresh login with the new values.
        await c.session.logout(
            actor=user,
            reason="credentials_changed",
            end_state=BrokerState.REAUTH_REQUIRED,
            message=f"credentials changed ({', '.join(changed)}); connect again to use them",
        )
    view = await c.credentials.save(**fields, actor=user)
    if changed:
        c.session.reset_login_guard()
    return view


@router.delete("/credentials", response_model=CredentialsOut)
async def clear_credentials(c: Container = Depends(get_container), user: str = Depends(current_user)) -> Any:
    if c.session.has_session_tokens:
        await c.session.logout(
            actor=user,
            reason="credentials_removed",
            message="saved credentials were removed; the session was logged out",
        )
    view = await c.credentials.clear(actor=user)
    c.session.reset_login_guard()
    return view


@router.get("/status", response_model=StatusOut)
async def status(c: Container = Depends(get_container), _u: str = Depends(current_user)) -> StatusOut:
    return await build_status(c)


@router.post("/connect", response_model=StatusOut)
async def connect(c: Container = Depends(get_container), user: str = Depends(current_user)) -> StatusOut:
    """Log in with the saved credentials (TOTP generated server-side), validated via getProfile."""
    await _require_complete(c)
    await c.session.login_with_stored_credentials(actor=user)
    return await build_status(c)


@router.post("/disconnect", response_model=StatusOut)
async def disconnect(c: Container = Depends(get_container), user: str = Depends(current_user)) -> StatusOut:
    await c.session.logout(actor=user)
    return await build_status(c)


@router.post("/reconnect", response_model=StatusOut)
async def reconnect(c: Container = Depends(get_container), user: str = Depends(current_user)) -> StatusOut:
    """Re-validate the current session (renewing tokens if expired); if that is impossible, log in again
    with the saved credentials. Then restart the WebSocket connections. One attempt only - no loops."""
    renewed = False
    if c.session.feed_credentials() is not None or c.session.state in (
        BrokerState.API_UNAVAILABLE,
        BrokerState.TOKEN_EXPIRED,
    ):
        await c.session.revalidate()
        renewed = c.session.is_authenticated
    if not renewed:
        await _require_complete(c)
        await c.session.login_with_stored_credentials(actor=user)
    else:
        await c.feed.restart()
        await c.order_feed.stop()
        c.order_feed.start()
    return await build_status(c)


@router.get("/profile", response_model=ProfileOut)
async def profile(c: Container = Depends(get_container), _u: str = Depends(current_user)) -> ProfileOut:
    data = await c.session.call("GET", Route.PROFILE)
    return _profile_out(data if isinstance(data, dict) else {})


@router.post("/test-connection", response_model=TestConnectionOut)
async def test_connection(c: Container = Depends(get_container), user: str = Depends(current_user)) -> Any:
    """Genuine end-to-end check against Angel One. Each step reports what actually happened."""
    steps: list[TestStep] = []

    def skip(*names: str) -> None:
        for n in names:
            steps.append(TestStep(name=n, status="skipped", detail="skipped because an earlier step failed"))

    remaining = ["authenticate", "api_key", "profile", "session", "feed_token", "websocket"]

    # 1. credentials
    missing = await c.credentials.missing()
    if missing:
        steps.append(TestStep(name="credentials", status="failed", detail=f"missing: {', '.join(missing)}"))
        skip(*remaining)
        return TestConnectionOut(
            ok=False, rest="failed", websocket="skipped", steps=steps, status=await build_status(c)
        )
    steps.append(
        TestStep(name="credentials", status="passed", detail="API key, client code, PIN and TOTP secret saved")
    )

    # 2. authenticate (fresh login with a server-generated TOTP)
    t = time.perf_counter()
    try:
        await c.session.login_with_stored_credentials(actor=user)
        steps.append(
            TestStep(
                name="authenticate",
                status="passed",
                detail="loginByPassword accepted; jwt, refresh and feed tokens received",
                duration_ms=round((time.perf_counter() - t) * 1000, 1),
            )
        )
    except Exception as exc:
        ms = round((time.perf_counter() - t) * 1000, 1)
        if isinstance(exc, SmartApiError) and exc.route == Route.RMS.value:
            # Login itself was accepted; the separate API-key check (getRMS) failed, so the tokens were dropped.
            steps.append(
                TestStep(
                    name="authenticate",
                    status="passed",
                    detail="loginByPassword accepted (tokens discarded because the API key check failed)",
                    duration_ms=ms,
                )
            )
            steps.append(TestStep(name="api_key", status="failed", detail=_err(exc)))
            skip(*remaining[2:])
        else:
            steps.append(TestStep(name="authenticate", status="failed", detail=_err(exc), duration_ms=ms))
            skip(*remaining[1:])
        return TestConnectionOut(
            ok=False, rest="failed", websocket="skipped", steps=steps, status=await build_status(c)
        )
    steps.append(
        TestStep(
            name="api_key",
            status="passed",
            detail="API key accepted by Angel One (getRMS answered; data discarded)",
        )
    )

    # 3. profile (a separate getProfile call with the new token)
    t = time.perf_counter()
    try:
        prof = _profile_out(await c.session.call("GET", Route.PROFILE))
        steps.append(
            TestStep(
                name="profile",
                status="passed",
                detail=f"getProfile returned {prof.client_code}" + (f" ({prof.name})" if prof.name else ""),
                duration_ms=round((time.perf_counter() - t) * 1000, 1),
                data={"exchanges": prof.exchanges, "products": prof.products},
            )
        )
    except Exception as exc:
        steps.append(TestStep(name="profile", status="failed", detail=_err(exc)))
        skip(*remaining[3:])
        return TestConnectionOut(
            ok=False, rest="failed", websocket="skipped", steps=steps, status=await build_status(c)
        )

    # 4. session validity
    st = c.session.status()
    if c.session.is_authenticated:
        steps.append(
            TestStep(
                name="session",
                status="passed",
                detail="session validated (profile client code matches login)",
                data={"jwt_expires_at": st["jwt_expires_at"], "session_expires_at": st["session_expires_at"]},
            )
        )
    else:
        steps.append(TestStep(name="session", status="failed", detail=f"state is {st['state']}"))
        skip(*remaining[4:])
        return TestConnectionOut(
            ok=False, rest="failed", websocket="skipped", steps=steps, status=await build_status(c)
        )

    # 5. feed token
    creds = c.session.feed_credentials()
    if creds is None or not creds[2]:
        steps.append(TestStep(name="feed_token", status="failed", detail="login response contained no feed token"))
        skip("websocket")
        return TestConnectionOut(
            ok=False, rest="passed", websocket="skipped", steps=steps, status=await build_status(c)
        )
    steps.append(TestStep(name="feed_token", status="passed", detail="feed token obtained (not displayed)"))

    # 6. WebSocket V2 handshake + heartbeat on a separate probe connection
    client_code, jwt_token, feed_token = creds
    probe = await probe_market_ws(
        c.settings.smartapi_ws_url,
        api_key=c.api_key.get() or "",
        client_code=client_code,
        jwt_token=jwt_token,
        feed_token=feed_token,
    )
    if probe["ok"]:
        detail = f"handshake accepted in {probe['handshake_ms']} ms; heartbeat pong in {probe['pong_ms']} ms"
    else:
        detail = probe.get("error") or "WebSocket test failed"
    steps.append(
        TestStep(
            name="websocket",
            status="passed" if probe["ok"] else "failed",
            detail=detail,
            duration_ms=probe["duration_ms"],
            data={
                k: v
                for k, v in probe.items()
                if k in ("url", "handshake", "heartbeat", "http_status", "server_messages")
            },
        )
    )
    return TestConnectionOut(
        ok=bool(probe["ok"]),
        rest="passed",
        websocket="passed" if probe["ok"] else "failed",
        steps=steps,
        status=await build_status(c),
    )
