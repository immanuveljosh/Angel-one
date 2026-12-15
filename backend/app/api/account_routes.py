"""Funds, portfolio, books and order management."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, Path
from sqlalchemy import select

from app.api.deps import get_container
from app.container import Container
from app.db.models import AuditLog
from app.security.auth import current_user
from app.services.orders import CancelOrderRequest, ModifyOrderRequest, PlaceOrderRequest
from app.smartapi.errors import InputError

router = APIRouter(prefix="/api", tags=["account"])

_RESOURCE = r"^(funds|holdings|all_holdings|positions|orders|trades)$"


@router.get("/account/{resource}")
async def account(
    resource: str = Path(pattern=_RESOURCE),
    force: bool = False,
    c: Container = Depends(get_container),
    _u: str = Depends(current_user),
) -> dict[str, Any]:
    return await c.portfolio.get(resource, force=force)


# ------------------------------------------------------------------ orders
def _key(idempotency_key: str | None) -> str:
    if not idempotency_key or not (8 <= len(idempotency_key) <= 64):
        raise InputError("Idempotency-Key header (8-64 chars) is required for order requests")
    return idempotency_key


@router.get("/orders/trading-status")
async def trading_status(c: Container = Depends(get_container), _u: str = Depends(current_user)) -> dict[str, Any]:
    return c.orders.trading_status()


@router.post("/orders/validate")
async def validate(
    body: PlaceOrderRequest, c: Container = Depends(get_container), _u: str = Depends(current_user)
) -> dict[str, Any]:
    """Local validation only (lot size, tick size, required fields). Never contacts the broker."""
    return {"valid": True, "instrument": await c.orders.validate_place(body)}


@router.post("/orders/place")
async def place(
    body: PlaceOrderRequest,
    idempotency_key: str | None = Header(None),
    c: Container = Depends(get_container),
    user: str = Depends(current_user),
) -> dict[str, Any]:
    result = await c.orders.place(body, idempotency_key=_key(idempotency_key), actor=user)
    c.portfolio.invalidate("orders", "positions", "trades", "funds")
    return result


@router.post("/orders/modify")
async def modify(
    body: ModifyOrderRequest,
    idempotency_key: str | None = Header(None),
    c: Container = Depends(get_container),
    user: str = Depends(current_user),
) -> dict[str, Any]:
    result = await c.orders.modify(body, idempotency_key=_key(idempotency_key), actor=user)
    c.portfolio.invalidate("orders")
    return result


@router.post("/orders/cancel")
async def cancel(
    body: CancelOrderRequest,
    idempotency_key: str | None = Header(None),
    c: Container = Depends(get_container),
    user: str = Depends(current_user),
) -> dict[str, Any]:
    result = await c.orders.cancel(body, idempotency_key=_key(idempotency_key), actor=user)
    c.portfolio.invalidate("orders")
    return result


@router.get("/orders/local")
async def local_orders(c: Container = Depends(get_container), _u: str = Depends(current_user)) -> list[dict[str, Any]]:
    return await c.orders.list_local()


@router.post("/orders/local/{record_id}/sync")
async def sync_order(
    record_id: int, c: Container = Depends(get_container), _u: str = Depends(current_user)
) -> dict[str, Any]:
    return await c.orders.sync(record_id)


@router.get("/audit")
async def audit(
    limit: int = 100, c: Container = Depends(get_container), _u: str = Depends(current_user)
) -> list[dict[str, Any]]:
    async with c.db() as db:
        rows = (await db.execute(select(AuditLog).order_by(AuditLog.id.desc()).limit(min(limit, 500)))).scalars().all()
    return [
        {
            "id": r.id,
            "ts": r.ts.isoformat() if r.ts else None,
            "actor": r.actor,
            "action": r.action,
            "outcome": r.outcome,
            "details": r.details,
        }
        for r in rows
    ]
