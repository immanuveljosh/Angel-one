"""Re-encryption of stored broker secrets after an encryption-key change (see app.security.crypto)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import BrokerCredential, BrokerSession
from app.security.crypto import CryptoError, decrypt, reencrypt

ENCRYPTED_COLUMNS: list[tuple[type[Any], tuple[str, ...]]] = [
    (BrokerCredential, ("api_key_enc", "pin_enc", "totp_secret_enc")),
    (BrokerSession, ("jwt_token_enc", "refresh_token_enc", "feed_token_enc")),
]


async def rotate_encryption_key(sessionmaker: async_sessionmaker[AsyncSession]) -> dict[str, int]:
    """Re-encrypt every stored secret with the current primary key, in one transaction.

    Fails without writing anything if any value cannot be decrypted with the configured keys.
    """
    counts: dict[str, int] = {}
    async with sessionmaker() as db:
        for model, cols in ENCRYPTED_COLUMNS:
            rows = (await db.execute(select(model))).scalars().all()
            n = 0
            for row in rows:
                for col in cols:
                    value = getattr(row, col)
                    if value:
                        setattr(row, col, reencrypt(value))
                        n += 1
            counts[model.__tablename__] = n
        await db.commit()
    return counts


async def undecryptable_values(sessionmaker: async_sessionmaker[AsyncSession]) -> list[str]:
    """Stored values the configured keys cannot decrypt (e.g. the key was changed without rotation).

    Only active sessions are checked; ended ones are never used again.
    """
    problems: list[str] = []
    async with sessionmaker() as db:
        for model, cols in ENCRYPTED_COLUMNS:
            stmt = select(model)
            if model is BrokerSession:
                stmt = stmt.where(BrokerSession.active.is_(True))
            for row in (await db.execute(stmt)).scalars().all():
                for col in cols:
                    try:
                        decrypt(getattr(row, col))
                    except CryptoError:
                        problems.append(f"{model.__tablename__}.{col} (id {row.id})")
    return problems
