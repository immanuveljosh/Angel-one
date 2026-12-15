from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.container import Container
from app.smartapi.errors import (
    ApiUnavailableError,
    BrokerRejectedError,
    InputError,
    NotAuthenticatedError,
    RateLimitedError,
    RefreshTokenInvalidError,
    SessionExpiredError,
    SmartApiError,
    TradingDisabledError,
)


def get_container(request: Request) -> Container:
    return request.app.state.container  # type: ignore[no-any-return]


_STATUS: list[tuple[type[SmartApiError], int]] = [
    (InputError, 400),
    (TradingDisabledError, 403),
    (NotAuthenticatedError, 409),
    (SessionExpiredError, 409),
    (RefreshTokenInvalidError, 409),
    (RateLimitedError, 429),
    (BrokerRejectedError, 502),
    (ApiUnavailableError, 503),
]


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(SmartApiError)
    async def _smartapi_error(request: Request, exc: SmartApiError) -> JSONResponse:
        status = next((code for cls, code in _STATUS if isinstance(exc, cls)), 502)
        container: Container | None = getattr(request.app.state, "container", None)
        body = exc.to_dict()
        if container is not None:
            body["broker_state"] = container.session.state.value
        return JSONResponse(body, status_code=status)
