from __future__ import annotations

import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    account_routes,
    angelone_routes,
    auth_routes,
    broker_routes,
    data_routes,
    diagnostics_routes,
    ws_routes,
)
from app.api.deps import install_error_handlers
from app.config import SettingsError, get_settings, secret_sources
from app.container import Container
from app.db.session import dispose_engine
from app.logging_setup import configure_logging, register_secret


def create_app(start_container: bool = True) -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    if settings.smartapi_api_key:
        register_secret(settings.smartapi_api_key.get_secret_value())
    register_secret(settings.app_session_secret.get_secret_value())
    register_secret(settings.credentials_encryption_key.get_secret_value())
    for key in settings.credentials_encryption_previous_keys:
        register_secret(key.get_secret_value())
    for optional in (settings.database_password, settings.app_admin_password_hash):
        if optional is not None:
            register_secret(optional.get_secret_value())
    _log_secret_sources(settings.is_production)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container = Container(settings)
        app.state.container = container
        if start_container:
            await container.start()
        try:
            yield
        finally:
            await container.stop()
            await dispose_engine()

    app = FastAPI(
        title="NIFTY Terminal API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "X-CSRF-Token", "Idempotency-Key"],
    )

    @app.middleware("http")
    async def security_headers(request, call_next):  # type: ignore[no-untyped-def]
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    install_error_handlers(app)
    for r in (auth_routes, broker_routes, angelone_routes, data_routes, account_routes, diagnostics_routes, ws_routes):
        app.include_router(r.router)
    return app


def _log_secret_sources(production: bool) -> None:
    """Names and sources only. In production, keys in variables or .env are flagged: use secret files."""
    from app.security.crypto import key_fingerprint

    log = logging.getLogger("app.startup")
    sources = secret_sources()
    log.info("secret sources: %s; encryption key fingerprint %s", sources, key_fingerprint())
    in_env = [n.upper() for n, src in sources.items() if src in ("environment", ".env file")]
    if production and in_env:
        log.warning(
            "production secrets read from environment/.env (%s): mount them as files in SECRETS_DIR instead "
            "(see README, 'Secrets, backups and key rotation')",
            ", ".join(in_env),
        )


try:
    app = create_app()
except SettingsError as exc:  # exit without a traceback: pydantic's own message would print other secrets
    sys.stderr.write(f"FATAL: {exc}\n")
    raise SystemExit(2) from None
