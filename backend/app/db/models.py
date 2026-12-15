"""ORM models. Schema changes MUST go through Alembic migrations (alembic/versions)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

IST = ZoneInfo("Asia/Kolkata")


def now_ist() -> datetime:
    """All timestamps are written in IST so SQLite (which drops offsets) and PostgreSQL agree."""
    return datetime.now(tz=IST)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_ist, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_ist, server_default=func.now(), onupdate=now_ist
    )


# ------------------------------------------------------------------------------------------------
# Broker credentials & sessions (all secrets Fernet-encrypted)
# ------------------------------------------------------------------------------------------------
class BrokerCredential(TimestampMixin, Base):
    __tablename__ = "broker_credentials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_code: Mapped[str] = mapped_column(String(32), unique=True)
    pin_enc: Mapped[str | None] = mapped_column(Text)  # stored only if owner opts in
    totp_secret_enc: Mapped[str | None] = mapped_column(Text)  # stored only if owner opts in


class BrokerSession(TimestampMixin, Base):
    __tablename__ = "broker_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_code: Mapped[str] = mapped_column(String(32), index=True)
    jwt_token_enc: Mapped[str] = mapped_column(Text)
    refresh_token_enc: Mapped[str] = mapped_column(Text)
    feed_token_enc: Mapped[str] = mapped_column(Text)
    jwt_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    session_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    profile: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    last_validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_reason: Mapped[str | None] = mapped_column(String(64))


# ------------------------------------------------------------------------------------------------
# Instrument master
# ------------------------------------------------------------------------------------------------
class InstrumentMasterVersion(Base):
    __tablename__ = "instrument_master_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_ist, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_url: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64))
    record_count: Mapped[int] = mapped_column(Integer, default=0)
    rejected_count: Mapped[int] = mapped_column(Integer, default=0)
    inserted_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_count: Mapped[int] = mapped_column(Integer, default=0)
    deactivated_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="RUNNING")  # RUNNING|SUCCESS|FAILED|UNCHANGED
    error: Mapped[str | None] = mapped_column(Text)


class Instrument(Base):
    __tablename__ = "instruments"
    __table_args__ = (
        UniqueConstraint("exch_seg", "token", name="uq_instrument_exch_token"),
        Index("ix_instr_underlying", "exch_seg", "name", "instrument_type", "expiry"),
        Index("ix_instr_symbol", "symbol"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exch_seg: Mapped[str] = mapped_column(String(8))
    token: Mapped[str] = mapped_column(String(32))
    symbol: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(64))
    expiry: Mapped[date | None] = mapped_column(Date)
    # Strike/tick are stored in real price units (master file scale divided out).
    strike: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    tick_size: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    lot_size: Mapped[int] = mapped_column(Integer)
    instrument_type: Mapped[str] = mapped_column(String(16))
    option_type: Mapped[str | None] = mapped_column(String(2))  # CE / PE / None
    freeze_qty: Mapped[int | None] = mapped_column(Integer)
    raw_strike: Mapped[str | None] = mapped_column(String(32))
    raw_tick_size: Mapped[str | None] = mapped_column(String(32))
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    first_seen_version_id: Mapped[int | None] = mapped_column(ForeignKey("instrument_master_versions.id"))
    last_seen_version_id: Mapped[int | None] = mapped_column(ForeignKey("instrument_master_versions.id"))


# ------------------------------------------------------------------------------------------------
# Historical candle cache (broker data only; never synthetic)
# ------------------------------------------------------------------------------------------------
class Candle(Base):
    __tablename__ = "candles"
    __table_args__ = (
        UniqueConstraint("exchange", "token", "interval", "ts", name="uq_candle"),
        Index("ix_candle_lookup", "exchange", "token", "interval", "ts"),
    )

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    exchange: Mapped[str] = mapped_column(String(8))
    token: Mapped[str] = mapped_column(String(32))
    interval: Mapped[str] = mapped_column(String(16))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    open: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    high: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    low: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    close: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    volume: Mapped[int] = mapped_column(BigInteger)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_ist, server_default=func.now())


class CandleCoverage(Base):
    """Fully-past ranges already fetched from the broker (so they are served from cache)."""

    __tablename__ = "candle_coverage"
    __table_args__ = (Index("ix_coverage_lookup", "exchange", "token", "interval"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exchange: Mapped[str] = mapped_column(String(8))
    token: Mapped[str] = mapped_column(String(32))
    interval: Mapped[str] = mapped_column(String(16))
    from_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    to_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_ist, server_default=func.now())


# ------------------------------------------------------------------------------------------------
# Watchlist
# ------------------------------------------------------------------------------------------------
class WatchlistItem(Base):
    __tablename__ = "watchlist_items"
    __table_args__ = (UniqueConstraint("exch_seg", "token", name="uq_watch_exch_token"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exch_seg: Mapped[str] = mapped_column(String(8))
    token: Mapped[str] = mapped_column(String(32))
    symbol: Mapped[str] = mapped_column(String(64))
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_ist, server_default=func.now())


# ------------------------------------------------------------------------------------------------
# Orders (local intent + broker synchronisation) and audit log
# ------------------------------------------------------------------------------------------------
class OrderRecord(TimestampMixin, Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True)
    client_code: Mapped[str] = mapped_column(String(32), index=True)
    action: Mapped[str] = mapped_column(String(8))  # PLACE | MODIFY | CANCEL
    request: Mapped[dict[str, Any]] = mapped_column(JSON)
    # Local lifecycle: PENDING_SUBMIT | SUBMITTED | SUBMIT_FAILED | BLOCKED
    local_state: Mapped[str] = mapped_column(String(16))
    broker_order_id: Mapped[str | None] = mapped_column(String(64), index=True)
    unique_order_id: Mapped[str | None] = mapped_column(String(64), index=True)
    # Broker-reported status (e.g. open, complete, rejected, cancelled). Never assumed.
    broker_status: Mapped[str | None] = mapped_column(String(32))
    broker_status_text: Mapped[str | None] = mapped_column(Text)
    filled_qty: Mapped[int | None] = mapped_column(Integer)
    average_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_ist, server_default=func.now(), index=True
    )
    actor: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64), index=True)
    outcome: Mapped[str] = mapped_column(String(16))
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON)
