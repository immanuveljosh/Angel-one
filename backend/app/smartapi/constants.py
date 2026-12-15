"""SmartAPI constants.

Sources (verified Dec 2026):
* REST routes, headers: https://smartapi.angelone.in/docs (User, Orders, Portfolio, MarketData,
  Historical, OptionGreeks pages) and official SDK smartapi-python 1.5.5 ``smartConnect.py``.
* WebSocket 2.0 contract: docs page "WebSocket Streaming 2.0" and SDK ``smartWebSocketV2.py``.
"""

from __future__ import annotations

from enum import IntEnum, StrEnum


class Route(StrEnum):
    LOGIN = "/rest/auth/angelbroking/user/v1/loginByPassword"
    GENERATE_TOKENS = "/rest/auth/angelbroking/jwt/v1/generateTokens"
    PROFILE = "/rest/secure/angelbroking/user/v1/getProfile"
    LOGOUT = "/rest/secure/angelbroking/user/v1/logout"
    RMS = "/rest/secure/angelbroking/user/v1/getRMS"

    PLACE_ORDER = "/rest/secure/angelbroking/order/v1/placeOrder"
    MODIFY_ORDER = "/rest/secure/angelbroking/order/v1/modifyOrder"
    CANCEL_ORDER = "/rest/secure/angelbroking/order/v1/cancelOrder"
    ORDER_BOOK = "/rest/secure/angelbroking/order/v1/getOrderBook"
    TRADE_BOOK = "/rest/secure/angelbroking/order/v1/getTradeBook"
    ORDER_DETAILS = "/rest/secure/angelbroking/order/v1/details/{unique_order_id}"
    LTP = "/rest/secure/angelbroking/order/v1/getLtpData"
    POSITION = "/rest/secure/angelbroking/order/v1/getPosition"
    SEARCH_SCRIP = "/rest/secure/angelbroking/order/v1/searchScrip"

    HOLDING = "/rest/secure/angelbroking/portfolio/v1/getHolding"
    ALL_HOLDING = "/rest/secure/angelbroking/portfolio/v1/getAllHolding"

    QUOTE = "/rest/secure/angelbroking/market/v1/quote/"
    CANDLES = "/rest/secure/angelbroking/historical/v1/getCandleData"
    OI_DATA = "/rest/secure/angelbroking/historical/v1/getOIData"
    OPTION_GREEK = "/rest/secure/angelbroking/marketData/v1/optionGreek"


class RateCategory(StrEnum):
    """Rate-limit buckets. Place/modify/cancel share one bucket per the docs."""

    LOGIN = "login"
    GENERATE_TOKENS = "generate_tokens"
    PROFILE = "profile"
    LOGOUT = "logout"
    RMS = "rms"
    ORDERS = "orders"
    ORDER_BOOK = "order_book"
    TRADE_BOOK = "trade_book"
    LTP = "ltp"
    POSITION = "position"
    SEARCH_SCRIP = "search_scrip"
    ORDER_DETAILS = "order_details"
    HOLDING = "holding"
    ALL_HOLDING = "all_holding"
    QUOTE = "quote"
    HISTORICAL = "historical"
    OI_DATA = "oi_data"
    OPTION_GREEK = "option_greek"


ROUTE_CATEGORY: dict[Route, RateCategory] = {
    Route.LOGIN: RateCategory.LOGIN,
    Route.GENERATE_TOKENS: RateCategory.GENERATE_TOKENS,
    Route.PROFILE: RateCategory.PROFILE,
    Route.LOGOUT: RateCategory.LOGOUT,
    Route.RMS: RateCategory.RMS,
    Route.PLACE_ORDER: RateCategory.ORDERS,
    Route.MODIFY_ORDER: RateCategory.ORDERS,
    Route.CANCEL_ORDER: RateCategory.ORDERS,
    Route.ORDER_BOOK: RateCategory.ORDER_BOOK,
    Route.TRADE_BOOK: RateCategory.TRADE_BOOK,
    Route.ORDER_DETAILS: RateCategory.ORDER_DETAILS,
    Route.LTP: RateCategory.LTP,
    Route.POSITION: RateCategory.POSITION,
    Route.SEARCH_SCRIP: RateCategory.SEARCH_SCRIP,
    Route.HOLDING: RateCategory.HOLDING,
    Route.ALL_HOLDING: RateCategory.ALL_HOLDING,
    Route.QUOTE: RateCategory.QUOTE,
    Route.CANDLES: RateCategory.HISTORICAL,
    Route.OI_DATA: RateCategory.OI_DATA,
    Route.OPTION_GREEK: RateCategory.OPTION_GREEK,
}

# Routes that must never be retried automatically (non-idempotent or credential-bearing).
NO_RETRY_ROUTES = {Route.LOGIN, Route.PLACE_ORDER, Route.MODIFY_ORDER, Route.CANCEL_ORDER, Route.LOGOUT}


# ---------------------------------------------------------------------------------------------
# Exchanges
# ---------------------------------------------------------------------------------------------
# Instrument-master ``exch_seg`` values -> REST ``exchange`` values used by quote/historical/order APIs.
SUPPORTED_EXCHANGES = ("NSE", "NFO", "BSE", "BFO", "MCX", "CDS", "NCDEX", "NCO")


class WsExchangeType(IntEnum):
    """WebSocket 2.0 ``exchangeType`` (docs table + SDK constants)."""

    NSE_CM = 1
    NSE_FO = 2
    BSE_CM = 3
    BSE_FO = 4
    MCX_FO = 5
    NCX_FO = 7
    CDE_FO = 13


EXCH_SEG_TO_WS: dict[str, WsExchangeType] = {
    "NSE": WsExchangeType.NSE_CM,
    "NFO": WsExchangeType.NSE_FO,
    "BSE": WsExchangeType.BSE_CM,
    "BFO": WsExchangeType.BSE_FO,
    "MCX": WsExchangeType.MCX_FO,
    "NCDEX": WsExchangeType.NCX_FO,
    "CDS": WsExchangeType.CDE_FO,
}
WS_TO_EXCH_SEG: dict[int, str] = {int(v): k for k, v in EXCH_SEG_TO_WS.items()}


class WsMode(IntEnum):
    """WebSocket 2.0 subscription modes. (Mode 4 'depth 20' exists in the SDK but is not
    part of the documented WebSocket 2.0 contract, so it is not used.)"""

    LTP = 1
    QUOTE = 2
    SNAP_QUOTE = 3


class WsAction(IntEnum):
    UNSUBSCRIBE = 0
    SUBSCRIBE = 1


# Docs: "All prices are in paise. For currencies, the int32 price values should be divided by
# 10000000.0 to obtain four decimal places. For everything else ... divided by 100."
WS_PRICE_DIVISOR: dict[int, float] = {int(WsExchangeType.CDE_FO): 10_000_000.0}
WS_DEFAULT_PRICE_DIVISOR = 100.0

# Instrument master stores strike & tick_size scaled the same way (verified against the live file:
# NIFTY strike "3000000.000000" == 30000; CDS strike "542500000.000000" == 54.25).
MASTER_PRICE_DIVISOR: dict[str, int] = {"CDS": 10_000_000}
MASTER_DEFAULT_PRICE_DIVISOR = 100


# ---------------------------------------------------------------------------------------------
# Historical intervals and maximum days per request (docs, Historical API page)
# ---------------------------------------------------------------------------------------------
class CandleInterval(StrEnum):
    ONE_MINUTE = "ONE_MINUTE"
    THREE_MINUTE = "THREE_MINUTE"
    FIVE_MINUTE = "FIVE_MINUTE"
    TEN_MINUTE = "TEN_MINUTE"
    FIFTEEN_MINUTE = "FIFTEEN_MINUTE"
    THIRTY_MINUTE = "THIRTY_MINUTE"
    ONE_HOUR = "ONE_HOUR"
    ONE_DAY = "ONE_DAY"


INTERVAL_MAX_DAYS: dict[CandleInterval, int] = {
    CandleInterval.ONE_MINUTE: 30,
    CandleInterval.THREE_MINUTE: 60,
    CandleInterval.FIVE_MINUTE: 100,
    CandleInterval.TEN_MINUTE: 100,
    CandleInterval.FIFTEEN_MINUTE: 200,
    CandleInterval.THIRTY_MINUTE: 200,
    CandleInterval.ONE_HOUR: 400,
    CandleInterval.ONE_DAY: 2000,
}

INTERVAL_SECONDS: dict[CandleInterval, int] = {
    CandleInterval.ONE_MINUTE: 60,
    CandleInterval.THREE_MINUTE: 180,
    CandleInterval.FIVE_MINUTE: 300,
    CandleInterval.TEN_MINUTE: 600,
    CandleInterval.FIFTEEN_MINUTE: 900,
    CandleInterval.THIRTY_MINUTE: 1800,
    CandleInterval.ONE_HOUR: 3600,
    CandleInterval.ONE_DAY: 86400,
}

HISTORICAL_EXCHANGES = ("NSE", "NFO", "BSE", "BFO", "MCX", "CDS")


# ---------------------------------------------------------------------------------------------
# Quote API
# ---------------------------------------------------------------------------------------------
class QuoteMode(StrEnum):
    LTP = "LTP"
    OHLC = "OHLC"
    FULL = "FULL"


QUOTE_MAX_TOKENS_PER_REQUEST = 50  # docs: "fetch data for 50 symbols in just one request"


# ---------------------------------------------------------------------------------------------
# Order constants (docs, Orders page)
# ---------------------------------------------------------------------------------------------
ORDER_VARIETIES = ("NORMAL", "STOPLOSS", "ROBO")
TRANSACTION_TYPES = ("BUY", "SELL")
ORDER_TYPES = ("MARKET", "LIMIT", "STOPLOSS_LIMIT", "STOPLOSS_MARKET")
PRODUCT_TYPES = ("DELIVERY", "CARRYFORWARD", "MARGIN", "INTRADAY", "BO")
DURATIONS = ("DAY", "IOC")
ORDER_EXCHANGES = ("BSE", "NSE", "NFO", "MCX", "BFO", "CDS")
ORDER_TAG_MAX_LEN = 19  # docs: "length of the tag should be less than 20 characters"

# Order-status websocket status codes (docs, WebSocket Order Status page)
ORDER_WS_STATUS = {
    "AB00": "after-successful connection",
    "AB01": "open",
    "AB02": "cancelled",
    "AB03": "rejected",
    "AB04": "modified",
    "AB05": "complete",
    "AB06": "after market order req received",
    "AB07": "cancelled after market order",
    "AB08": "modify after market order req received",
    "AB09": "open pending",
    "AB10": "trigger pending",
    "AB11": "modify pending",
}
