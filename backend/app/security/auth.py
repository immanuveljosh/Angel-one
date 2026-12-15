"""Website (owner) authentication - completely separate from broker authentication.

* Owner logs in with username + password (argon2 hash in env). A signed session JWT is set in an
  HttpOnly, SameSite=Strict, Secure (configurable for local dev) cookie.
* CSRF: double-submit token. A non-HttpOnly ``nt_csrf`` cookie must be echoed in the
  ``X-CSRF-Token`` header on every state-changing request.
* Browser WebSockets authenticate with a one-time, 60-second ticket obtained over REST.
* The browser never receives any SmartAPI credential or token.
"""

from __future__ import annotations

import secrets
import time
from collections import defaultdict, deque
from typing import Any

import jwt as pyjwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, Response, status

from app.config import Settings, get_settings

SESSION_COOKIE = "nt_session"
CSRF_COOKIE = "nt_csrf"
CSRF_HEADER = "x-csrf-token"
_ALG = "HS256"
_ph = PasswordHasher()


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _ph.verify(stored_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


class LoginThrottle:
    """At most 5 failed attempts per IP per 5 minutes."""

    def __init__(self, max_failures: int = 5, window_s: float = 300) -> None:
        self._fail: dict[str, deque[float]] = defaultdict(deque)
        self._max = max_failures
        self._window = window_s

    def check(self, ip: str) -> None:
        q = self._fail[ip]
        now = time.time()
        while q and now - q[0] > self._window:
            q.popleft()
        if len(q) >= self._max:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many failed login attempts; try later")

    def fail(self, ip: str) -> None:
        self._fail[ip].append(time.time())

    def success(self, ip: str) -> None:
        self._fail.pop(ip, None)


throttle = LoginThrottle()


def issue_session(response: Response, username: str, settings: Settings) -> str:
    now = int(time.time())
    token = pyjwt.encode(
        {"sub": username, "iat": now, "exp": now + settings.app_session_ttl_minutes * 60, "jti": secrets.token_hex(8)},
        settings.app_session_secret.get_secret_value(),
        algorithm=_ALG,
    )
    csrf = secrets.token_urlsafe(24)
    max_age = settings.app_session_ttl_minutes * 60
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max_age,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE, csrf, max_age=max_age, httponly=False, secure=settings.cookie_secure, samesite="strict", path="/"
    )
    return csrf


def clear_session(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


def _decode(token: str, settings: Settings) -> dict[str, Any] | None:
    try:
        return pyjwt.decode(token, settings.app_session_secret.get_secret_value(), algorithms=[_ALG])
    except pyjwt.PyJWTError:
        return None


def current_user(request: Request, settings: Settings = Depends(get_settings)) -> str:
    token = request.cookies.get(SESSION_COOKIE)
    claims = _decode(token, settings) if token else None
    if not claims or not claims.get("sub"):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not signed in")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        cookie = request.cookies.get(CSRF_COOKIE)
        header = request.headers.get(CSRF_HEADER)
        if not cookie or not header or not secrets.compare_digest(cookie, header):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF token missing or invalid")
    return str(claims["sub"])


class WsTickets:
    """One-time tickets for browser WebSocket authentication."""

    def __init__(self, ttl_s: float = 60) -> None:
        self._t: dict[str, tuple[str, float]] = {}
        self._ttl = ttl_s

    def issue(self, user: str) -> str:
        now = time.time()
        for k in [k for k, (_, exp) in self._t.items() if exp < now]:
            self._t.pop(k, None)
        ticket = secrets.token_urlsafe(32)
        self._t[ticket] = (user, now + self._ttl)
        return ticket

    def redeem(self, ticket: str | None) -> str | None:
        if not ticket:
            return None
        item = self._t.pop(ticket, None)
        if item is None or item[1] < time.time():
            return None
        return item[0]


ws_tickets = WsTickets()
