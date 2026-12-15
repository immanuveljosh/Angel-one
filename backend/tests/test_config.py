"""Environment parsing for safety flags and rate limits."""

import pytest
from pydantic import ValidationError

from app.config import Settings, TradingMode


def _settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> Settings:
    for k in ("LIVE_TRADING_ENABLED", "TRADING_MODE", "RL_QUOTE"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Settings(_env_file=None)  # type: ignore[call-arg]


@pytest.mark.parametrize("value", ["1,500,5000", "[1,500,5000]", " 1, 500 ,5000 "])
def test_rate_limit_triplet_formats(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    assert _settings(monkeypatch, RL_QUOTE=value).rl_quote == (1, 500, 5000)


@pytest.mark.parametrize("value", ["1,2", "[1,2,3,4]", "-1,0,0", "a,b,c"])
def test_rate_limit_triplet_rejects_bad_values(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    with pytest.raises(ValidationError):
        _settings(monkeypatch, RL_QUOTE=value)


def test_documented_rate_limit_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    s = _settings(monkeypatch)
    assert s.rl_historical == (2, 40, 2000)
    assert s.rl_orders == (9, 500, 1000)
    assert s.rl_option_greek == (1, 0, 0)


def test_trading_requires_both_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _settings(monkeypatch).trading_allowed is False
    assert _settings(monkeypatch, LIVE_TRADING_ENABLED="true").trading_allowed is False
    assert _settings(monkeypatch, TRADING_MODE="LIVE").trading_allowed is False
    s = _settings(monkeypatch, LIVE_TRADING_ENABLED="true", TRADING_MODE="LIVE")
    assert s.trading_allowed is True and s.trading_mode == TradingMode.LIVE
