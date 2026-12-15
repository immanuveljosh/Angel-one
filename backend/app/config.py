"""Application configuration.

Every external URL, rate limit and safety flag is configurable through environment
variables (see ``.env.example``). Nothing broker-related is hardcoded elsewhere.
"""

from __future__ import annotations

import json
from enum import StrEnum
from functools import lru_cache
from typing import Annotated

from pydantic import Field, SecretStr, ValidationInfo, field_validator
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

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def trading_allowed(self) -> bool:
        """Live order routing requires BOTH flags to be explicitly enabled by the owner."""
        return self.live_trading_enabled and self.trading_mode == TradingMode.LIVE


@lru_cache
def get_settings() -> Settings:
    return Settings()
