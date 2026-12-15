from __future__ import annotations

import pytest

from app.smartapi.constants import RateCategory
from app.smartapi.errors import RateLimitedError
from app.smartapi.rate_limiter import RateLimiter, limits_from_settings


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


async def test_per_second_limit_waits():
    clk = FakeClock()
    rl = RateLimiter({RateCategory.HISTORICAL: (2, 40, 2000)}, clock=clk, sleep=clk.sleep)
    for _ in range(2):
        assert await rl.acquire("A1", RateCategory.HISTORICAL) == 0
    waited = await rl.acquire("A1", RateCategory.HISTORICAL)
    assert waited == pytest.approx(1.0, abs=0.01)


async def test_per_minute_limit_enforced():
    clk = FakeClock()
    rl = RateLimiter({RateCategory.HISTORICAL: (2, 40, 2000)}, clock=clk, sleep=clk.sleep, max_wait=120)
    for _ in range(40):
        await rl.acquire("A1", RateCategory.HISTORICAL)
    start = clk.t
    await rl.acquire("A1", RateCategory.HISTORICAL)
    assert clk.t - start >= 40  # had to wait for the first event to leave the minute window


async def test_max_wait_fails_fast_without_queueing_forever():
    clk = FakeClock()
    rl = RateLimiter({RateCategory.OPTION_GREEK: (1, 0, 0)}, clock=clk, sleep=clk.sleep, max_wait=0.5)
    await rl.acquire("A1", RateCategory.OPTION_GREEK)
    with pytest.raises(RateLimitedError):
        await rl.acquire("A1", RateCategory.OPTION_GREEK)


async def test_order_endpoints_share_one_bucket():
    from app.smartapi.constants import ROUTE_CATEGORY, Route

    assert (
        ROUTE_CATEGORY[Route.PLACE_ORDER]
        == ROUTE_CATEGORY[Route.MODIFY_ORDER]
        == ROUTE_CATEGORY[Route.CANCEL_ORDER]
        == RateCategory.ORDERS
    )


async def test_buckets_are_per_client_code():
    clk = FakeClock()
    rl = RateLimiter({RateCategory.RMS: (1, 0, 0)}, clock=clk, sleep=clk.sleep)
    await rl.acquire("A1", RateCategory.RMS)
    assert await rl.acquire("B2", RateCategory.RMS) == 0


async def test_penalize_freezes_bucket():
    clk = FakeClock()
    rl = RateLimiter({RateCategory.QUOTE: (10, 0, 0)}, clock=clk, sleep=clk.sleep)
    rl.penalize("A1", RateCategory.QUOTE, 2.0)
    assert await rl.acquire("A1", RateCategory.QUOTE) == pytest.approx(2.0)


def test_documented_defaults(settings):
    limits = limits_from_settings(settings)
    assert limits[RateCategory.HISTORICAL] == (2, 40, 2000)
    assert limits[RateCategory.ORDERS] == (9, 500, 1000)
    assert limits[RateCategory.OPTION_GREEK][0] == 1
    assert limits[RateCategory.LOGIN][0] == 1
    assert set(limits) == set(RateCategory)
