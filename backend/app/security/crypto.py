"""Encryption of broker secrets at rest (Fernet / AES-128-CBC + HMAC-SHA256).

Key management:
* CREDENTIALS_ENCRYPTION_KEY encrypts everything new. It lives only in the environment / secret
  store, never in the database, so a database backup on its own does not reveal any secret.
* CREDENTIALS_ENCRYPTION_PREVIOUS_KEYS (optional) are accepted for decryption only, so the key can be
  rotated without downtime: add the new key, move the old one to the previous list, run
  ``python -m app.cli rotate-encryption-key`` (re-encrypts every stored value), then drop the old key.
"""

from __future__ import annotations

import hashlib

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.config import get_settings


class CryptoError(RuntimeError):
    pass


def _keys() -> list[str]:
    s = get_settings()
    return [s.credentials_encryption_key.get_secret_value()] + [
        k.get_secret_value() for k in s.credentials_encryption_previous_keys
    ]


def _fernet() -> MultiFernet:
    try:
        return MultiFernet([Fernet(k.encode()) for k in _keys()])
    except (ValueError, TypeError) as exc:  # pragma: no cover - rejected by Settings validation
        raise CryptoError(
            "CREDENTIALS_ENCRYPTION_KEY must be a urlsafe-base64 32-byte Fernet key "
            "(generate with `python -m app.cli gen-key`)"
        ) from exc


def key_fingerprint() -> str:
    """Non-secret identifier of the active key (first 12 hex chars of its SHA-256), for diagnostics."""
    return hashlib.sha256(_keys()[0].encode()).hexdigest()[:12]


def encrypt(plaintext: str | None) -> str | None:
    if plaintext is None:
        return None
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(ciphertext: str | None) -> str | None:
    if ciphertext is None:
        return None
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise CryptoError("stored credential could not be decrypted (wrong or rotated-out key?)") from exc


def reencrypt(ciphertext: str | None) -> str | None:
    """Re-encrypt a stored value with the current primary key (MultiFernet.rotate)."""
    if not ciphertext:
        return ciphertext
    try:
        return _fernet().rotate(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise CryptoError("stored value could not be decrypted with any configured key") from exc
