"""Structured logging with mandatory secret redaction.

Every record passes through :class:`RedactionFilter`, which masks JWTs, bearer tokens and
any value registered via :func:`register_secret` (API key, PIN, refresh/feed tokens...).
"""

from __future__ import annotations

import logging
import re
import sys
import threading
from typing import Any

import orjson

_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}(?:\.[A-Za-z0-9_\-]*)?")
_BEARER_RE = re.compile(r"(?i)bearer\s+[A-Za-z0-9_\-\.=]+")
_KV_RE = re.compile(
    r"(?i)(\"?(?:password|pin|totp|jwttoken|refreshtoken|feedtoken|authorization|x-privatekey|"
    r"x-api-key|x-feed-token|api_key|apikey|secret|token|ticket)\"?\s*[:=]\s*\"?)([^\"\s,}&]+)"
)

_secrets: set[str] = set()
_lock = threading.Lock()
MASK = "***REDACTED***"


def register_secret(value: str | None) -> None:
    """Register a concrete secret value so it is masked wherever it appears in logs."""
    if value and len(value) >= 4:
        with _lock:
            _secrets.add(value)


def redact(text: str) -> str:
    if not text:
        return text
    with _lock:
        known = sorted(_secrets, key=len, reverse=True)
    for s in known:
        if s in text:
            text = text.replace(s, MASK)
    text = _JWT_RE.sub(MASK, text)
    text = _BEARER_RE.sub("Bearer " + MASK, text)
    text = _KV_RE.sub(lambda m: m.group(1) + MASK, text)
    return text


def redact_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, dict):
        return {k: (MASK if _is_secret_key(str(k)) else redact_obj(v)) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [redact_obj(v) for v in obj]
    return obj


_SECRET_KEYS = {
    "password",
    "pin",
    "totp",
    "jwttoken",
    "refreshtoken",
    "feedtoken",
    "authorization",
    "x-privatekey",
    "x-api-key",
    "x-feed-token",
    "api_key",
    "apikey",
    "totp_secret",
}


def _is_secret_key(key: str) -> bool:
    return key.lower().replace("_", "") in {k.replace("_", "") for k in _SECRET_KEYS}


class RedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        record.msg = redact(msg)
        record.args = None
        if record.exc_info and record.exc_info[1] is not None:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        extra = getattr(record, "ctx", None)
        if extra is not None:
            record.ctx = redact_obj(extra)
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        ctx = getattr(record, "ctx", None)
        if ctx:
            payload["ctx"] = ctx
        if record.exc_text:
            payload["exc"] = record.exc_text
        return orjson.dumps(payload, default=str).decode()


def configure_logging(level: str = "INFO", json_output: bool = True) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(RedactionFilter())
    handler.setFormatter(
        JsonFormatter() if json_output else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())
    # Uvicorn installs its own handlers (access log lines include query strings such as the one-time
    # WebSocket ticket); route them through the redacting handler instead.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    for noisy in ("httpx", "httpcore", "websockets"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
