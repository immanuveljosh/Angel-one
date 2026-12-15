"""Encrypted storage of the owner's Angel One credentials (API key, client code, PIN, TOTP secret).

* Values are Fernet-encrypted at rest (CREDENTIALS_ENCRYPTION_KEY) and registered with the log
  redaction filter as soon as they are seen.
* Nothing stored here is ever returned to the browser: ``view()`` only reports whether each value is
  configured plus a masked hint (never the PIN or TOTP secret, not even partially).
* A stored API key overrides SMARTAPI_API_KEY from the environment and takes effect immediately.
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
from typing import Any

import pyotp
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import AuditLog, BrokerCredential
from app.logging_setup import register_secret
from app.security.crypto import CryptoError, decrypt, encrypt
from app.smartapi.credentials import ApiKeyHolder, mask
from app.smartapi.errors import InputError

log = logging.getLogger(__name__)

_CLIENT_CODE = re.compile(r"^[A-Z0-9]{3,32}$")
_PIN = re.compile(r"^\d{4,12}$")
_API_KEY = re.compile(r"^[A-Za-z0-9_\-]{4,64}$")


def normalize_api_key(v: str) -> str:
    v = v.strip()
    if not _API_KEY.match(v):
        raise InputError("API key must be 4-64 letters/digits (as shown in the SmartAPI 'My Apps' page)")
    return v


def normalize_client_code(v: str) -> str:
    v = v.strip().upper()
    if not _CLIENT_CODE.match(v):
        raise InputError("client code must be 3-32 letters/digits")
    return v


def normalize_pin(v: str) -> str:
    v = v.strip()
    if not _PIN.match(v):
        raise InputError("PIN must be 4-12 digits (your Angel One MPIN)")
    return v


def normalize_totp_secret(v: str) -> str:
    v = re.sub(r"\s+", "", v).upper()
    if len(v) < 16:
        raise InputError("TOTP secret looks too short; use the key shown when enabling TOTP (not the 6-digit code)")
    try:
        base64.b32decode(v + "=" * (-len(v) % 8), casefold=True)
        pyotp.TOTP(v).now()
    except (binascii.Error, ValueError) as exc:
        raise InputError("TOTP secret is not valid base32") from exc
    return v


class BrokerCredentialStore:
    def __init__(self, settings: Settings, sessionmaker: async_sessionmaker[AsyncSession], api_key: ApiKeyHolder):
        self._s = settings
        self._db = sessionmaker
        self._api_key = api_key

    async def _row(self, db: AsyncSession) -> BrokerCredential | None:
        rows = (await db.execute(select(BrokerCredential).order_by(BrokerCredential.id))).scalars().all()
        return rows[0] if rows else None

    async def load(self) -> None:
        """At startup: a stored API key (if any) overrides the environment value."""
        async with self._db() as db:
            row = await self._row(db)
        if row is None:
            return
        try:
            for enc in (row.pin_enc, row.totp_secret_enc):
                register_secret(decrypt(enc) if enc else None)
            key = decrypt(row.api_key_enc) if row.api_key_enc else None
        except CryptoError:
            log.error("saved broker credentials cannot be decrypted with the configured key; save them again")
            return
        if key:
            self._api_key.set(key, "stored")

    async def view(self) -> dict[str, Any]:
        async with self._db() as db:
            row = await self._row(db)
        key = self._api_key.get()
        # stored but not decryptable (e.g. a backup restored with another key) counts as not configured
        unreadable = [
            name
            for name, enc in (
                ("api_key", row.api_key_enc if row else None),
                ("pin", row.pin_enc if row else None),
                ("totp_secret", row.totp_secret_enc if row else None),
            )
            if enc and not _decrypts(enc)
        ]
        has_pin = bool(row and row.pin_enc) and "pin" not in unreadable
        has_secret = bool(row and row.totp_secret_enc) and "totp_secret" not in unreadable
        return {
            "api_key": {
                "configured": key is not None,
                # last 2 characters only, fixed width: API keys are short (8 chars), so a start+end
                # hint would reveal half of the key and its length
                "masked": (f"****{key[-2:]}" if len(key) >= 8 else "****") if key else None,
                "source": self._api_key.source,
            },
            "client_code": {"configured": row is not None, "masked": mask(row.client_code) if row else None},
            "pin": {"configured": has_pin, "masked": "••••" if has_pin else None},
            "totp_secret": {"configured": has_secret, "masked": "configured" if has_secret else None},
            "complete": key is not None and row is not None and has_pin and has_secret,
            "unreadable": unreadable,
            "updated_at": row.updated_at.isoformat() if row and row.updated_at else None,
        }

    async def client_code(self) -> str | None:
        async with self._db() as db:
            row = await self._row(db)
        return row.client_code if row else None

    async def missing(self) -> list[str]:
        v = await self.view()
        return [k for k in ("api_key", "client_code", "pin", "totp_secret") if not v[k]["configured"]]

    async def changed_fields(
        self,
        *,
        api_key: str | None = None,
        client_code: str | None = None,
        pin: str | None = None,
        totp_secret: str | None = None,
    ) -> list[str]:
        """Which submitted values differ from what is stored (validates them first; raises InputError)."""
        new = {
            "api_key": normalize_api_key(api_key) if api_key else None,
            "client_code": normalize_client_code(client_code) if client_code else None,
            "pin": normalize_pin(pin) if pin else None,
            "totp_secret": normalize_totp_secret(totp_secret) if totp_secret else None,
        }
        async with self._db() as db:
            row = await self._row(db)

        def stored(enc: str | None) -> str | None:
            try:
                return decrypt(enc) if enc else None
            except CryptoError:
                return None

        current = {
            "api_key": self._api_key.get(),
            "client_code": row.client_code if row else None,
            "pin": stored(row.pin_enc) if row else None,
            "totp_secret": stored(row.totp_secret_enc) if row else None,
        }
        return [k for k, v in new.items() if v is not None and v != current[k]]

    async def save(
        self,
        *,
        api_key: str | None = None,
        client_code: str | None = None,
        pin: str | None = None,
        totp_secret: str | None = None,
        actor: str = "owner",
    ) -> dict[str, Any]:
        """Partial update: fields left as None keep their stored value."""
        key = normalize_api_key(api_key) if api_key else None
        code = normalize_client_code(client_code) if client_code else None
        p = normalize_pin(pin) if pin else None
        secret = normalize_totp_secret(totp_secret) if totp_secret else None
        for v in (key, p, secret):
            register_secret(v)
        changed = [n for n, v in (("api_key", key), ("client_code", code), ("pin", p), ("totp_secret", secret)) if v]
        async with self._db() as db:
            row = await self._row(db)
            if row is None:
                if code is None:
                    raise InputError("client code is required the first time credentials are saved")
                row = BrokerCredential(client_code=code)
                db.add(row)
            elif code is not None and code != row.client_code:
                row.client_code = code
            if key is not None:
                row.api_key_enc = encrypt(key)
            if p is not None:
                row.pin_enc = encrypt(p)
            if secret is not None:
                row.totp_secret_enc = encrypt(secret)
            await db.flush()  # assign row.id before removing any other (legacy) credential rows
            await db.execute(delete(BrokerCredential).where(BrokerCredential.id != row.id))
            db.add(
                AuditLog(
                    actor=actor,
                    action="broker.credentials.save",
                    outcome="success",
                    details={"fields": changed},
                )
            )
            await db.commit()
        if key is not None:
            self._api_key.set(key, "stored")
        return await self.view()

    async def clear(self, actor: str = "owner") -> dict[str, Any]:
        async with self._db() as db:
            await db.execute(delete(BrokerCredential))
            db.add(AuditLog(actor=actor, action="broker.credentials.clear", outcome="success", details=None))
            await db.commit()
        env_key = self._s.smartapi_api_key.get_secret_value() if self._s.smartapi_api_key else None
        self._api_key.set(env_key, "environment" if env_key else None)
        return await self.view()


def _decrypts(enc: str) -> bool:
    try:
        decrypt(enc)
    except CryptoError:
        return False
    return True
