"""Funds, holdings, positions, order book and trade book.

Broker responses are passed through as returned (only fields SmartAPI actually sent); numeric
strings are left to the UI to format. Nothing is computed or invented. Each endpoint is served
from a short cache (``portfolio_min_refresh_seconds``) so UI polling can never exceed the
documented 1 request/second limits; the rate limiter remains the final guard.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from app.config import Settings
from app.smartapi.constants import Route
from app.smartapi.session import BrokerSessionManager

_RESOURCES: dict[str, Route] = {
    "funds": Route.RMS,
    "holdings": Route.HOLDING,
    "all_holdings": Route.ALL_HOLDING,
    "positions": Route.POSITION,
    "orders": Route.ORDER_BOOK,
    "trades": Route.TRADE_BOOK,
}


class PortfolioService:
    def __init__(self, settings: Settings, session: BrokerSessionManager) -> None:
        self._s = settings
        self._session = session
        self._cache: dict[str, tuple[float, Any]] = {}
        self._locks = {k: asyncio.Lock() for k in _RESOURCES}

    async def get(self, resource: str, *, force: bool = False) -> dict[str, Any]:
        route = _RESOURCES[resource]
        async with self._locks[resource]:
            hit = self._cache.get(resource)
            min_age = self._s.portfolio_min_refresh_seconds
            if hit and (time.time() - hit[0] < (1.0 if force else min_age)):
                data, fetched = hit[1], hit[0]
                cached = True
            else:
                data = await self._session.call("GET", route)
                fetched = time.time()
                self._cache[resource] = (fetched, data)
                cached = False
        return {
            "resource": resource,
            "data": data,
            "fetched_at_ms": int(fetched * 1000),
            "cached": cached,
            "source": "smartapi",
        }

    def invalidate(self, *resources: str) -> None:
        for r in resources or tuple(self._cache):
            self._cache.pop(r, None)

    def clear(self) -> None:
        self._cache.clear()
