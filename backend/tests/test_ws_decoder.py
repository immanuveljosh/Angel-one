"""WebSocket 2.0 decoder tests, cross-checked against the OFFICIAL SDK decoder.

The SDK module is loaded directly from its file (importing the ``SmartApi`` package would trigger an
outbound request to api.ipify.org at import time), and only its pure parsing method is used.
"""

from __future__ import annotations

import importlib.util
import struct
from pathlib import Path

import pytest

from app.smartapi.ws_decoder import PacketError, decode_packet


def _load_sdk_class():
    spec = importlib.util.find_spec("SmartApi")
    assert spec and spec.submodule_search_locations
    path = Path(next(iter(spec.submodule_search_locations))) / "smartWebSocketV2.py"
    mod_spec = importlib.util.spec_from_file_location("_sdk_ws_v2", path)
    mod = importlib.util.module_from_spec(mod_spec)
    mod_spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod.SmartWebSocketV2


SDK = _load_sdk_class()


def sdk_parse(packet: bytes) -> dict:
    inst = object.__new__(SDK)
    return inst._parse_binary_data(packet)


def build_packet(
    mode: int,
    exch: int,
    token: str,
    *,
    ltp: int,
    seq: int = 7,
    ts: int = 1734235200123,
    quote: tuple | None = None,
    snap: dict | None = None,
) -> bytes:
    b = struct.pack("<BB25sqqq", mode, exch, token.encode().ljust(25, b"\x00"), seq, ts, ltp)
    if mode >= 2:
        q = quote or (75, 2401050, 123456, 1500.0, 2500.0, 2400000, 2410000, 2390000, 2395000)
        b += struct.pack("<qqqddqqqq", *q)
    if mode == 3:
        s = snap or {}
        b += struct.pack("<qqd", s.get("ltt", 1734235199), s.get("oi", 987654), 12345.678)
        levels = s.get("levels") or (
            [(1, 100 * (i + 1), 2400000 - i * 5, i + 1) for i in range(5)]
            + [(0, 200 * (i + 1), 2400500 + i * 5, i + 2) for i in range(5)]
        )
        for flag, qty, price, orders in levels:
            b += struct.pack("<hqqh", flag, qty, price, orders)
        b += struct.pack("<qqqq", 2640000, 2160000, 2700000, 2000000)
    return b


def test_packet_sizes_match_documentation():
    assert len(build_packet(1, 1, "99926000", ltp=2412345)) == 51
    assert len(build_packet(2, 1, "99926000", ltp=2412345)) == 123
    assert len(build_packet(3, 2, "35235", ltp=12345)) == 379


@pytest.mark.parametrize("mode", [1, 2, 3])
def test_decoder_matches_official_sdk(mode):
    pkt = build_packet(mode, 2, "35235", ltp=1234567)
    mine = decode_packet(pkt)
    sdk = sdk_parse(pkt)
    assert mine.token == sdk["token"] == "35235"
    assert mine.exchange_type == sdk["exchange_type"] == 2
    assert mine.exchange_ts_ms == sdk["exchange_timestamp"]
    # SDK returns raw paise; ours is divided by 100 per docs.
    assert mine.ltp == sdk["last_traded_price"] / 100
    if mode >= 2:
        assert mine.volume == sdk["volume_trade_for_the_day"]
        assert mine.last_traded_qty == sdk["last_traded_quantity"]
        assert mine.avg_price == sdk["average_traded_price"] / 100
        assert mine.total_buy_qty == sdk["total_buy_quantity"]
        assert mine.total_sell_qty == sdk["total_sell_quantity"]
        assert mine.open == sdk["open_price_of_the_day"] / 100
        assert mine.high == sdk["high_price_of_the_day"] / 100
        assert mine.low == sdk["low_price_of_the_day"] / 100
        assert mine.close == sdk["closed_price"] / 100
    if mode == 3:
        assert mine.open_interest == sdk["open_interest"]
        assert mine.last_traded_ts_raw == sdk["last_traded_timestamp"]
        assert mine.upper_circuit == sdk["upper_circuit_limit"] / 100
        assert mine.lower_circuit == sdk["lower_circuit_limit"] / 100
        assert mine.week52_high == sdk["52_week_high_price"] / 100
        assert mine.week52_low == sdk["52_week_low_price"] / 100
        # SDK: flag==0 rows end up under 'best_5_sell_data' (docs: 1 = buy, 0 = sell)
        assert [(x.quantity, x.price * 100, x.orders) for x in mine.bids] == [
            (d["quantity"], d["price"], d["no of orders"]) for d in sdk["best_5_buy_data"]
        ]
        assert [(x.quantity, x.price * 100, x.orders) for x in mine.asks] == [
            (d["quantity"], d["price"], d["no of orders"]) for d in sdk["best_5_sell_data"]
        ]


def test_best_five_flags_follow_docs():
    t = decode_packet(build_packet(3, 2, "35235", ltp=1))
    assert len(t.bids) == 5 and len(t.asks) == 5
    assert t.bids[0].price == 24000.0 and t.bids[0].quantity == 100
    assert t.asks[0].price == 24005.0 and t.asks[0].quantity == 200


def test_currency_price_divisor():
    t = decode_packet(build_packet(1, 13, "1234", ltp=835_250_000))
    assert t.exch_seg == "CDS"
    assert t.ltp == pytest.approx(83.525)


def test_oi_change_garbage_not_exposed():
    d = decode_packet(build_packet(3, 2, "35235", ltp=1)).to_dict()
    assert not any("oi_change" in k or "interest_change" in k for k in d)
    assert d["open_interest"] == 987654


def test_index_ltp_scaling():
    t = decode_packet(build_packet(2, 1, "99926000", ltp=2_412_345))
    assert t.exch_seg == "NSE" and t.token == "99926000"
    assert t.ltp == 24123.45


@pytest.mark.parametrize(
    "pkt",
    [
        b"\x01" * 10,
        build_packet(2, 1, "1", ltp=1)[:100],
        build_packet(3, 1, "1", ltp=1)[:300],
        bytes([9]) + build_packet(1, 1, "1", ltp=1)[1:],
    ],
)
def test_malformed_packets_rejected(pkt):
    with pytest.raises(PacketError):
        decode_packet(pkt)
