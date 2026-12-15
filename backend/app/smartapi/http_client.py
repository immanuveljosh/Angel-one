"""Low-level async HTTP client for SmartAPI REST.

Responsibilities: request headers, base URL, rate limiting, error classification, bounded
retry for transient failures on idempotent routes, and an in-memory call journal for the
diagnostics page (no secrets are ever stored in the journal).
Session/token lifecycle is handled one layer up in :mod:`app.smartapi.session`.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any

import httpx
import orjson

from app.config import Settings
from app.smartapi.constants import NO_RETRY_ROUTES, ROUTE_CATEGORY, Route
from app.smartapi.credentials import ApiKeyHolder
from app.smartapi.errors import (
    ApiUnavailableError,
    RateLimitedError,
    SmartApiError,
    classify,
)
from app.smartapi.rate_limiter import RateLimiter

log = logging.getLogger(__name__)

_MAX_TRANSIENT_RETRIES = 2
_RETRY_BACKOFF_S = (0.5, 1.5)


@dataclass
class CallRecord:
    ts: float
    method: str
    route: str
    http_status: int | None
    ok: bool
    latency_ms: float
    error_code: str | None
    error: str | None
    rate_wait_ms: float
    attempt: int


def _default_mac() -> str:
    node = uuid.getnode()
    return ":".join(f"{(node >> s) & 0xFF:02x}" for s in range(40, -1, -8))


class SmartApiHttp:
    def __init__(
        self,
        settings: Settings,
        limiter: RateLimiter,
        transport: httpx.AsyncBaseTransport | None = None,
        api_key: ApiKeyHolder | None = None,
    ):
        self._settings = settings
        self._limiter = limiter
        self.api_key = api_key or ApiKeyHolder.from_settings(settings)
        self._client = httpx.AsyncClient(
            base_url=settings.smartapi_base_url.rstrip("/"),
            timeout=settings.smartapi_http_timeout_seconds,
            transport=transport,
            follow_redirects=False,
        )
        self.journal: deque[CallRecord] = deque(maxlen=300)

    async def aclose(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------------------------------------
    def base_headers(self) -> dict[str, str]:
        s = self._settings
        api_key = self.api_key.get() or ""
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-UserType": "USER",
            "X-SourceID": "WEB",
            "X-ClientLocalIP": s.smartapi_client_local_ip,
            "X-ClientPublicIP": s.smartapi_client_public_ip or s.smartapi_client_local_ip,
            "X-MACAddress": s.smartapi_client_mac or _default_mac(),
            "X-PrivateKey": api_key,
        }

    def header_warnings(self) -> list[str]:
        w: list[str] = []
        if not self.api_key.configured:
            w.append("Angel One API key is not configured (save it on the Broker Connection page)")
        if not self._settings.smartapi_client_public_ip:
            w.append(
                "SMARTAPI_CLIENT_PUBLIC_IP is not configured; X-ClientPublicIP falls back to the local IP. "
                "Order APIs validate the request source IP against the static IP registered with the API key."
            )
        return w

    # ------------------------------------------------------------------------------------------
    async def call(
        self,
        method: str,
        route: Route,
        *,
        client_code: str,
        jwt: str | None = None,
        body: dict[str, Any] | None = None,
        path_params: dict[str, str] | None = None,
        max_rate_wait: float | None = None,
    ) -> Any:
        """Perform a SmartAPI call and return the ``data`` field of a successful envelope."""
        path = route.value.format(**(path_params or {}))
        category = ROUTE_CATEGORY[route]
        retries_allowed = 0 if route in NO_RETRY_ROUTES else _MAX_TRANSIENT_RETRIES
        attempt = 0
        while True:
            attempt += 1
            waited = await self._limiter.acquire(client_code, category, max_wait=max_rate_wait)
            headers = self.base_headers()
            if jwt:
                headers["Authorization"] = f"Bearer {jwt}"
            started = time.perf_counter()
            status: int | None = None
            try:
                resp = await self._client.request(
                    method, path, headers=headers, content=orjson.dumps(body) if body is not None else None
                )
                status = resp.status_code
                text = resp.text
                parsed: dict[str, Any] | None
                try:
                    data = resp.json()
                    parsed = data if isinstance(data, dict) else {"status": True, "data": data}
                except ValueError:
                    parsed = None
                err = classify(http_status=status, body=parsed, text=text, route=route.value)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                err = ApiUnavailableError(f"network error contacting SmartAPI: {type(exc).__name__}", route=route.value)
                parsed = None
            latency = (time.perf_counter() - started) * 1000

            self.journal.append(
                CallRecord(
                    ts=time.time(),
                    method=method,
                    route=route.value,
                    http_status=status,
                    ok=err is None,
                    latency_ms=round(latency, 1),
                    error_code=getattr(err, "code", None),
                    error=err.message if err else None,
                    rate_wait_ms=round(waited * 1000, 1),
                    attempt=attempt,
                )
            )

            if err is None:
                assert parsed is not None
                return parsed.get("data")

            if isinstance(err, RateLimitedError):
                self._limiter.penalize(client_code, category, seconds=1.0)
            transient = isinstance(err, ApiUnavailableError | RateLimitedError)
            if transient and attempt <= retries_allowed:
                backoff = _RETRY_BACKOFF_S[min(attempt - 1, len(_RETRY_BACKOFF_S) - 1)]
                log.warning(
                    "SmartAPI transient failure on %s (%s); retry %d in %.1fs",
                    route.value,
                    err.message,
                    attempt,
                    backoff,
                )
                await asyncio.sleep(backoff)
                continue
            log.warning("SmartAPI call failed", extra={"ctx": {"route": route.value, **err.to_dict()}})
            raise err

    def journal_snapshot(self, limit: int = 100) -> list[dict[str, Any]]:
        return [asdict(r) for r in list(self.journal)[-limit:]][::-1]


__all__ = ["SmartApiError", "SmartApiHttp"]
