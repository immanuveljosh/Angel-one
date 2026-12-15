/** Response shapes of this application's backend (see backend/app/api/*). */
import type { ConnectionState } from "@/lib/broker";

export type { ConnectionState };

export type BrokerState =
  | "DISCONNECTED"
  | "CONNECTING"
  | "AUTHENTICATED"
  | "TOKEN_EXPIRED"
  | "REAUTH_REQUIRED"
  | "API_UNAVAILABLE"
  | "AUTH_FAILED";

export type FeedState = string; // DISCONNECTED | CONNECTING | CONNECTED | RECONNECTING | AUTH_FAILED | STOPPED

export interface DepthLevel {
  price: number | null;
  quantity: number | null;
  orders: number | null;
}

/**
 * A market snapshot. `source` tells where it came from:
 * - smartapi_ws: WebSocket V2 tick (LTP / QUOTE / SNAP_QUOTE mode)
 * - smartapi_quote: REST Market Quote API snapshot
 * Fields the broker did not send are absent or null, never filled in.
 */
export interface Snapshot {
  exch_seg: string;
  token: string;
  source: "smartapi_ws" | "smartapi_quote" | string;
  mode?: string;
  quote_mode?: string;
  trading_symbol?: string | null;
  ltp: number | null;
  open?: number | null;
  high?: number | null;
  low?: number | null;
  close?: number | null;
  volume?: number | null;
  avg_price?: number | null;
  last_traded_qty?: number | null;
  total_buy_qty?: number | null;
  total_sell_qty?: number | null;
  open_interest?: number | null;
  net_change?: number | null;
  percent_change?: number | null;
  upper_circuit?: number | null;
  lower_circuit?: number | null;
  week52_high?: number | null;
  week52_low?: number | null;
  bids?: DepthLevel[];
  asks?: DepthLevel[];
  exchange_ts_ms?: number | null;
  exch_feed_time?: string | null;
  received_at_ms?: number;
  age_ms?: number;
  stale?: boolean;
}

export interface Instrument {
  exch_seg: string;
  token: string;
  symbol: string;
  name: string;
  expiry: string | null;
  strike: number | null;
  tick_size: number | null;
  lot_size: number;
  instrument_type: string;
  option_type: string | null;
  freeze_qty: number | null;
  active: boolean;
}

export interface BrokerStatus {
  /** overall: authentication + REST + WebSockets (see lib/broker.ts) */
  connection_state: ConnectionState;
  degraded_reasons: string[];
  /** authentication only */
  state: BrokerState;
  broker: string;
  /** masked, e.g. "A1****67" */
  client_code: string | null;
  authenticated_at: string | null;
  api_key_source: string | null;
  profile: Record<string, unknown> | null;
  jwt_expires_at: string | null;
  session_expires_at: string | null;
  seconds_to_session_expiry: number | null;
  last_validated_at: string | null;
  state_changed_at: string;
  api_reachable: boolean | null;
  last_error: Record<string, unknown> | null;
  api_key_configured: boolean;
  header_warnings: string[];
  feed: FeedState;
  order_feed: string;
}

export interface MarketPhase {
  phase: string;
  basis: string;
  note: string;
  now_ist: string;
}

export interface DashboardResponse {
  indices: { key: string; instrument: Instrument | null; quote: Snapshot | null }[];
  market: MarketPhase;
  feed: { state: FeedState; last_message_age_s: number | null };
}

export interface Greeks {
  delta: number | null;
  gamma: number | null;
  theta: number | null;
  vega: number | null;
  iv: number | null;
  trade_volume: number | null;
}

export interface ChainLeg {
  token: string;
  symbol: string;
  exch_seg: string;
  lot_size: number;
  tick_size: number | null;
  moneyness: "ITM" | "OTM" | "ATM" | null;
  quote: Snapshot | null;
  greeks: Greeks | null;
  oi_change: null;
}

export interface ChainRow {
  strike: number;
  is_atm: boolean;
  ce: ChainLeg | null;
  pe: ChainLeg | null;
}

export interface ChainResponse {
  underlying: string;
  expiry: string;
  expiry_code: string;
  expiries: string[];
  spot: { instrument: { exch_seg: string; token: string; symbol: string } | null; quote: Snapshot | null; ltp_live: number | null };
  atm_strike: number | null;
  strike_count_total: number;
  strikes_each_side: number;
  lot_size: number | null;
  rows: ChainRow[];
  greeks_meta: { fetched_at_ms?: number; source?: string; count?: number; error?: Record<string, unknown> | null } | null;
  unavailable_fields: Record<string, string>;
  generated_at: string;
  seeded_from_quote_api?: number;
  seed_error?: string;
}

export interface Candle {
  time: number;
  ts_ist: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface CandlesResponse {
  exchange: string;
  token: string;
  interval: string;
  from: string;
  to: string;
  source: string;
  served_from_cache: boolean;
  broker_requests: number;
  rejected_records: number;
  candles: Candle[];
}

export interface IntervalInfo {
  value: string;
  seconds: number;
  max_days_per_request: number;
}

export interface AccountResponse<T = unknown> {
  resource: string;
  data: T;
  fetched_at_ms: number;
  cached: boolean;
  source: string;
}

export interface TradingStatus {
  live_trading_enabled: boolean;
  trading_mode: string;
  order_routing_allowed: boolean;
  note: string;
}

export interface LocalOrder {
  id: number;
  idempotency_key: string;
  action: string;
  request: Record<string, unknown>;
  local_state: string;
  broker_order_id: string | null;
  unique_order_id: string | null;
  broker_status: string | null;
  broker_status_text: string | null;
  filled_qty: number | null;
  average_price: number | null;
  last_synced_at: string | null;
  error: string | null;
  created_at: string | null;
  status_is_final: boolean;
}

export interface WatchlistEntry {
  id: number;
  exch_seg: string;
  token: string;
  symbol: string;
  instrument: Instrument | null;
  quote: Snapshot | null;
}

export type BrokerRow = Record<string, unknown>;

// ---------------------------------------------------------------- Angel One connection API
export interface CredentialField {
  configured: boolean;
  masked: string | null;
  source: string | null;
}

export interface AngelCredentials {
  api_key: CredentialField;
  client_code: CredentialField;
  pin: CredentialField;
  totp_secret: CredentialField;
  complete: boolean;
  updated_at: string | null;
}

export interface FeedStatus {
  state: string;
  connected_for_s: number | null;
  last_message_age_s: number | null;
  last_pong_age_s: number | null;
  stale: boolean;
  reconnects: number;
  last_error: string | null;
}

export interface AngelStatus {
  broker: string;
  /** overall verdict: authentication + REST API + both WebSockets */
  connection_state: ConnectionState;
  connection_label: string;
  degraded_reasons: string[];
  /** connection_state === "CONNECTED" */
  connected: boolean;
  /** authentication only (independent of network health) */
  state: BrokerState;
  state_label: string;
  authenticated: boolean;
  client_code: string | null;
  user_name: string | null;
  authenticated_at: string | null;
  session_expires_at: string | null;
  seconds_to_session_expiry: number | null;
  jwt_expires_at: string | null;
  last_validated_at: string | null;
  state_changed_at: string;
  last_error: Record<string, unknown> | null;
  api_key_configured: boolean;
  api_key_source: string | null;
  /** set when getRMS accepted the API key (login/getProfile do not check it) */
  api_key_verified_at: string | null;
  credentials_complete: boolean;
  header_warnings: string[];
  login_guard: {
    consecutive_failures: number;
    max_consecutive_failures: number;
    blocked_until: string | null;
    next_attempt_at: string | null;
    in_progress: boolean;
  };
  api_reachable: boolean | null;
  rest: { reachable: boolean | null; last_ok_at: string | null; last_failure_at: string | null };
  websocket: {
    market_feed: FeedStatus;
    order_feed: FeedStatus;
    auto_index_subscriptions: boolean;
    subscriptions: number;
    duplicate_requests_skipped: number;
  };
}

export interface AngelProfile {
  client_code: string | null;
  name: string | null;
  broker_id: string | null;
  exchanges: string[];
  products: string[];
  last_login_time: string | null;
  fetched_at: string;
}

export interface TestStep {
  name: string;
  status: "passed" | "failed" | "skipped";
  detail: string;
  duration_ms: number | null;
  data: Record<string, unknown> | null;
}

export interface TestConnectionResult {
  ok: boolean;
  rest: "passed" | "failed" | "skipped";
  websocket: "passed" | "failed" | "skipped";
  steps: TestStep[];
  status: AngelStatus;
}
