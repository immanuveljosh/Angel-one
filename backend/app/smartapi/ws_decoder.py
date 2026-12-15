"""SmartAPI WebSocket 2.0 binary packet decoder.

Layout source: docs "WebSocket Streaming 2.0" > Response Contract (little-endian), cross-checked
against the official SDK ``SmartWebSocketV2._parse_binary_data`` (see tests/test_ws_decoder.py,
which decodes identical packets with both implementations).

Offset  Size  Type     Field
0       1     int8     subscription mode (1 LTP, 2 Quote, 3 SnapQuote)
1       1     int8     exchange type
2       25    bytes    token (NUL-terminated ASCII)
27      8     int64    sequence number (not available for index feeds - ignored)
35      8     int64    exchange feed timestamp (epoch ms)
43      8     int64    LTP (paise)                                   <- LTP packet ends (51 bytes)
51      8     int64    last traded qty
59      8     int64    average traded price
67      8     int64    volume traded today
75      8     double   total buy qty
83      8     double   total sell qty
91      8     int64    open
99      8     int64    high
107     8     int64    low
115     8     int64    close                                         <- Quote packet ends (123 bytes)
123     8     int64    last traded timestamp (unit undocumented - exposed raw only)
131     8     int64    open interest
139     8     double   OI change %  (docs: "dummy field, contains garbage value" - NOT exposed)
147     200   10 x 20  best five: int16 flag (1 buy, 0 sell), int64 qty, int64 price, int16 orders
347     8     int64    upper circuit
355     8     int64    lower circuit
363     8     int64    52 week high
371     8     int64    52 week low                                   <- SnapQuote ends (379 bytes)
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any

from app.smartapi.constants import WS_DEFAULT_PRICE_DIVISOR, WS_PRICE_DIVISOR, WS_TO_EXCH_SEG, WsMode

LTP_PACKET_SIZE = 51
QUOTE_PACKET_SIZE = 123
SNAP_QUOTE_PACKET_SIZE = 379
_MIN_SIZE = {WsMode.LTP: LTP_PACKET_SIZE, WsMode.QUOTE: QUOTE_PACKET_SIZE, WsMode.SNAP_QUOTE: SNAP_QUOTE_PACKET_SIZE}

_HEADER = struct.Struct("<BB25sqqq")  # mode, exch, token, seq, exch_ts, ltp  -> 51 bytes
_QUOTE = struct.Struct("<qqqddqqqq")  # from offset 51 -> 72 bytes
_SNAP_A = struct.Struct("<qqd")  # from offset 123 -> ltt, oi, oi_change(garbage)
_DEPTH = struct.Struct("<hqqh")  # 20 bytes
_SNAP_B = struct.Struct("<qqqq")  # from offset 347

assert _HEADER.size == LTP_PACKET_SIZE
assert LTP_PACKET_SIZE + _QUOTE.size == QUOTE_PACKET_SIZE
assert _DEPTH.size == 20


class PacketError(ValueError):
    pass


@dataclass(slots=True)
class DepthLevel:
    price: float
    quantity: int
    orders: int


@dataclass(slots=True)
class Tick:
    mode: int
    exchange_type: int
    exch_seg: str | None
    token: str
    exchange_ts_ms: int
    ltp: float
    # Quote+
    last_traded_qty: int | None = None
    avg_price: float | None = None
    volume: int | None = None
    total_buy_qty: float | None = None
    total_sell_qty: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None  # previous close
    # Snap quote
    last_traded_ts_raw: int | None = None
    open_interest: int | None = None
    bids: list[DepthLevel] = field(default_factory=list)
    asks: list[DepthLevel] = field(default_factory=list)
    upper_circuit: float | None = None
    lower_circuit: float | None = None
    week52_high: float | None = None
    week52_low: float | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "mode": WsMode(self.mode).name if self.mode in (1, 2, 3) else self.mode,
            "exch_seg": self.exch_seg,
            "token": self.token,
            "exchange_ts_ms": self.exchange_ts_ms,
            "ltp": self.ltp,
        }
        if self.mode >= WsMode.QUOTE:
            d.update(
                last_traded_qty=self.last_traded_qty,
                avg_price=self.avg_price,
                volume=self.volume,
                total_buy_qty=self.total_buy_qty,
                total_sell_qty=self.total_sell_qty,
                open=self.open,
                high=self.high,
                low=self.low,
                close=self.close,
            )
        if self.mode == WsMode.SNAP_QUOTE:
            d.update(
                last_traded_ts_raw=self.last_traded_ts_raw,
                open_interest=self.open_interest,
                bids=[{"price": x.price, "quantity": x.quantity, "orders": x.orders} for x in self.bids],
                asks=[{"price": x.price, "quantity": x.quantity, "orders": x.orders} for x in self.asks],
                upper_circuit=self.upper_circuit,
                lower_circuit=self.lower_circuit,
                week52_high=self.week52_high,
                week52_low=self.week52_low,
            )
        return d


def _token(raw: bytes) -> str:
    end = raw.find(b"\x00")
    return (raw if end < 0 else raw[:end]).decode("ascii", errors="strict")


def decode_packet(data: bytes) -> Tick:
    if len(data) < LTP_PACKET_SIZE:
        raise PacketError(f"packet too short: {len(data)} bytes")
    mode = data[0]
    if mode not in _MIN_SIZE:
        raise PacketError(f"unknown subscription mode {mode}")
    need = _MIN_SIZE[WsMode(mode)]
    if len(data) < need:
        raise PacketError(f"mode {mode} packet needs {need} bytes, got {len(data)}")

    mode_b, exch, token_raw, _seq, exch_ts, ltp_raw = _HEADER.unpack_from(data, 0)
    try:
        token = _token(token_raw)
    except UnicodeDecodeError as exc:
        raise PacketError("token bytes are not ASCII") from exc
    if not token:
        raise PacketError("empty token")
    div = WS_PRICE_DIVISOR.get(exch, WS_DEFAULT_PRICE_DIVISOR)
    tick = Tick(
        mode=mode_b,
        exchange_type=exch,
        exch_seg=WS_TO_EXCH_SEG.get(exch),
        token=token,
        exchange_ts_ms=exch_ts,
        ltp=ltp_raw / div,
    )

    if mode >= WsMode.QUOTE:
        ltq, atp, vol, tbq, tsq, o, h, lo, c = _QUOTE.unpack_from(data, LTP_PACKET_SIZE)
        tick.last_traded_qty = ltq
        tick.avg_price = atp / div
        tick.volume = vol
        tick.total_buy_qty = tbq
        tick.total_sell_qty = tsq
        tick.open, tick.high, tick.low, tick.close = o / div, h / div, lo / div, c / div

    if mode == WsMode.SNAP_QUOTE:
        ltt, oi, _oi_change_garbage = _SNAP_A.unpack_from(data, QUOTE_PACKET_SIZE)
        tick.last_traded_ts_raw = ltt
        tick.open_interest = oi
        for i in range(10):
            flag, qty, price, orders = _DEPTH.unpack_from(data, 147 + i * 20)
            level = DepthLevel(price=price / div, quantity=qty, orders=orders)
            if flag == 1:
                tick.bids.append(level)
            elif flag == 0:
                tick.asks.append(level)
            else:
                raise PacketError(f"unexpected best-five buy/sell flag {flag}")
        uc, lc, yh, yl = _SNAP_B.unpack_from(data, 347)
        tick.upper_circuit, tick.lower_circuit = uc / div, lc / div
        tick.week52_high, tick.week52_low = yh / div, yl / div
    return tick
