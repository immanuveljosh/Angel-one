"use client";

/**
 * Single browser WebSocket to the backend market gateway (/ws/market).
 *
 * - Exactly one connection per tab; the backend in turn keeps exactly one SmartAPI WebSocket.
 * - Components register the instruments they need per *group*; the union per group is sent to
 *   the backend, which reference-counts subscriptions centrally (no duplicate broker subscriptions).
 * - Unmounting a component (or hiding a route) removes its registration, so hidden pages stop
 *   consuming subscriptions.
 * - Ticks are normalised JSON produced by the backend; raw broker packets never reach the browser.
 * - Every snapshot is stamped with its local receipt time so staleness is judged on this clock.
 */

import { useEffect, useMemo, useSyncExternalStore } from "react";
import { create } from "zustand";

import { post } from "@/lib/api";
import type { Snapshot } from "@/lib/types";

export type FeedGroup = "dashboard" | "chain" | "watchlist" | "depth" | "chart" | "positions";
export type FeedMode = "LTP" | "QUOTE" | "SNAP_QUOTE";

export interface FeedItem {
  exch_seg: string;
  token: string;
  mode: FeedMode;
}

export interface StampedSnapshot extends Snapshot {
  /** Local time (ms) at which the broker data was received by the backend, on this clock. */
  client_at: number;
}

export interface ServerStatus {
  broker_state: string;
  feed_state: string;
  feed_last_message_age_s: number | null;
  subscriptions: number;
  stale_seconds: number;
}

export type SocketState = "idle" | "connecting" | "open" | "reconnecting" | "closed";

interface MarketStore {
  ticks: Record<string, StampedSnapshot>;
  socket: SocketState;
  socketError: string | null;
  server: ServerStatus | null;
  lastMessageAt: number | null;
  errors: { at: number; message: string }[];
  ingest: (snaps: Snapshot[]) => void;
  clear: () => void;
}

export const keyOf = (exch: string, token: string) => `${exch.toUpperCase()}:${token}`;

export const useMarket = create<MarketStore>()((set) => ({
  ticks: {},
  socket: "idle",
  socketError: null,
  server: null,
  lastMessageAt: null,
  errors: [],
  ingest: (snaps) =>
    set((s) => {
      if (!snaps.length) return s;
      const now = Date.now();
      const next = { ...s.ticks };
      for (const snap of snaps) {
        if (!snap?.exch_seg || !snap.token) continue;
        const k = keyOf(snap.exch_seg, snap.token);
        const stamped: StampedSnapshot = { ...snap, client_at: now - (snap.age_ms ?? 0) };
        const prev = next[k];
        // A REST snapshot never overwrites a newer WebSocket tick.
        if (prev && snap.source !== "smartapi_ws" && prev.client_at >= stamped.client_at) continue;
        next[k] = stamped;
      }
      return { ticks: next };
    }),
  clear: () => set({ ticks: {} }),
}));

// ------------------------------------------------------------------------------------------------
// Connection manager (module singleton)
// ------------------------------------------------------------------------------------------------
const registrations = new Map<FeedGroup, Map<number, FeedItem[]>>();
const lastSent = new Map<FeedGroup, string>();
const pendingGroups = new Set<FeedGroup>();
let regSeq = 0;
let ws: WebSocket | null = null;
let running = false;
let attempt = 0;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
let pingTimer: ReturnType<typeof setInterval> | null = null;
let flushTimer: ReturnType<typeof setTimeout> | null = null;

const MODE_RANK: Record<FeedMode, number> = { LTP: 1, QUOTE: 2, SNAP_QUOTE: 3 };

function wsUrl(): string {
  const fromEnv = process.env.NEXT_PUBLIC_WS_URL;
  if (fromEnv) return fromEnv;
  const proto = window.location.protocol === "https:" ? "wss" : "ws";
  return `${proto}://${window.location.host}/ws/market`;
}

function groupItems(group: FeedGroup): FeedItem[] {
  const merged = new Map<string, FeedItem>();
  for (const items of registrations.get(group)?.values() ?? []) {
    for (const it of items) {
      const k = keyOf(it.exch_seg, it.token);
      const prev = merged.get(k);
      if (!prev || MODE_RANK[it.mode] > MODE_RANK[prev.mode]) merged.set(k, { ...it, exch_seg: it.exch_seg.toUpperCase() });
    }
  }
  return [...merged.values()].sort((a, b) => keyOf(a.exch_seg, a.token).localeCompare(keyOf(b.exch_seg, b.token)));
}

function sendGroup(group: FeedGroup, force = false) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  const items = groupItems(group);
  const payload = JSON.stringify({ type: "subscribe", group, items });
  if (!force && lastSent.get(group) === payload) return;
  ws.send(payload);
  lastSent.set(group, payload);
}

function scheduleFlush(group: FeedGroup) {
  pendingGroups.add(group);
  if (flushTimer) return;
  flushTimer = setTimeout(() => {
    flushTimer = null;
    for (const g of pendingGroups) sendGroup(g);
    pendingGroups.clear();
  }, 120);
}

function pushError(message: string) {
  useMarket.setState((s) => ({ errors: [{ at: Date.now(), message }, ...s.errors].slice(0, 20) }));
}

function onMessage(ev: MessageEvent) {
  let msg: { type?: string; data?: Snapshot[]; message?: string; items?: string[] } & Partial<ServerStatus>;
  try {
    msg = JSON.parse(String(ev.data));
  } catch {
    return;
  }
  useMarket.setState({ lastMessageAt: Date.now() });
  switch (msg.type) {
    case "ticks":
      useMarket.getState().ingest(msg.data ?? []);
      break;
    case "status": {
      const server: ServerStatus = {
        broker_state: msg.broker_state ?? "UNKNOWN",
        feed_state: msg.feed_state ?? "UNKNOWN",
        feed_last_message_age_s: msg.feed_last_message_age_s ?? null,
        subscriptions: msg.subscriptions ?? 0,
        stale_seconds: msg.stale_seconds ?? 15,
      };
      useMarket.setState({ server });
      if (server.broker_state !== "AUTHENTICATED") useMarket.getState().clear();
      break;
    }
    case "error":
      pushError(msg.items?.length ? `${msg.message}: ${msg.items.join(", ")}` : (msg.message ?? "error"));
      break;
    default:
      break;
  }
}

async function connect() {
  if (!running) return;
  useMarket.setState({ socket: attempt === 0 ? "connecting" : "reconnecting" });
  let ticket: string;
  try {
    ticket = (await post<{ ticket: string }>("/api/auth/ws-ticket")).ticket;
  } catch (err) {
    const status = (err as { status?: number }).status;
    useMarket.setState({ socketError: `ticket request failed: ${(err as Error).message}` });
    if (status === 401) {
      stopFeed();
      return;
    }
    scheduleReconnect();
    return;
  }
  if (!running) return;
  const sock = new WebSocket(`${wsUrl()}?ticket=${encodeURIComponent(ticket)}`);
  ws = sock;
  sock.onopen = () => {
    attempt = 0;
    useMarket.setState({ socket: "open", socketError: null });
    lastSent.clear();
    for (const g of registrations.keys()) sendGroup(g, true);
    if (pingTimer) clearInterval(pingTimer);
    pingTimer = setInterval(() => {
      if (sock.readyState === WebSocket.OPEN) sock.send(JSON.stringify({ type: "ping" }));
    }, 20_000);
  };
  sock.onmessage = onMessage;
  sock.onclose = (ev) => {
    if (ws === sock) ws = null;
    if (pingTimer) clearInterval(pingTimer);
    pingTimer = null;
    lastSent.clear();
    useMarket.setState({
      socket: running ? "reconnecting" : "closed",
      socketError: ev.code === 1000 ? null : `socket closed (${ev.code}${ev.reason ? `: ${ev.reason}` : ""})`,
    });
    scheduleReconnect();
  };
  sock.onerror = () => {
    useMarket.setState({ socketError: "socket error" });
  };
}

function scheduleReconnect() {
  if (!running || reconnectTimer) return;
  const delay = Math.min(30_000, 1000 * 2 ** Math.min(attempt, 5)) + Math.random() * 500;
  attempt += 1;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    void connect();
  }, delay);
}

export function startFeed() {
  if (running) return;
  running = true;
  attempt = 0;
  void connect();
}

export function stopFeed() {
  running = false;
  if (reconnectTimer) clearTimeout(reconnectTimer);
  reconnectTimer = null;
  if (pingTimer) clearInterval(pingTimer);
  pingTimer = null;
  const sock = ws;
  ws = null;
  sock?.close(1000, "client stop");
  useMarket.setState({ socket: "closed", ticks: {}, server: null });
}

/** Subscribe the calling component to live updates for `items` under `group`. */
export function useFeed(group: FeedGroup, items: FeedItem[]) {
  const signature = useMemo(
    () => items.map((i) => `${i.exch_seg.toUpperCase()}:${i.token}:${i.mode}`).sort().join("|"),
    [items],
  );
  useEffect(() => {
    const parsed: FeedItem[] = signature
      ? signature.split("|").map((s) => {
          const [exch_seg, token, mode] = s.split(":");
          return { exch_seg, token, mode: mode as FeedMode };
        })
      : [];
    const id = ++regSeq;
    let map = registrations.get(group);
    if (!map) {
      map = new Map();
      registrations.set(group, map);
    }
    map.set(id, parsed);
    scheduleFlush(group);
    return () => {
      registrations.get(group)?.delete(id);
      scheduleFlush(group);
    };
  }, [group, signature]);
}

export function useTick(exch: string | null | undefined, token: string | null | undefined): StampedSnapshot | undefined {
  return useMarket((s) => (exch && token ? s.ticks[keyOf(exch, token)] : undefined));
}

// ------------------------------------------------------------------------------------------------
// A shared 1-second clock for freshness indicators (no per-component timers).
// ------------------------------------------------------------------------------------------------
let clockNow = 0;
const clockListeners = new Set<() => void>();
let clockTimer: ReturnType<typeof setInterval> | null = null;

function subscribeClock(cb: () => void) {
  clockListeners.add(cb);
  if (!clockTimer) {
    clockNow = Date.now();
    clockTimer = setInterval(() => {
      clockNow = Date.now();
      clockListeners.forEach((l) => l());
    }, 1000);
  }
  return () => {
    clockListeners.delete(cb);
    if (!clockListeners.size && clockTimer) {
      clearInterval(clockTimer);
      clockTimer = null;
    }
  };
}

/** Current time in ms, updated every second on the client; 0 during server rendering. */
export function useNow(): number {
  return useSyncExternalStore(
    subscribeClock,
    () => clockNow,
    () => 0,
  );
}

export type Freshness = "LIVE" | "STALE" | "SNAPSHOT" | "NO_DATA";

export function freshnessOf(
  snap: StampedSnapshot | Snapshot | null | undefined,
  now: number,
  staleSeconds: number,
  socketOpen: boolean,
): { status: Freshness; ageMs: number | null } {
  if (!snap || snap.ltp === null || snap.ltp === undefined) return { status: "NO_DATA", ageMs: null };
  const at = "client_at" in snap ? snap.client_at : now - (snap.age_ms ?? 0);
  const ageMs = now ? Math.max(0, now - at) : null;
  if (snap.source !== "smartapi_ws") return { status: "SNAPSHOT", ageMs };
  if (!socketOpen || ageMs === null || ageMs > staleSeconds * 1000) return { status: "STALE", ageMs };
  return { status: "LIVE", ageMs };
}
