"""Runtime holder for the SmartAPI API key + masking helpers.

The API key can come from the environment (SMARTAPI_API_KEY) or from encrypted credential storage
(saved from the Broker Connection page). Every component that needs it (REST headers, market
WebSocket, order WebSocket) reads it from this single holder at call time, so saving a new key takes
effect without a restart.
"""

from __future__ import annotations

from app.config import Settings
from app.logging_setup import register_secret


class ApiKeyHolder:
    def __init__(self, key: str | None = None, source: str | None = None) -> None:
        self._key: str | None = None
        self.source: str | None = None
        self.set(key, source)

    @classmethod
    def from_settings(cls, settings: Settings) -> ApiKeyHolder:
        key = settings.smartapi_api_key.get_secret_value() if settings.smartapi_api_key else None
        return cls(key, "environment" if key else None)

    def set(self, key: str | None, source: str | None) -> None:
        key = (key or "").strip() or None
        self._key = key
        self.source = source if key else None
        if key:
            register_secret(key)

    def get(self) -> str | None:
        return self._key

    @property
    def configured(self) -> bool:
        return self._key is not None


def mask(value: str | None, keep_start: int = 2, keep_end: int = 2) -> str | None:
    """Mask a credential for display: 'A1234567' -> 'A1****67'. Short values are fully masked."""
    if not value:
        return None
    if len(value) <= keep_start + keep_end + 1:
        return "*" * len(value)
    return value[:keep_start] + "*" * (len(value) - keep_start - keep_end) + value[-keep_end:]
