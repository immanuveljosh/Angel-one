"""Encryption of broker secrets at rest (Fernet / AES-128-CBC + HMAC-SHA256)."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings


class CryptoError(RuntimeError):
    pass


def _fernet() -> Fernet:
    key = get_settings().credentials_encryption_key.get_secret_value()
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError) as exc:  # pragma: no cover - configuration error
        raise CryptoError(
            "CREDENTIALS_ENCRYPTION_KEY must be a urlsafe-base64 32-byte Fernet key "
            "(generate with `python -m app.cli gen-key`)"
        ) from exc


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
        raise CryptoError("stored credential could not be decrypted (wrong key?)") from exc
