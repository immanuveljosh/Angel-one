"use client";

import { useState } from "react";

import { cn } from "@/lib/utils";
import { fmtAge, fmtPrice } from "@/lib/format";
import { freshnessOf, useMarket, useNow, type StampedSnapshot } from "@/lib/feed";
import type { Snapshot } from "@/lib/types";

const TONE = {
  ok: "border-up/40 bg-up/10 text-up",
  warn: "border-warn/40 bg-warn/10 text-warn",
  bad: "border-down/40 bg-down/10 text-down",
  info: "border-primary/40 bg-primary/10 text-primary",
  muted: "border-border bg-muted/40 text-muted-foreground",
} as const;
export type Tone = keyof typeof TONE;

export function Pill({ tone, children, title }: { tone: Tone; children: React.ReactNode; title?: string }) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex h-5 items-center gap-1 rounded border px-1.5 text-[10px] font-semibold tracking-wide uppercase whitespace-nowrap",
        TONE[tone],
      )}
    >
      {children}
    </span>
  );
}

export const BROKER_STATE_LABEL: Record<string, { label: string; tone: Tone }> = {
  DISCONNECTED: { label: "Disconnected", tone: "muted" },
  CONNECTING: { label: "Connecting", tone: "info" },
  AUTHENTICATED: { label: "Authenticated", tone: "ok" },
  TOKEN_EXPIRED: { label: "Token expired", tone: "warn" },
  REAUTH_REQUIRED: { label: "Reauthentication required", tone: "bad" },
  API_UNAVAILABLE: { label: "API unavailable", tone: "bad" },
};

export function BrokerStateBadge({ state }: { state: string | undefined }) {
  const s = (state && BROKER_STATE_LABEL[state]) || { label: state ?? "Unknown", tone: "muted" as Tone };
  return <Pill tone={s.tone}>{s.label}</Pill>;
}

export function FeedStateBadge({ state }: { state: string | undefined }) {
  const tone: Tone =
    state === "CONNECTED" ? "ok" : state === "CONNECTING" || state === "RECONNECTING" ? "warn" : state ? "bad" : "muted";
  return <Pill tone={tone}>Feed {state ?? "unknown"}</Pill>;
}

/** LIVE only when a WebSocket tick arrived within the stale threshold over an open socket. */
export function FreshnessBadge({ snap, compact }: { snap: StampedSnapshot | Snapshot | null | undefined; compact?: boolean }) {
  const now = useNow();
  const socketOpen = useMarket((s) => s.socket === "open");
  const staleSeconds = useMarket((s) => s.server?.stale_seconds ?? 15);
  const { status, ageMs } = freshnessOf(snap, now, staleSeconds, socketOpen);
  const map: Record<string, { tone: Tone; label: string; title: string }> = {
    LIVE: { tone: "ok", label: "Live", title: "WebSocket tick received within the staleness threshold" },
    STALE: {
      tone: "warn",
      label: "Stale",
      title: `No WebSocket tick within ${staleSeconds}s (or feed disconnected). Last value shown is NOT live.`,
    },
    SNAPSHOT: { tone: "info", label: "Snapshot", title: "REST Market Quote snapshot, not a live tick" },
    NO_DATA: { tone: "muted", label: "No data", title: "No broker data received" },
  };
  const m = map[status];
  return (
    <Pill tone={m.tone} title={m.title}>
      {m.label}
      {!compact && ageMs !== null && status !== "NO_DATA" ? <span className="font-normal normal-case">{fmtAge(ageMs)}</span> : null}
    </Pill>
  );
}

/** Price that briefly flashes green/red when it changes. */
export function FlashPrice({ value, digits = 2, className }: { value: number | null | undefined; digits?: number; className?: string }) {
  const [prev, setPrev] = useState(value);
  const [dir, setDir] = useState<"up" | "down" | null>(null);
  if (value !== prev) {
    if (typeof value === "number" && typeof prev === "number") setDir(value > prev ? "up" : value < prev ? "down" : null);
    setPrev(value);
  }
  return (
    <span key={String(value)} className={cn("num rounded-sm px-0.5", dir && `flash-${dir}`, className)}>
      {fmtPrice(value, digits)}
    </span>
  );
}

export function DataUnavailable({ label = "DATA UNAVAILABLE", reason }: { label?: string; reason?: string }) {
  return (
    <div className="flex flex-col items-start gap-0.5">
      <span className="text-xs font-semibold tracking-widest text-muted-foreground">{label}</span>
      {reason ? <span className="text-[11px] text-muted-foreground/80">{reason}</span> : null}
    </div>
  );
}
