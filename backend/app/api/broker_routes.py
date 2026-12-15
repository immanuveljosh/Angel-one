"""Broker (Angel One) connection management."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.deps import get_container
from app.container import Container
from app.security.auth import current_user

router = APIRouter(prefix="/api/broker", tags=["broker"])


class BrokerLogin(BaseModel):
    client_code: str = Field(min_length=3, max_length=32)
    pin: str = Field(min_length=4, max_length=12)
    totp: str = Field(min_length=6, max_length=6)
    remember_for_auto_relogin: bool = False
    totp_secret: str | None = Field(default=None, max_length=128)


@router.get("/status")
async def status(c: Container = Depends(get_container), _u: str = Depends(current_user)) -> dict[str, Any]:
    return (
        c.session.status()
        | c.connection_status()
        | {"feed": c.feed.snapshot()["state"], "order_feed": c.order_feed.state}
    )


@router.post("/login")
async def login(
    body: BrokerLogin, c: Container = Depends(get_container), user: str = Depends(current_user)
) -> dict[str, Any]:
    return await c.session.login(
        client_code=body.client_code,
        pin=body.pin,
        totp=body.totp,
        remember_pin=body.remember_for_auto_relogin,
        totp_secret=body.totp_secret if body.remember_for_auto_relogin else None,
        actor=user,
    )


@router.post("/relogin-stored")
async def relogin_stored(c: Container = Depends(get_container), user: str = Depends(current_user)) -> dict[str, Any]:
    return await c.session.login_with_stored_credentials(actor=user)


@router.post("/revalidate")
async def revalidate(c: Container = Depends(get_container), _u: str = Depends(current_user)) -> dict[str, Any]:
    return await c.session.revalidate()


@router.post("/logout")
async def logout(c: Container = Depends(get_container), user: str = Depends(current_user)) -> dict[str, Any]:
    return await c.session.logout(actor=user)


@router.get("/profile")
async def profile(c: Container = Depends(get_container), _u: str = Depends(current_user)) -> dict[str, Any]:
    from app.smartapi.constants import Route

    data = await c.session.call("GET", Route.PROFILE)
    keep = ("clientcode", "name", "exchanges", "products", "lastlogintime", "brokerid")
    return {k: data.get(k) for k in keep if isinstance(data, dict) and k in data}
