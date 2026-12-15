"""Order management infrastructure (live execution DISABLED by default).

Safety model:
* Routing requires LIVE_TRADING_ENABLED=true AND TRADING_MODE=LIVE (owner decision). Otherwise every
  attempt is rejected with TradingDisabledError and recorded in the audit log.
* There is no strategy, signal or automatic order placement anywhere in this code base; orders are
  only ever created by an authenticated owner request.
* Every request needs an Idempotency-Key; a repeated key returns the original record and never
  re-submits. The order intent is persisted BEFORE it is sent to the broker.
* A broker "success" with an orderid only means the order was accepted for processing. Status is
  never assumed: it is synchronised from the order details endpoint, order book and order-update
  WebSocket. A network timeout on submit is recorded as SUBMIT_UNCERTAIN and reconciled from the
  order book using the order tag - never blindly retried.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import AuditLog, OrderRecord
from app.services.instruments import InstrumentService
from app.smartapi.constants import (
    DURATIONS,
    ORDER_EXCHANGES,
    ORDER_TAG_MAX_LEN,
    ORDER_TYPES,
    ORDER_VARIETIES,
    PRODUCT_TYPES,
    TRANSACTION_TYPES,
    Route,
)
from app.smartapi.errors import (
    ApiUnavailableError,
    InputError,
    SmartApiError,
    TradingDisabledError,
)
from app.smartapi.session import BrokerSessionManager

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
TERMINAL_STATUSES = {"complete", "rejected", "cancelled"}


class PlaceOrderRequest(BaseModel):
    variety: Literal[ORDER_VARIETIES] = "NORMAL"  # type: ignore[valid-type]
    tradingsymbol: str = Field(min_length=1, max_length=64)
    symboltoken: str = Field(min_length=1, max_length=32)
    exchange: Literal[ORDER_EXCHANGES]  # type: ignore[valid-type]
    transactiontype: Literal[TRANSACTION_TYPES]  # type: ignore[valid-type]
    ordertype: Literal[ORDER_TYPES]  # type: ignore[valid-type]
    producttype: Literal[PRODUCT_TYPES]  # type: ignore[valid-type]
    duration: Literal[DURATIONS] = "DAY"  # type: ignore[valid-type]
    quantity: int = Field(gt=0)
    price: Decimal = Decimal("0")
    triggerprice: Decimal = Decimal("0")
    squareoff: Decimal = Decimal("0")
    stoploss: Decimal = Decimal("0")
    ordertag: str | None = Field(default=None, max_length=ORDER_TAG_MAX_LEN)

    @field_validator("price", "triggerprice", "squareoff", "stoploss")
    @classmethod
    def _non_negative(cls, v: Decimal) -> Decimal:
        if v < 0:
            raise ValueError("must be >= 0")
        return v


class ModifyOrderRequest(BaseModel):
    variety: Literal[ORDER_VARIETIES] = "NORMAL"  # type: ignore[valid-type]
    orderid: str = Field(min_length=1, max_length=64)
    tradingsymbol: str
    symboltoken: str
    exchange: Literal[ORDER_EXCHANGES]  # type: ignore[valid-type]
    ordertype: Literal[ORDER_TYPES]  # type: ignore[valid-type]
    producttype: Literal[PRODUCT_TYPES]  # type: ignore[valid-type]
    duration: Literal[DURATIONS] = "DAY"  # type: ignore[valid-type]
    quantity: int = Field(gt=0)
    price: Decimal = Decimal("0")
    triggerprice: Decimal = Decimal("0")


class CancelOrderRequest(BaseModel):
    variety: Literal[ORDER_VARIETIES] = "NORMAL"  # type: ignore[valid-type]
    orderid: str = Field(min_length=1, max_length=64)


def _is_multiple(value: Decimal, step: Decimal) -> bool:
    try:
        return (value / step) == (value / step).to_integral_value()
    except (InvalidOperation, ZeroDivisionError):
        return False


def tag_for(idempotency_key: str) -> str:
    """Deterministic broker order tag (<20 chars) used to reconcile uncertain submissions."""
    return "nt" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:16]


class OrderService:
    def __init__(
        self,
        settings: Settings,
        session: BrokerSessionManager,
        instruments: InstrumentService,
        sessionmaker: async_sessionmaker[AsyncSession],
    ) -> None:
        self._s = settings
        self._session = session
        self._instruments = instruments
        self._db = sessionmaker

    def trading_status(self) -> dict[str, Any]:
        return {
            "live_trading_enabled": self._s.live_trading_enabled,
            "trading_mode": self._s.trading_mode.value,
            "order_routing_allowed": self._s.trading_allowed,
            "note": "Order routing requires LIVE_TRADING_ENABLED=true and TRADING_MODE=LIVE.",
        }

    # ------------------------------------------------------------------ validation
    async def validate_place(self, req: PlaceOrderRequest) -> dict[str, Any]:
        inst = await self._instruments.get(req.exchange, req.symboltoken)
        if inst is None or not inst.active:
            raise InputError(f"instrument {req.exchange}:{req.symboltoken} not found in the active instrument master")
        if inst.symbol != req.tradingsymbol:
            raise InputError(f"tradingsymbol does not match instrument master ({inst.symbol})")
        if req.quantity % inst.lot_size != 0:
            raise InputError(f"quantity must be a multiple of the lot size {inst.lot_size}")
        if inst.freeze_qty and req.quantity > inst.freeze_qty:
            raise InputError(f"quantity exceeds the exchange freeze quantity {inst.freeze_qty}")
        tick = Decimal(inst.tick_size) if inst.tick_size else None
        if req.ordertype in ("LIMIT", "STOPLOSS_LIMIT"):
            if req.price <= 0:
                raise InputError("price is required for LIMIT / STOPLOSS_LIMIT orders")
            if tick and not _is_multiple(req.price, tick):
                raise InputError(f"price must be a multiple of the tick size {tick}")
        elif req.price != 0:
            raise InputError("price must be 0 for MARKET / STOPLOSS_MARKET orders")
        if req.ordertype in ("STOPLOSS_LIMIT", "STOPLOSS_MARKET"):
            if req.variety != "STOPLOSS":
                raise InputError("stop-loss order types require variety STOPLOSS")
            if req.triggerprice <= 0:
                raise InputError("triggerprice is required for stop-loss orders")
            if tick and not _is_multiple(req.triggerprice, tick):
                raise InputError(f"triggerprice must be a multiple of the tick size {tick}")
        elif req.triggerprice != 0:
            raise InputError("triggerprice is only valid for stop-loss orders")
        if req.variety == "ROBO" and (req.squareoff <= 0 or req.stoploss <= 0 or req.producttype != "BO"):
            raise InputError("ROBO (bracket) orders require producttype BO, squareoff and stoploss")
        if req.exchange == "MCX" and req.duration == "IOC":
            raise InputError("IOC orders are not allowed for the commodities segment")
        return {"lot_size": inst.lot_size, "tick_size": float(tick) if tick else None, "freeze_qty": inst.freeze_qty}

    # ------------------------------------------------------------------ place / modify / cancel
    async def place(self, req: PlaceOrderRequest, *, idempotency_key: str, actor: str) -> dict[str, Any]:
        existing = await self._find(idempotency_key)
        if existing is not None:
            return self._to_dict(existing) | {"duplicate_request": True}
        await self.validate_place(req)
        payload = self._payload(req, idempotency_key)
        return await self._submit("PLACE", Route.PLACE_ORDER, payload, idempotency_key, actor)

    async def modify(self, req: ModifyOrderRequest, *, idempotency_key: str, actor: str) -> dict[str, Any]:
        existing = await self._find(idempotency_key)
        if existing is not None:
            return self._to_dict(existing) | {"duplicate_request": True}
        payload = {k: (str(v) if isinstance(v, Decimal | int) else v) for k, v in req.model_dump().items()}
        return await self._submit("MODIFY", Route.MODIFY_ORDER, payload, idempotency_key, actor)

    async def cancel(self, req: CancelOrderRequest, *, idempotency_key: str, actor: str) -> dict[str, Any]:
        existing = await self._find(idempotency_key)
        if existing is not None:
            return self._to_dict(existing) | {"duplicate_request": True}
        return await self._submit("CANCEL", Route.CANCEL_ORDER, req.model_dump(), idempotency_key, actor)

    @staticmethod
    def _payload(req: PlaceOrderRequest, idempotency_key: str) -> dict[str, Any]:
        d = req.model_dump()
        d["ordertag"] = req.ordertag or tag_for(idempotency_key)
        for k in ("price", "triggerprice", "squareoff", "stoploss", "quantity"):
            d[k] = str(d[k])
        return d

    async def _submit(self, action: str, route: Route, payload: dict[str, Any], key: str, actor: str) -> dict[str, Any]:
        client = self._session.client_code or "unknown"
        if not self._s.trading_allowed:
            rec = await self._record(
                key, client, action, payload, local_state="BLOCKED", error="live trading is disabled by configuration"
            )
            await self._audit(actor, f"order.{action.lower()}", "blocked", {"order_id": rec.id})
            raise TradingDisabledError(
                "Live order routing is disabled (LIVE_TRADING_ENABLED=false / TRADING_MODE=DISABLED)",
                http_status=403,
            )
        rec = await self._record(key, client, action, payload, local_state="PENDING_SUBMIT")
        try:
            data = await self._session.call("POST", route, body=payload, allow_refresh_retry=False)
        except ApiUnavailableError as exc:
            await self._update(rec.id, local_state="SUBMIT_UNCERTAIN", error=exc.message)
            await self._audit(actor, f"order.{action.lower()}", "uncertain", {"order_id": rec.id, **exc.to_dict()})
            raise
        except SmartApiError as exc:
            await self._update(rec.id, local_state="SUBMIT_FAILED", error=exc.message)
            await self._audit(actor, f"order.{action.lower()}", "failed", {"order_id": rec.id, **exc.to_dict()})
            raise
        data = data or {}
        await self._update(
            rec.id,
            local_state="SUBMITTED",
            broker_order_id=str(data.get("orderid") or "") or None,
            unique_order_id=str(data.get("uniqueorderid") or "") or None,
            error=None,
        )
        await self._audit(actor, f"order.{action.lower()}", "submitted", {"order_id": rec.id})
        rec2 = await self.sync(rec.id)
        return rec2

    # ------------------------------------------------------------------ synchronisation
    async def sync(self, record_id: int) -> dict[str, Any]:
        async with self._db() as db:
            rec = await db.get(OrderRecord, record_id)
        if rec is None:
            raise InputError("order record not found")
        if rec.unique_order_id:
            try:
                data = await self._session.call(
                    "GET", Route.ORDER_DETAILS, path_params={"unique_order_id": rec.unique_order_id}
                )
                if isinstance(data, dict):
                    await self.apply_broker_order(data)
            except SmartApiError as exc:
                await self._update(rec.id, error=f"status sync failed: {exc.message}")
        elif rec.local_state == "SUBMIT_UNCERTAIN":
            await self.reconcile_uncertain(rec.id)
        async with self._db() as db:
            fresh = await db.get(OrderRecord, record_id)
        assert fresh is not None
        return self._to_dict(fresh)

    async def reconcile_uncertain(self, record_id: int) -> None:
        async with self._db() as db:
            rec = await db.get(OrderRecord, record_id)
        if rec is None or rec.action != "PLACE":
            return
        tag = rec.request.get("ordertag")
        book = await self._session.call("GET", Route.ORDER_BOOK) or []
        for o in book:
            if tag and o.get("ordertag") == tag:
                await self._update(
                    rec.id,
                    local_state="SUBMITTED",
                    broker_order_id=str(o.get("orderid")),
                    unique_order_id=o.get("uniqueorderid"),
                )
                await self.apply_broker_order(o)
                return

    async def apply_broker_order(self, o: dict[str, Any]) -> None:
        """Apply a broker order snapshot (details API, order book row or order-WS orderData)."""
        uid = o.get("uniqueorderid")
        oid = str(o.get("orderid") or "") or None
        if not uid and not oid:
            return
        async with self._db() as db:
            stmt = select(OrderRecord)
            stmt = (
                stmt.where(OrderRecord.unique_order_id == uid)
                if uid
                else stmt.where(OrderRecord.broker_order_id == oid)
            )
            rows = (await db.execute(stmt)).scalars().all()
            for rec in rows:
                rec.broker_status = str(o.get("orderstatus") or o.get("status") or "") or rec.broker_status
                rec.broker_status_text = o.get("text") or rec.broker_status_text
                filled = o.get("filledshares")
                if filled not in (None, ""):
                    try:
                        rec.filled_qty = int(Decimal(str(filled)))
                    except InvalidOperation:
                        pass
                avg = o.get("averageprice")
                if avg not in (None, ""):
                    try:
                        rec.average_price = Decimal(str(avg))
                    except InvalidOperation:
                        pass
                rec.last_synced_at = datetime.now(tz=IST)
            await db.commit()

    async def on_order_ws(self, msg: dict[str, Any]) -> None:
        data = msg.get("orderData")
        if isinstance(data, dict) and (data.get("orderid") or data.get("uniqueorderid")):
            await self.apply_broker_order(data)

    # ------------------------------------------------------------------ persistence helpers
    async def list_local(self, limit: int = 100) -> list[dict[str, Any]]:
        async with self._db() as db:
            rows = (await db.execute(select(OrderRecord).order_by(OrderRecord.id.desc()).limit(limit))).scalars().all()
        return [self._to_dict(r) for r in rows]

    async def _find(self, key: str) -> OrderRecord | None:
        async with self._db() as db:
            return (
                await db.execute(select(OrderRecord).where(OrderRecord.idempotency_key == key))
            ).scalar_one_or_none()

    async def _record(
        self, key: str, client: str, action: str, payload: dict[str, Any], *, local_state: str, error: str | None = None
    ) -> OrderRecord:
        async with self._db() as db:
            rec = OrderRecord(
                idempotency_key=key,
                client_code=client,
                action=action,
                request=payload,
                local_state=local_state,
                error=error,
            )
            db.add(rec)
            try:
                await db.commit()
            except IntegrityError as exc:  # concurrent duplicate key
                await db.rollback()
                raise InputError("duplicate Idempotency-Key") from exc
            return rec

    async def _update(self, rid: int, **values: Any) -> None:
        async with self._db() as db:
            rec = await db.get(OrderRecord, rid)
            if rec is None:
                return
            for k, v in values.items():
                setattr(rec, k, v)
            await db.commit()

    async def _audit(self, actor: str, action: str, outcome: str, details: dict[str, Any] | None) -> None:
        async with self._db() as db:
            db.add(AuditLog(actor=actor, action=action, outcome=outcome, details=details))
            await db.commit()

    @staticmethod
    def _to_dict(r: OrderRecord) -> dict[str, Any]:
        return {
            "id": r.id,
            "idempotency_key": r.idempotency_key,
            "action": r.action,
            "request": r.request,
            "local_state": r.local_state,
            "broker_order_id": r.broker_order_id,
            "unique_order_id": r.unique_order_id,
            "broker_status": r.broker_status,
            "broker_status_text": r.broker_status_text,
            "filled_qty": r.filled_qty,
            "average_price": float(r.average_price) if r.average_price is not None else None,
            "last_synced_at": r.last_synced_at.isoformat() if r.last_synced_at else None,
            "error": r.error,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "status_is_final": (r.broker_status or "").lower() in TERMINAL_STATUSES,
        }
