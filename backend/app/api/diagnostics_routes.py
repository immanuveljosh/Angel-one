"""Health checks and API diagnostics (no secrets are ever returned)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.deps import get_container
from app.container import Container
from app.security.auth import current_user

router = APIRouter(tags=["diagnostics"])
IST = ZoneInfo("Asia/Kolkata")


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness: the process is up."""
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(c: Container = Depends(get_container)) -> JSONResponse:
    """Readiness: database reachable and instrument master loaded. Broker connectivity is reported, not required."""
    checks: dict[str, Any] = {}
    try:
        async with c.db() as db:
            await db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = f"error: {type(exc).__name__}"
    info = await c.instruments.version_info()
    checks["instruments"] = "ok" if info.get("active_instruments") else "not_loaded"
    checks["broker_state"] = c.session.state.value
    checks["market_feed"] = c.feed.state.value
    ready = checks["database"] == "ok" and checks["instruments"] == "ok"
    return JSONResponse({"ready": ready, "checks": checks}, status_code=200 if ready else 503)


@router.get("/api/diagnostics")
async def diagnostics(c: Container = Depends(get_container), _u: str = Depends(current_user)) -> dict[str, Any]:
    s = c.settings
    return {
        "generated_at": datetime.now(tz=IST).isoformat(),
        "uptime_s": int((datetime.now(tz=IST) - c.started_at).total_seconds()),
        "config": {
            "app_env": s.app_env,
            "smartapi_base_url": s.smartapi_base_url,
            "smartapi_ws_url": s.smartapi_ws_url,
            "smartapi_order_ws_url": s.smartapi_order_ws_url,
            "instrument_master_url": s.smartapi_instrument_master_url,
            "database": s.database_url.split("://", 1)[0],
            "redis_configured": s.redis_url is not None,
            "tick_stale_seconds": s.tick_stale_seconds,
            "option_chain_strikes_each_side": s.option_chain_strikes_each_side,
            "cookie_secure": s.cookie_secure,
        },
        "trading": c.orders.trading_status(),
        "broker_session": c.session.status(),
        "market_feed": c.feed.snapshot(),
        "order_feed": c.order_feed.snapshot(),
        "market_hub": c.hub.snapshot(),
        "rate_limits": c.limiter.snapshot(),
        "recent_api_calls": c.http.journal_snapshot(100),
        "instruments": await c.instruments.version_info(),
        "instrument_sync_error": c.instrument_sync_error,
    }
