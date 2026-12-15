"""SmartAPI error model.

Docs ("Response structure" / "Exceptions"): failed responses carry ``status: false``, an
``errorcode`` and a ``message``. Some failures also carry an ``error_type`` exception name
(TokenException, UserException, ...). A 403 with "exceeding rate limit" is a rate-limit rejection.
"""

from __future__ import annotations

from typing import Any

SESSION_INVALID_CODES = {"AG8001", "AG8002", "AG8003", "AB1010", "AB1011"}
REFRESH_INVALID_CODES = {"AB8050", "AB8051"}
# Returned by secured data APIs (getRMS, quote...) as {"success": false, "errorCode": "AG8004"}.
# loginByPassword and getProfile do NOT check the API key (verified against the live API).
INVALID_API_KEY_CODES = {"AG8004"}

ERROR_DESCRIPTIONS = {
    "AG8001": "Invalid Token",
    "AG8002": "Token Expired",
    "AG8003": "Token missing",
    "AG8004": "Invalid API Key",
    "AB8050": "Invalid Refresh Token",
    "AB8051": "Refresh Token Expired",
    "AB1000": "Invalid Email Or Password",
    "AB1001": "Invalid Email",
    "AB1002": "Invalid Password Length",
    "AB1003": "Client Already Exists",
    "AB1004": "Something Went Wrong, Please Try After Sometime",
    "AB1005": "User Type Must Be USER",
    "AB1006": "Client Is Block For Trading",
    "AB1007": "AMX Error",
    "AB1008": "Invalid Order Variety",
    "AB1009": "Symbol Not Found",
    "AB1010": "AMX Session Expired",
    "AB1011": "Client not login",
    "AB1012": "Invalid Product Type",
    "AB1013": "Order not found",
    "AB1014": "Trade not found",
    "AB1015": "Holding not found",
    "AB1016": "Position not found",
    "AB1017": "Position conversion failed",
    "AB1018": "Failed to get symbol details",
    "AB2000": "Error not specified",
    "AB2001": "Internal Error, Please try after sometime",
    "AB1031": "Old Password Mismatch",
    "AB1032": "User Not Found",
    "AB2002": "ROBO order is block",
    "AB4008": "ordertag length should be less than 20 characters",
}


class SmartApiError(Exception):
    """Base class. ``code`` is the SmartAPI errorcode when present."""

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        http_status: int | None = None,
        error_type: str | None = None,
        route: str | None = None,
        payload: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.http_status = http_status
        self.error_type = error_type
        self.route = route
        self.payload = payload

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": type(self).__name__,
            "message": self.message,
            "code": self.code,
            "code_description": ERROR_DESCRIPTIONS.get(self.code or ""),
            "http_status": self.http_status,
            "route": self.route,
        }


class SessionExpiredError(SmartApiError):
    """JWT invalid/expired (AG8001/AG8002/AG8003, TokenException, HTTP 401/403 token)."""


class RefreshTokenInvalidError(SmartApiError):
    """Refresh token rejected (AB8050/AB8051) - a full re-login with TOTP is required."""


class NotAuthenticatedError(SmartApiError):
    """No usable broker session exists in this process."""


class RateLimitedError(SmartApiError):
    """Broker returned 403 'Access denied because of exceeding rate limit' or local wait exceeded."""


class ApiUnavailableError(SmartApiError):
    """Network failure, timeout or 5xx from SmartAPI."""


class InputError(SmartApiError):
    """Request rejected by local validation before reaching SmartAPI."""


class BrokerRejectedError(SmartApiError):
    """SmartAPI returned status=false for a business reason (order rejected, symbol not found...)."""


class TradingDisabledError(SmartApiError):
    """Live order routing is disabled by configuration."""


def classify(*, http_status: int, body: dict[str, Any] | None, text: str, route: str) -> SmartApiError | None:
    """Translate an HTTP response into a SmartApiError, or None if it is a success."""
    lowered = (text or "").lower()
    if http_status == 403 and "rate" in lowered and "limit" in lowered:
        return RateLimitedError("SmartAPI rate limit exceeded", http_status=403, route=route)
    if http_status >= 500:
        return ApiUnavailableError(f"SmartAPI HTTP {http_status}", http_status=http_status, route=route)
    if body is None:
        if http_status == 403 and route.endswith("loginByPassword"):
            # Seen live: Angel One answers rapid repeated logins with a non-JSON 403. That is a refusal to
            # process the request (throttling), not a verdict on the credentials.
            return RateLimitedError(
                "Angel One refused the login request (HTTP 403); too many logins in a short time - wait and retry",
                http_status=403,
                route=route,
            )
        if http_status in (401, 403):
            return SessionExpiredError(f"SmartAPI HTTP {http_status} (non-JSON)", http_status=http_status, route=route)
        return ApiUnavailableError(
            f"SmartAPI returned non-JSON response (HTTP {http_status})", http_status=http_status, route=route
        )

    code = str(body.get("errorcode") or body.get("errorCode") or "") or None
    error_type = body.get("error_type")
    message = str(body.get("message") or ERROR_DESCRIPTIONS.get(code or "", "SmartAPI error"))
    status_ok = body.get("status") is True or body.get("success") is True

    # getRMS answers a logged-out session with {"message": "Invalid Token", "errorcode": "AB1007"} (seen live);
    # AB1007 is a generic code, so the message decides.
    token_message = message.strip().lower() in {"invalid token", "token expired", "token missing"}
    if error_type == "TokenException" or code in SESSION_INVALID_CODES or token_message:
        return SessionExpiredError(message, code=code, http_status=http_status, error_type=error_type, route=route)
    if code in REFRESH_INVALID_CODES:
        return RefreshTokenInvalidError(message, code=code, http_status=http_status, route=route)
    if http_status in (401, 403) and not status_ok:
        return SessionExpiredError(message, code=code, http_status=http_status, route=route)
    if http_status >= 400 or not status_ok:
        return BrokerRejectedError(
            message, code=code, http_status=http_status, error_type=error_type, route=route, payload=body.get("data")
        )
    return None
