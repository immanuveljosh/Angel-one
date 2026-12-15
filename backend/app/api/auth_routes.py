"""Website owner sign-in (not broker login)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.security.auth import (
    clear_session,
    current_user,
    issue_session,
    throttle,
    verify_password,
    ws_tickets,
)

router = APIRouter(prefix="/api/auth", tags=["website-auth"])


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


@router.post("/login")
async def login(
    body: LoginBody, request: Request, response: Response, settings: Settings = Depends(get_settings)
) -> dict[str, str]:
    ip = request.client.host if request.client else "unknown"
    throttle.check(ip)
    stored = settings.app_admin_password_hash.get_secret_value() if settings.app_admin_password_hash else None
    if not stored:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "APP_ADMIN_PASSWORD_HASH is not configured on the server"
        )
    if body.username != settings.app_admin_username or not verify_password(stored, body.password):
        throttle.fail(ip)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid username or password")
    throttle.success(ip)
    issue_session(response, body.username, settings)
    return {"user": body.username}


@router.post("/logout")
async def logout(response: Response, _user: str = Depends(current_user)) -> dict[str, bool]:
    clear_session(response)
    return {"ok": True}


@router.get("/me")
async def me(user: str = Depends(current_user)) -> dict[str, str]:
    return {"user": user}


@router.post("/ws-ticket")
async def ws_ticket(user: str = Depends(current_user)) -> dict[str, str]:
    return {"ticket": ws_tickets.issue(user)}
