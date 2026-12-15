"""Broker session lifecycle (authentication state machine).

Rules implemented (docs, User page):
* Login: POST loginByPassword {clientcode, password(PIN), totp} -> jwtToken, refreshToken, feedToken.
* "The session established via SmartAPI remains active till 12 midnight" -> hard expiry at the next
  00:00 IST after login. Refresh tokens are never used past that point.
* generateTokens {refreshToken} renews jwt/feed tokens within the session.
* A status of AUTHENTICATED is only ever set after getProfile succeeds with the new token.
* Tokens are persisted Fernet-encrypted so the session survives an application restart, and are
  re-validated against the broker on restore before being reported as connected.
* Logins are guarded: one at a time, a minimum gap between attempts, and a cooldown after repeated
  rejections. Nothing in this module logs in automatically except an explicit request.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, time, timedelta
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

import jwt as pyjwt
import pyotp
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import AuditLog, BrokerCredential, BrokerSession
from app.logging_setup import register_secret
from app.security.crypto import CryptoError, decrypt, encrypt
from app.smartapi.constants import Route
from app.smartapi.credentials import ApiKeyHolder, mask
from app.smartapi.errors import (
    INVALID_API_KEY_CODES,
    ApiUnavailableError,
    BrokerRejectedError,
    InputError,
    NotAuthenticatedError,
    RateLimitedError,
    RefreshTokenInvalidError,
    SessionExpiredError,
    SmartApiError,
)
from app.smartapi.http_client import SmartApiHttp

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")


class BrokerState(StrEnum):
    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    AUTHENTICATED = "AUTHENTICATED"
    TOKEN_EXPIRED = "TOKEN_EXPIRED"  # noqa: S105 - state name, not a credential
    REAUTH_REQUIRED = "REAUTH_REQUIRED"
    API_UNAVAILABLE = "API_UNAVAILABLE"
    AUTH_FAILED = "AUTH_FAILED"  # the broker rejected the login (API key, client code, PIN or TOTP)


Listener = Callable[[str], Awaitable[None]]


def next_ist_midnight(now: datetime) -> datetime:
    local = now.astimezone(IST)
    return datetime.combine(local.date() + timedelta(days=1), time(0, 0), tzinfo=IST)


def jwt_expiry(token: str) -> datetime | None:
    """Read the ``exp`` claim WITHOUT verifying the signature (we cannot; it is Angel's key).
    Used only to anticipate expiry; the broker remains the source of truth."""
    try:
        claims = pyjwt.decode(token, options={"verify_signature": False, "verify_exp": False})
    except pyjwt.PyJWTError:
        return None
    exp = claims.get("exp")
    if isinstance(exp, int | float):
        return datetime.fromtimestamp(exp, tz=IST)
    return None


class BrokerSessionManager:
    def __init__(
        self,
        settings: Settings,
        http: SmartApiHttp,
        sessionmaker: async_sessionmaker[AsyncSession],
        clock: Callable[[], datetime] = lambda: datetime.now(tz=IST),
        api_key: ApiKeyHolder | None = None,
    ) -> None:
        self._s = settings
        self._api_key = api_key or http.api_key
        self._http = http
        self._db = sessionmaker
        self._now = clock
        self._lock = asyncio.Lock()
        self._listeners: list[Listener] = []

        self.state: BrokerState = BrokerState.DISCONNECTED
        self.client_code: str | None = settings.smartapi_client_code
        self._jwt: str | None = None
        self._refresh: str | None = None
        self._feed: str | None = None
        self.jwt_expires_at: datetime | None = None
        self.session_expires_at: datetime | None = None
        self.profile: dict[str, Any] | None = None
        self.last_validated_at: datetime | None = None
        self.authenticated_at: datetime | None = None
        self.api_key_verified_at: datetime | None = None
        self.last_error: dict[str, Any] | None = None
        self.api_reachable: bool | None = None
        self.state_changed_at: datetime = self._now()
        self._db_session_id: int | None = None
        self._watch_task: asyncio.Task[None] | None = None
        # REST health (kept separate from the authentication state)
        self.last_rest_ok_at: datetime | None = None
        self.last_rest_failure_at: datetime | None = None
        # login guard
        self._login_in_progress = False
        self._last_login_attempt_at: datetime | None = None
        self.login_failures = 0
        self.login_blocked_until: datetime | None = None

    # ------------------------------------------------------------------ listeners / state
    def add_listener(self, fn: Listener) -> None:
        self._listeners.append(fn)

    async def _emit(self, event: str) -> None:
        for fn in self._listeners:
            try:
                await fn(event)
            except Exception:
                log.exception("session listener failed for event %s", event)

    def _set_state(self, state: BrokerState, error: SmartApiError | str | None = None) -> None:
        if state != self.state:
            log.info("broker state %s -> %s", self.state, state)
            self.state = state
            self.state_changed_at = self._now()
        if error is not None:
            self.last_error = (error.to_dict() if isinstance(error, SmartApiError) else {"message": error}) | {
                "at": self._now().isoformat()
            }

    @property
    def has_session_tokens(self) -> bool:
        return self._jwt is not None

    @property
    def is_authenticated(self) -> bool:
        return self.state == BrokerState.AUTHENTICATED and self._jwt is not None

    def feed_credentials(self) -> tuple[str, str, str] | None:
        """(client_code, jwt, feed_token) for websocket connections, only when authenticated."""
        if not self.is_authenticated or not self.client_code or not self._jwt or not self._feed:
            return None
        return self.client_code, self._jwt, self._feed

    def status(self) -> dict[str, Any]:
        now = self._now()
        return {
            "state": self.state.value,
            "broker": "Angel One",
            "client_code": mask(self.client_code),
            "authenticated_at": self.authenticated_at.isoformat() if self.authenticated_at else None,
            "profile": self._public_profile(),
            "jwt_expires_at": self.jwt_expires_at.isoformat() if self.jwt_expires_at else None,
            "session_expires_at": self.session_expires_at.isoformat() if self.session_expires_at else None,
            "seconds_to_session_expiry": (
                int((self.session_expires_at - now).total_seconds()) if self.session_expires_at else None
            ),
            "last_validated_at": self.last_validated_at.isoformat() if self.last_validated_at else None,
            "state_changed_at": self.state_changed_at.isoformat(),
            "api_reachable": self.api_reachable,
            "last_error": self.last_error,
            "api_key_configured": self._api_key.configured,
            "api_key_source": self._api_key.source,
            "api_key_verified_at": self.api_key_verified_at.isoformat() if self.api_key_verified_at else None,
            "last_rest_ok_at": self.last_rest_ok_at.isoformat() if self.last_rest_ok_at else None,
            "last_rest_failure_at": self.last_rest_failure_at.isoformat() if self.last_rest_failure_at else None,
            "login_guard": self.login_guard_status(),
            "header_warnings": self._http.header_warnings(),
        }

    def _public_profile(self) -> dict[str, Any] | None:
        if not self.profile:
            return None
        keep = ("clientcode", "name", "exchanges", "products", "lastlogintime", "brokerid")
        return {k: self.profile.get(k) for k in keep if k in self.profile}

    # ------------------------------------------------------------------ login / logout
    def login_guard_status(self) -> dict[str, Any]:
        nxt = None
        if self._last_login_attempt_at is not None:
            nxt = self._last_login_attempt_at + timedelta(seconds=self._s.login_min_interval_seconds)
        blocked = (
            self.login_blocked_until if self.login_blocked_until and self._now() < self.login_blocked_until else None
        )
        return {
            "consecutive_failures": self.login_failures,
            "max_consecutive_failures": self._s.login_max_consecutive_failures,
            "blocked_until": blocked.isoformat() if blocked else None,
            "next_attempt_at": nxt.isoformat() if nxt and nxt > self._now() else None,
            "in_progress": self._login_in_progress,
        }

    def reset_login_guard(self) -> None:
        """Called when the credentials change: earlier rejections no longer say anything about them."""
        self.login_failures = 0
        self.login_blocked_until = None

    def _check_login_allowed(self) -> None:
        now = self._now()
        if self._login_in_progress:
            raise RateLimitedError("a broker login is already in progress")
        if self.login_blocked_until and now < self.login_blocked_until:
            raise RateLimitedError(
                f"login blocked after {self.login_failures} consecutive rejected attempts until "
                f"{self.login_blocked_until.astimezone(IST):%H:%M:%S} IST, to protect the Angel One account "
                "from lockout. Check the credentials and save them again to unblock."
            )
        if self._last_login_attempt_at is not None:
            wait = self._s.login_min_interval_seconds - (now - self._last_login_attempt_at).total_seconds()
            if wait > 0:
                raise RateLimitedError(
                    f"wait {wait:.0f}s before another login attempt (Angel One refuses logins in quick succession)"
                )

    async def login(
        self,
        *,
        client_code: str,
        pin: str,
        totp: str,
        remember_pin: bool = False,
        totp_secret: str | None = None,
        actor: str = "owner",
    ) -> dict[str, Any]:
        """Log in with the broker. Guarded against concurrent, rapid and repeatedly rejected attempts."""
        self._check_login_allowed()
        self._login_in_progress = True
        self._last_login_attempt_at = self._now()
        try:
            result = await self._login(
                client_code=client_code,
                pin=pin,
                totp=totp,
                remember_pin=remember_pin,
                totp_secret=totp_secret,
                actor=actor,
            )
        except SmartApiError:
            if self.state == BrokerState.AUTH_FAILED:  # Angel One rejected the credentials
                self.login_failures += 1
                if self.login_failures >= self._s.login_max_consecutive_failures:
                    self.login_blocked_until = self._now() + timedelta(seconds=self._s.login_failure_cooldown_seconds)
                    log.warning(
                        "broker login blocked for %ss after %d consecutive rejections",
                        self._s.login_failure_cooldown_seconds,
                        self.login_failures,
                    )
            raise
        finally:
            self._login_in_progress = False
        self.reset_login_guard()
        return result

    async def _login(
        self,
        *,
        client_code: str,
        pin: str,
        totp: str,
        remember_pin: bool,
        totp_secret: str | None,
        actor: str,
    ) -> dict[str, Any]:
        if not self._api_key.configured:
            raise InputError("Angel One API key is not configured (save it on the Broker Connection page)")
        client_code = client_code.strip().upper()
        if not client_code or not pin or not totp:
            raise InputError("client code, PIN and TOTP are required")
        if not totp.isdigit() or len(totp) != 6:
            raise InputError("TOTP must be the 6-digit code from your authenticator app")
        register_secret(pin)
        register_secret(totp_secret)

        async with self._lock:
            self._set_state(BrokerState.CONNECTING)
            try:
                data = await self._http.call(
                    "POST",
                    Route.LOGIN,
                    client_code=client_code,
                    body={"clientcode": client_code, "password": pin, "totp": totp},
                )
            except ApiUnavailableError as exc:
                self.api_reachable = False
                self._set_state(BrokerState.API_UNAVAILABLE, exc)
                await self._audit(actor, "broker.login", "error", {"client_code": mask(client_code), **exc.to_dict()})
                raise
            except RateLimitedError as exc:
                self._set_state(BrokerState.DISCONNECTED, exc)
                raise
            except SmartApiError as exc:
                # Broker answered and refused: wrong API key / client code / PIN / TOTP, or blocked account.
                self.api_reachable = True
                self._clear_tokens()
                self.client_code = client_code  # show the client code that was rejected
                self._set_state(BrokerState.AUTH_FAILED, exc)
                await self._audit(
                    actor, "broker.login", "rejected", {"client_code": mask(client_code), **exc.to_dict()}
                )
                raise
            self.api_reachable = True
            tokens = self._extract_tokens(data)
            self.client_code = client_code
            self._apply_tokens(*tokens)
            self.session_expires_at = next_ist_midnight(self._now())
            try:
                await self._validate_profile()
            except SmartApiError as exc:
                self._clear_tokens()
                self._set_state(BrokerState.AUTH_FAILED, exc)
                await self._audit(actor, "broker.login", "profile_failed", exc.to_dict())
                raise
            try:
                await self._verify_api_key()
            except (ApiUnavailableError, RateLimitedError) as exc:
                self._clear_tokens()
                self.api_reachable = not isinstance(exc, ApiUnavailableError)
                self._set_state(
                    BrokerState.API_UNAVAILABLE if isinstance(exc, ApiUnavailableError) else BrokerState.DISCONNECTED,
                    exc,
                )
                raise
            except SmartApiError as exc:
                self._clear_tokens()
                self._set_state(BrokerState.AUTH_FAILED, exc)
                await self._audit(actor, "broker.login", "api_key_rejected", exc.to_dict())
                raise
            await self._persist_session(remember_pin=remember_pin, pin=pin, totp_secret=totp_secret)
            self.last_error = None
            self.authenticated_at = self._now()
            self._set_state(BrokerState.AUTHENTICATED)
            await self._audit(actor, "broker.login", "success", {"client_code": mask(client_code)})
        await self._emit("authenticated")
        return self.status()

    async def login_with_stored_credentials(self, actor: str = "system") -> dict[str, Any]:
        """Automatic re-login, only possible if the owner opted in to storing PIN + TOTP secret."""
        async with self._db() as db:
            cred = (await db.execute(select(BrokerCredential).limit(1))).scalar_one_or_none()
        if cred is None or not cred.pin_enc or not cred.totp_secret_enc:
            raise InputError("client code, PIN and TOTP secret must be saved on the Broker Connection page first")
        pin = decrypt(cred.pin_enc) or ""
        secret = decrypt(cred.totp_secret_enc) or ""
        register_secret(pin)
        register_secret(secret)
        return await self.login(
            client_code=cred.client_code,
            pin=pin,
            totp=pyotp.TOTP(secret).now(),
            remember_pin=True,
            totp_secret=secret,
            actor=actor,
        )

    async def logout(
        self,
        actor: str = "owner",
        *,
        reason: str = "logout",
        end_state: BrokerState = BrokerState.DISCONNECTED,
        message: str | None = None,
    ) -> dict[str, Any]:
        """Log out at Angel One (revokes the tokens there) and discard the session locally."""
        async with self._lock:
            had_session = self._jwt is not None
            error: SmartApiError | None = None
            if had_session and self.client_code:
                try:
                    await self._http.call(
                        "POST",
                        Route.LOGOUT,
                        client_code=self.client_code,
                        jwt=self._jwt,
                        body={"clientcode": self.client_code},
                    )
                except SmartApiError as exc:  # session is discarded locally regardless
                    error = exc
            await self._end_db_session(reason)
            self._clear_tokens()
            self._set_state(end_state, error)
            if error is None:
                self.last_error = None
            if message:
                self._set_state(end_state, message)
            await self._audit(
                actor, "broker.logout", "success" if error is None else "local_only", error.to_dict() if error else None
            )
        await self._emit("ended")
        return self.status()

    # ------------------------------------------------------------------ restore / refresh
    async def restore(self) -> None:
        """Restore a persisted session after restart, re-validating it with the broker."""
        async with self._db() as db:  # older ended sessions may still hold tokens: wipe them
            await db.execute(
                update(BrokerSession)
                .where(BrokerSession.active.is_(False), BrokerSession.jwt_token_enc != "")
                .values(jwt_token_enc="", refresh_token_enc="", feed_token_enc="")
            )
            await db.commit()
        async with self._db() as db:
            row = (
                await db.execute(
                    select(BrokerSession)
                    .where(BrokerSession.active.is_(True))
                    .order_by(BrokerSession.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
        if row is None:
            self._set_state(BrokerState.DISCONNECTED)
            return
        now = self._now()
        expires = row.session_expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=IST)
        self.client_code = row.client_code
        if now >= expires:
            await self._end_db_session("expired_before_restore", row_id=row.id)
            self._set_state(BrokerState.REAUTH_REQUIRED, "stored session passed its midnight expiry")
            return
        async with self._db() as db:
            saved_code = (
                await db.execute(select(BrokerCredential.client_code).order_by(BrokerCredential.id).limit(1))
            ).scalar_one_or_none()
        if saved_code and saved_code.upper() != row.client_code.upper():
            await self._end_db_session("credentials_changed", row_id=row.id)
            self.client_code = saved_code
            self._set_state(BrokerState.REAUTH_REQUIRED, "saved client code differs from the stored session")
            return
        try:
            tokens = (
                decrypt(row.jwt_token_enc) or "",
                decrypt(row.refresh_token_enc) or "",
                decrypt(row.feed_token_enc) or "",
            )
        except CryptoError:
            await self._end_db_session("undecryptable", row_id=row.id)
            self._set_state(
                BrokerState.REAUTH_REQUIRED,
                "stored session could not be decrypted (encryption key changed without rotation); connect again",
            )
            return
        self._db_session_id = row.id
        self.session_expires_at = expires
        self.profile = row.profile
        created = row.created_at
        self.authenticated_at = created.replace(tzinfo=IST) if created and created.tzinfo is None else created
        self._apply_tokens(*tokens)
        self._set_state(BrokerState.CONNECTING)
        # getProfile alone is not proof (verified live: it still answers for a logged-out session);
        # getRMS rejects both a dead session ("Invalid Token") and a wrong API key (AG8004).
        try:
            try:
                await self._validate_profile()
                await self._verify_api_key()
            except SessionExpiredError:
                await self._refresh_tokens()  # one attempt; it re-checks with getRMS itself
        except ApiUnavailableError as exc:
            self.api_reachable = False
            self._set_state(BrokerState.API_UNAVAILABLE, exc)
            return
        except SmartApiError as exc:
            if exc.code in INVALID_API_KEY_CODES:
                self._clear_tokens()
                self._set_state(BrokerState.AUTH_FAILED, exc)
                await self._end_db_session("api_key_rejected_on_restore")
            else:
                self._mark_reauth(exc)
                await self._end_db_session("invalid_on_restore")
            return
        self._set_state(BrokerState.AUTHENTICATED)
        await self._emit("authenticated")

    async def revalidate(self) -> dict[str, Any]:
        """Explicit re-check with the broker (used by the connection screen and API_UNAVAILABLE recovery)."""
        if self._jwt is None:
            return self.status()
        try:
            await self.call("GET", Route.RMS)
            if self.state != BrokerState.AUTHENTICATED:
                self._set_state(BrokerState.AUTHENTICATED)
                await self._emit("authenticated")
        except SmartApiError as exc:
            log.warning("broker session re-validation failed: %s", exc.message)
            self._set_state(self.state, exc)
        return self.status()

    async def _refresh_tokens(self) -> None:
        if not self._refresh or not self.client_code:
            raise RefreshTokenInvalidError("no refresh token available")
        if self.session_expires_at and self._now() >= self.session_expires_at:
            raise RefreshTokenInvalidError("session passed its midnight expiry; refresh not attempted")
        self._set_state(BrokerState.TOKEN_EXPIRED)
        data = await self._http.call(
            "POST",
            Route.GENERATE_TOKENS,
            client_code=self.client_code,
            jwt=self._jwt,
            body={"refreshToken": self._refresh},
        )
        new_jwt, new_refresh, new_feed = self._extract_tokens(data, require_refresh=False)
        old_feed = self._feed
        self._apply_tokens(new_jwt, new_refresh or self._refresh, new_feed or self._feed or "")
        await self._validate_profile()
        # generateTokens and getProfile both succeed for a logged-out session; getRMS does not.
        await self._verify_api_key()
        await self._update_db_tokens()
        self._set_state(BrokerState.AUTHENTICATED)
        await self._audit("system", "broker.refresh", "success", None)
        await self._emit("tokens_refreshed" if old_feed == self._feed else "feed_token_changed")

    # ------------------------------------------------------------------ authenticated calls
    async def call(
        self,
        method: str,
        route: Route,
        *,
        body: dict[str, Any] | None = None,
        path_params: dict[str, str] | None = None,
        allow_refresh_retry: bool = True,
        max_rate_wait: float | None = None,
    ) -> Any:
        self._check_local_expiry()
        if (
            self._jwt is None
            or self.client_code is None
            or self.state
            in (
                BrokerState.DISCONNECTED,
                BrokerState.REAUTH_REQUIRED,
                BrokerState.CONNECTING,
                BrokerState.AUTH_FAILED,
            )
        ):
            raise NotAuthenticatedError(f"broker session not available (state={self.state.value})")
        try:
            result = await self._http.call(
                method,
                route,
                client_code=self.client_code,
                jwt=self._jwt,
                body=body,
                path_params=path_params,
                max_rate_wait=max_rate_wait,
            )
            self.api_reachable = True
            self.last_rest_ok_at = self._now()
            return result
        except ApiUnavailableError:
            self.api_reachable = False
            self.last_rest_failure_at = self._now()
            raise
        except SessionExpiredError as exc:
            self.api_reachable = True
            if not allow_refresh_retry:
                await self._try_refresh_or_reauth(exc)
                raise
            await self._try_refresh_or_reauth(exc)
            try:
                result = await self._http.call(
                    method,
                    route,
                    client_code=self.client_code,
                    jwt=self._jwt,
                    body=body,
                    path_params=path_params,
                    max_rate_wait=max_rate_wait,
                )
            except SessionExpiredError as again:
                async with self._lock:
                    self._mark_reauth(again)
                    await self._end_db_session("rejected_after_refresh")
                await self._emit("ended")
                raise
            self.last_rest_ok_at = self._now()
            return result

    async def _try_refresh_or_reauth(self, cause: SmartApiError) -> None:
        jwt_before = self._jwt
        async with self._lock:
            if self._jwt != jwt_before and self.state == BrokerState.AUTHENTICATED:
                return  # another coroutine already refreshed
            try:
                await self._refresh_tokens()
            except SmartApiError as exc:
                self._mark_reauth(exc)
                await self._end_db_session("refresh_failed")
                await self._emit("ended")
                raise SessionExpiredError(
                    "broker session expired and could not be renewed; re-authentication required",
                    code=cause.code,
                    http_status=cause.http_status,
                ) from exc

    def _check_local_expiry(self) -> None:
        if self.session_expires_at and self._now() >= self.session_expires_at and self._jwt is not None:
            self._mark_reauth("session reached its documented midnight (IST) expiry")
            raise SessionExpiredError("broker session expired at midnight IST; re-authentication required")

    def _mark_reauth(self, error: SmartApiError | str) -> None:
        self._clear_tokens()
        self._set_state(BrokerState.REAUTH_REQUIRED, error)

    async def _validate_profile(self) -> None:
        assert self.client_code is not None
        data = await self._http.call("GET", Route.PROFILE, client_code=self.client_code, jwt=self._jwt)
        if not isinstance(data, dict) or not data.get("clientcode"):
            raise BrokerRejectedError("getProfile returned no client code", route=Route.PROFILE.value)
        if str(data["clientcode"]).upper() != self.client_code.upper():
            raise BrokerRejectedError("getProfile client code does not match login", route=Route.PROFILE.value)
        self.profile = data
        self.last_validated_at = self._now()
        self.last_rest_ok_at = self.last_validated_at
        self.api_reachable = True

    async def _verify_api_key(self) -> None:
        """Prove Angel One accepts the configured API key.

        loginByPassword, getProfile and the WebSocket handshake succeed even with a wrong or empty
        X-PrivateKey (verified against the live API), so a successful login alone does not prove the key.
        getRMS does check it ({"success": false, "errorCode": "AG8004", "message": "Invalid API Key"}).
        The call is read-only and its data is discarded.
        """
        assert self.client_code is not None
        try:
            await self._http.call("GET", Route.RMS, client_code=self.client_code, jwt=self._jwt)
        except (ApiUnavailableError, RateLimitedError, SessionExpiredError):
            raise
        except SmartApiError as exc:
            if exc.code in INVALID_API_KEY_CODES:
                msg = "Invalid API Key (AG8004): Angel One rejected the API key for this session"
            else:
                msg = f"API key could not be verified: {exc.message}"
            raise BrokerRejectedError(msg, code=exc.code, http_status=exc.http_status, route=Route.RMS.value) from exc
        self.api_key_verified_at = self._now()

    # ------------------------------------------------------------------ expiry watcher
    def start_watcher(self) -> None:
        if self._watch_task is None:
            self._watch_task = asyncio.create_task(self._watch(), name="broker-session-watch")

    async def stop_watcher(self) -> None:
        if self._watch_task:
            self._watch_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._watch_task
            self._watch_task = None

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(20)
            try:
                await self.watch_once()
            except Exception:
                log.exception("session watcher iteration failed")

    async def watch_once(self) -> None:
        """One watcher pass: midnight expiry, recovery from API_UNAVAILABLE, and REST health checks.

        Never logs in: an ended session waits for an explicit Connect.
        """
        now = self._now()
        if self._jwt and self.session_expires_at and now >= self.session_expires_at:
            self._mark_reauth("session reached its documented midnight (IST) expiry")
            await self._end_db_session("midnight_expiry")
            await self._emit("ended")
        elif self.state == BrokerState.API_UNAVAILABLE and self._jwt:
            await self.revalidate()
        elif self.is_authenticated and self._health_check_due(now):
            try:
                # getRMS: the one cheap endpoint that rejects a dead session (getProfile does not)
                await self.call("GET", Route.RMS)
            except SmartApiError as exc:
                log.warning("REST health check failed: %s", exc.message)

    def _health_check_due(self, now: datetime) -> bool:
        if self.api_reachable is False:
            return True  # unreachable: re-check on every watcher pass until it recovers
        last = self.last_rest_ok_at
        return last is None or (now - last).total_seconds() >= self._s.rest_health_check_seconds

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _extract_tokens(data: Any, require_refresh: bool = True) -> tuple[str, str, str]:
        if not isinstance(data, dict):
            raise BrokerRejectedError("SmartAPI token response missing 'data' object")
        jwt_token = data.get("jwtToken")
        refresh = data.get("refreshToken")
        feed = data.get("feedToken")
        if isinstance(jwt_token, str) and jwt_token.lower().startswith("bearer "):
            jwt_token = jwt_token[7:]
        if not jwt_token or (require_refresh and (not refresh or not feed)):
            raise BrokerRejectedError("SmartAPI token response is missing jwtToken/refreshToken/feedToken")
        return str(jwt_token), str(refresh or ""), str(feed or "")

    def _apply_tokens(self, jwt_token: str, refresh: str, feed: str) -> None:
        for t in (jwt_token, refresh, feed):
            register_secret(t)
        self._jwt, self._refresh, self._feed = jwt_token, refresh, feed
        self.jwt_expires_at = jwt_expiry(jwt_token)

    def _clear_tokens(self) -> None:
        self._jwt = self._refresh = self._feed = None
        self.jwt_expires_at = None
        self.session_expires_at = None
        self.profile = None
        self.last_validated_at = None
        self.authenticated_at = None
        self.api_key_verified_at = None

    async def _persist_session(self, *, remember_pin: bool, pin: str, totp_secret: str | None) -> None:
        assert self.client_code and self._jwt and self.session_expires_at
        async with self._db() as db:
            await db.execute(
                update(BrokerSession)
                .where(BrokerSession.active.is_(True))
                .values(
                    active=False,
                    ended_reason="superseded",
                    jwt_token_enc="",
                    refresh_token_enc="",
                    feed_token_enc="",
                )
            )
            row = BrokerSession(
                client_code=self.client_code,
                jwt_token_enc=encrypt(self._jwt),
                refresh_token_enc=encrypt(self._refresh or ""),
                feed_token_enc=encrypt(self._feed or ""),
                jwt_expires_at=self.jwt_expires_at,
                session_expires_at=self.session_expires_at,
                profile=self._public_profile(),
                active=True,
                last_validated_at=self.last_validated_at,
            )
            db.add(row)
            cred = (
                await db.execute(select(BrokerCredential).where(BrokerCredential.client_code == self.client_code))
            ).scalar_one_or_none()
            if cred is None:
                cred = BrokerCredential(client_code=self.client_code)
                db.add(cred)
            if remember_pin and totp_secret:
                cred.pin_enc = encrypt(pin)
                cred.totp_secret_enc = encrypt(totp_secret)
            await db.commit()
            self._db_session_id = row.id

    async def _update_db_tokens(self) -> None:
        if self._db_session_id is None:
            return
        async with self._db() as db:
            await db.execute(
                update(BrokerSession)
                .where(BrokerSession.id == self._db_session_id)
                .values(
                    jwt_token_enc=encrypt(self._jwt or ""),
                    refresh_token_enc=encrypt(self._refresh or ""),
                    feed_token_enc=encrypt(self._feed or ""),
                    jwt_expires_at=self.jwt_expires_at,
                    last_validated_at=self.last_validated_at,
                )
            )
            await db.commit()

    async def _end_db_session(self, reason: str, row_id: int | None = None) -> None:
        target = row_id or self._db_session_id
        if target is None:
            return
        async with self._db() as db:
            await db.execute(
                update(BrokerSession)
                .where(BrokerSession.id == target)
                .values(
                    active=False,
                    ended_reason=reason,
                    # Angel One's logout does not revoke every endpoint (quote, order book, WebSocket keep
                    # accepting the token until midnight - verified live), so ended tokens are not kept.
                    jwt_token_enc="",
                    refresh_token_enc="",
                    feed_token_enc="",
                )
            )
            await db.commit()
        if target == self._db_session_id:
            self._db_session_id = None

    async def _audit(self, actor: str, action: str, outcome: str, details: dict[str, Any] | None) -> None:
        try:
            async with self._db() as db:
                db.add(AuditLog(actor=actor, action=action, outcome=outcome, details=details))
                await db.commit()
        except Exception:
            log.exception("failed to write audit log")
