"""Application configuration.

Every external URL, rate limit and safety flag is configurable through environment
variables (see ``.env.example``). Nothing broker-related is hardcoded elsewhere.
"""

from __future__ import annotations

import json
import os
import re
from enum import StrEnum
from functools import lru_cache
from typing import Annotated

from pydantic import Field, SecretStr, ValidationError, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Rate limit triplet (per second, per minute, per hour). NoDecode lets the validator accept both
# "1,500,5000" and "[1,500,5000]" from the environment.
RateTriplet = Annotated[tuple[int, int, int], NoDecode]


class TradingMode(StrEnum):
    DISABLED = "DISABLED"
    LIVE = "LIVE"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ---- Application -------------------------------------------------------------------
    app_env: str = Field(default="development", description="development | production")
    log_level: str = "INFO"
    log_json: bool = True

    database_url: str = "sqlite+aiosqlite:///./data/terminal.db"
    # Password for DATABASE_URL, kept out of the URL so it can come from a secret file
    # (SECRETS_DIR/database_password). Overrides a password written in DATABASE_URL.
    database_password: SecretStr | None = None
    redis_url: str | None = None  # optional; in-process cache is used when unset

    # Website owner authentication (NOT broker credentials).
    app_admin_username: str = "admin"
    # argon2 hash; generate with `python -m app.cli hash-password`
    app_admin_password_hash: SecretStr | None = None
    app_session_secret: SecretStr = Field(..., description="HMAC secret for website session JWT")
    app_session_ttl_minutes: int = 480
    cookie_secure: bool = True
    cors_origins: list[str] = ["http://localhost:3000"]

    # Fernet key (urlsafe base64, 32 bytes) used to encrypt broker secrets at rest.
    credentials_encryption_key: SecretStr = Field(...)
    # Key rotation: older keys that may still have encrypted stored values (comma separated).
    # They are used only to decrypt; `python -m app.cli rotate-encryption-key` re-encrypts everything
    # with CREDENTIALS_ENCRYPTION_KEY, after which the old keys can be removed.
    credentials_encryption_previous_keys: Annotated[list[SecretStr], NoDecode] = []

    # ---- Angel One SmartAPI --------------------------------------------------------------
    smartapi_base_url: str = "https://apiconnect.angelone.in"  # or https://apiconnect-v2.angelone.in
    smartapi_ws_url: str = "wss://smartapisocket.angelone.in/smart-stream"
    smartapi_order_ws_url: str = "wss://tns.angelone.in/smart-order-update"
    smartapi_instrument_master_url: str = (
        "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json"
    )
    smartapi_api_key: SecretStr | None = None
    smartapi_client_code: str | None = None
    # Values sent in X-ClientLocalIP / X-ClientPublicIP / X-MACAddress headers.
    # Order APIs validate the source IP against the static IP registered with the API key.
    smartapi_client_local_ip: str = "127.0.0.1"
    smartapi_client_public_ip: str | None = None
    smartapi_client_mac: str | None = None
    smartapi_http_timeout_seconds: float = 10.0

    # ---- Rate limits (requests per second / minute / hour; 0 = not limited) ----------------
    # Source: https://smartapi.angelone.in/docs/RateLimit (verified Dec 2026).
    rl_login: RateTriplet = (1, 0, 0)
    rl_generate_tokens: RateTriplet = (1, 0, 1000)
    rl_profile: RateTriplet = (3, 0, 1000)
    rl_logout: RateTriplet = (1, 0, 0)
    rl_rms: RateTriplet = (2, 0, 0)
    rl_orders: RateTriplet = (9, 500, 1000)  # place+modify+cancel combined
    rl_order_book: RateTriplet = (1, 0, 0)
    rl_trade_book: RateTriplet = (1, 0, 0)
    rl_ltp: RateTriplet = (10, 500, 5000)
    rl_position: RateTriplet = (1, 0, 0)
    rl_search_scrip: RateTriplet = (1, 0, 0)
    rl_order_details: RateTriplet = (10, 500, 5000)
    rl_holding: RateTriplet = (1, 0, 0)
    rl_all_holding: RateTriplet = (1, 0, 0)
    # The rate table says 10/s but the Market Data page says 1 req/s; the stricter value is default.
    rl_quote: RateTriplet = (1, 500, 5000)
    rl_historical: RateTriplet = (2, 40, 2000)
    rl_option_greek: RateTriplet = (1, 0, 0)
    rl_oi_data: RateTriplet = (2, 40, 2000)
    rate_limit_max_wait_seconds: float = 15.0

    # ---- Market data ----------------------------------------------------------------------
    instrument_auto_sync: bool = True
    instrument_refresh_hour_ist: int = 8  # daily refresh time (IST, 24h)
    instrument_refresh_minute_ist: int = 30
    tick_stale_seconds: float = 15.0
    option_chain_strikes_each_side: int = 20
    greeks_cache_seconds: int = 60
    portfolio_min_refresh_seconds: int = 5
    ws_heartbeat_seconds: int = 25  # docs: send "ping" at least every 30 seconds
    ws_reconnect_max_backoff_seconds: int = 60
    ws_max_subscriptions: int = 1000
    # Subscribe the dashboard indices (NIFTY, BANKNIFTY) on the market WebSocket after every login.
    ws_auto_subscribe_indices: bool = True
    # A WebSocket that has received nothing (not even a heartbeat "pong") for this long is reported
    # as stale; the connection itself is force-reconnected after 2 x heartbeat + 10 s of silence.
    ws_stale_seconds: float = 40.0

    # ---- Broker session safety ----------------------------------------------------------------
    # Minimum gap between two login attempts (Angel One answers rapid logins with HTTP 403).
    login_min_interval_seconds: float = 5.0
    # After this many consecutive logins rejected by Angel One, further attempts are blocked for
    # login_failure_cooldown_seconds (or until the credentials are changed) to avoid account lockout.
    login_max_consecutive_failures: int = 3
    login_failure_cooldown_seconds: int = 900
    # While authenticated, re-check the REST API (getProfile) when no broker call succeeded for this long.
    rest_health_check_seconds: int = 60

    # ---- Trading safety ---------------------------------------------------------------------
    live_trading_enabled: bool = False
    trading_mode: TradingMode = TradingMode.DISABLED

    @field_validator("*", mode="before")
    @classmethod
    def _parse_triplet(cls, v: object, info: ValidationInfo) -> object:
        if info.field_name and info.field_name.startswith("rl_") and isinstance(v, str):
            text = v.strip()
            raw = json.loads(text) if text.startswith("[") else text.split(",")
            parts = [int(str(p).strip()) for p in raw]
            if len(parts) != 3 or any(p < 0 for p in parts):
                raise ValueError("rate limit must be 'per_second,per_minute,per_hour' (non-negative integers)")
            return tuple(parts)
        return v

    @field_validator("credentials_encryption_previous_keys", mode="before")
    @classmethod
    def _parse_previous_keys(cls, v: object) -> object:
        if isinstance(v, str):
            text = v.strip()
            if not text:
                return []
            return json.loads(text) if text.startswith("[") else [p.strip() for p in text.split(",") if p.strip()]
        return v

    @model_validator(mode="after")
    def _check_keys(self) -> Settings:
        """Fail at startup, not at first use, when the encryption configuration is unusable."""
        from cryptography.fernet import Fernet

        keys = [self.credentials_encryption_key, *self.credentials_encryption_previous_keys]
        for i, key in enumerate(keys):
            try:
                Fernet(key.get_secret_value().encode())
            except (ValueError, TypeError) as exc:
                name = "CREDENTIALS_ENCRYPTION_KEY" if i == 0 else f"CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS[{i - 1}]"
                raise ValueError(
                    f"{name} is not a valid Fernet key (generate one with `python -m app.cli gen-key`)"
                ) from exc
        if self.ws_stale_seconds <= self.ws_heartbeat_seconds:
            raise ValueError("WS_STALE_SECONDS must be greater than WS_HEARTBEAT_SECONDS")
        if self.credentials_encryption_key.get_secret_value() == self.app_session_secret.get_secret_value():
            raise ValueError("CREDENTIALS_ENCRYPTION_KEY must differ from APP_SESSION_SECRET")
        if self.is_production:
            problems = []
            pw_hash = self.app_admin_password_hash.get_secret_value() if self.app_admin_password_hash else ""
            if not pw_hash.startswith("$argon2"):
                problems.append("APP_ADMIN_PASSWORD_HASH must be an argon2 hash (python -m app.cli hash-password)")
            if len(self.app_session_secret.get_secret_value()) < 32:
                problems.append("APP_SESSION_SECRET must be at least 32 characters (python -m app.cli gen-secret)")
            if not self.cookie_secure:
                problems.append("COOKIE_SECURE must be true in production")
            if problems:
                raise ValueError("production configuration: " + "; ".join(problems))
        return self

    @property
    def sqlalchemy_url(self) -> str:
        return database_url_with_password(self.database_url, self.database_password)

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def trading_allowed(self) -> bool:
        """Live order routing requires BOTH flags to be explicitly enabled by the owner."""
        return self.live_trading_enabled and self.trading_mode == TradingMode.LIVE


# Secret settings that may be supplied as files (Docker/Kubernetes secrets) instead of variables.
SECRET_SETTINGS = (
    "app_session_secret",
    "credentials_encryption_key",
    "credentials_encryption_previous_keys",
    "app_admin_password_hash",
    "database_password",
    "smartapi_api_key",
)


class SettingsError(RuntimeError):
    """The configuration is invalid. The message names settings but never contains their values."""


def secrets_dir() -> str | None:
    """Directory with one file per secret setting, named after it (e.g. credentials_encryption_key).

    SECRETS_DIR, default /run/secrets (where Docker mounts secrets); None if the directory does not exist.
    Precedence: environment variable > .env file > secret file.
    """
    path = os.environ.get("SECRETS_DIR", "/run/secrets")
    return path if path and os.path.isdir(path) else None


def secret_sources() -> dict[str, str]:
    """Where each secret setting comes from: environment, .env file, secret file or unset (names only)."""
    env_names = {k.lower() for k in os.environ}
    try:
        with open(".env", encoding="utf-8") as fh:
            dotenv = {m.group(1).lower() for m in re.finditer(r"(?m)^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", fh.read())}
    except OSError:
        dotenv = set()
    folder = secrets_dir()
    files = {f.lower() for f in os.listdir(folder)} if folder else set()
    out = {}
    for name in SECRET_SETTINGS:
        if name in env_names:
            out[name] = "environment"
        elif name in dotenv:
            out[name] = ".env file"
        elif name in files:
            out[name] = "secret file"
        else:
            out[name] = "unset"
    return out


def database_url_with_password(url: str, password: SecretStr | None) -> str:
    if password is None or not password.get_secret_value():
        return url
    from sqlalchemy.engine import make_url

    return make_url(url).set(password=password.get_secret_value()).render_as_string(hide_password=False)


def describe_validation_error(exc: ValidationError) -> str:
    """Field names and messages only: pydantic's own text includes the input, i.e. other secrets."""
    lines = []
    for err in exc.errors(include_input=False, include_url=False, include_context=False):
        msg = str(err["msg"]).removeprefix("Value error, ")
        loc = ".".join(str(p) for p in err["loc"]).upper()
        lines.append(f"{loc}: {msg}" if loc else msg)
    return "invalid configuration (values are never shown):\n  " + "\n  ".join(lines)


def load_settings() -> Settings:
    try:
        return Settings(_secrets_dir=secrets_dir())
    except ValidationError as exc:
        raise SettingsError(describe_validation_error(exc)) from None


@lru_cache
def get_settings() -> Settings:
    return load_settings()
