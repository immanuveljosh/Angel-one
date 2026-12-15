"use client";

import Link from "next/link";
import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { InstrumentSearch } from "@/components/terminal/instrument-search";
import { BrokerNotice, ErrorPanel, Kv, Loading, PageHeader, Panel } from "@/components/terminal/panels";
import { BrokerStateBadge, DataUnavailable, FeedStateBadge, FlashPrice, FreshnessBadge, Pill } from "@/components/terminal/status";
import { get, post } from "@/lib/api";
import { useMarket, useTick } from "@/lib/feed";
import { fmtDateTimeIST, fmtInt, fmtPct, fmtPrice, fmtSigned, fmtTimeIST, signClass, toNum } from "@/lib/format";
import { qk, useBrokerStatus } from "@/lib/queries";
import type { DashboardResponse, Instrument, Snapshot } from "@/lib/types";
import { cn } from "@/lib/utils";

export function DashboardView() {
  const dash = useQuery({
    queryKey: qk.dashboard,
    queryFn: () => get<DashboardResponse>("/api/market/dashboard"),
    refetchInterval: 30_000,
  });
  const broker = useBrokerStatus();
  const socket = useMarket((s) => s.socket);
  const server = useMarket((s) => s.server);
  const instruments = useQuery({
    queryKey: qk.instruments,
    queryFn: () => get<{ active_instruments: number; version: { finished_at: string | null; status: string } | null }>("/api/instruments/status"),
  });

  return (
    <>
      <PageHeader
        title="Dashboard"
        subtitle={dash.data ? `${dash.data.market.note} Now: ${fmtDateTimeIST(dash.data.market.now_ist)}` : null}
      />
      <BrokerNotice />
      {dash.error ? <ErrorPanel error={dash.error} onRetry={() => dash.refetch()} /> : null}
      {dash.isPending ? <Loading /> : null}
      <div className="grid gap-3 lg:grid-cols-2">
        {(dash.data?.indices ?? []).map((i) => (
          <IndexCard key={i.key} label={i.key} instrument={i.instrument} />
        ))}
      </div>
      <div className="grid gap-3 lg:grid-cols-3">
        <Panel title="Broker session">
          <Kv k="Connection" v={<BrokerStateBadge state={broker.data?.connection_state ?? broker.data?.state} />} />
          <Kv k="Authentication" v={<BrokerStateBadge state={broker.data?.state} />} />
          <Kv k="Client code" v={broker.data?.client_code ?? "—"} />
          <Kv k="Session expires" v={fmtDateTimeIST(broker.data?.session_expires_at)} />
          <Kv k="Last validated" v={fmtDateTimeIST(broker.data?.last_validated_at)} />
          <div className="pt-2">
            <Button size="xs" variant="outline" nativeButton={false} render={<Link href="/broker" />}>
              Manage connection
            </Button>
          </div>
        </Panel>
        <Panel title="Market feed">
          <Kv k="SmartAPI WebSocket" v={<FeedStateBadge state={server?.feed_state ?? dash.data?.feed.state} />} />
          <Kv k="Last broker message" v={server?.feed_last_message_age_s != null ? `${server.feed_last_message_age_s}s ago` : "—"} />
          <Kv k="Managed subscriptions" v={server ? fmtInt(server.subscriptions) : "—"} />
          <Kv k="Browser link" v={socket} />
          <Kv k="Stale after" v={server ? `${server.stale_seconds}s without a tick` : "—"} />
          <Kv k="Market phase" v={dash.data ? <Pill tone={dash.data.market.phase === "OPEN" ? "ok" : "muted"}>{dash.data.market.phase}</Pill> : "—"} />
        </Panel>
        <Panel title="Instrument master">
          {instruments.error ? <ErrorPanel error={instruments.error} /> : null}
          <Kv k="Active instruments" v={fmtInt(instruments.data?.active_instruments)} />
          <Kv k="Last sync status" v={instruments.data?.version?.status ?? "never synced"} />
          <Kv k="Last sync finished" v={fmtDateTimeIST(instruments.data?.version?.finished_at)} />
          <div className="pt-2">
            <Button size="xs" variant="outline" nativeButton={false} render={<Link href="/settings" />}>
              Instrument settings
            </Button>
          </div>
        </Panel>
      </div>
      <QuotePanel />
    </>
  );
}

function IndexCard({ label, instrument }: { label: string; instrument: Instrument | null }) {
  const tick = useTick(instrument?.exch_seg, instrument?.token);
  const ltp = toNum(tick?.ltp);
  const close = toNum(tick?.close);
  const chg = ltp !== null && close ? ltp - close : null;
  const pct = chg !== null && close ? (chg / close) * 100 : null;
  return (
    <Panel
      title={instrument ? `${instrument.name} · ${instrument.exch_seg}:${instrument.token}` : label}
      right={<FreshnessBadge snap={tick} />}
    >
      {!instrument ? (
        <DataUnavailable reason={`${label} not found in the instrument master (sync the master in Settings).`} />
      ) : !tick || ltp === null ? (
        <DataUnavailable reason="No tick received from the SmartAPI feed. Connect the broker session to stream data." />
      ) : (
        <div className="flex flex-col gap-2">
          <div className="flex items-baseline gap-3">
            <FlashPrice value={ltp} className="text-3xl font-semibold" />
            <span className={cn("num text-sm", signClass(chg))} title="Computed in the browser: LTP − close (both broker fields)">
              {fmtSigned(chg)} ({fmtPct(pct)})
            </span>
          </div>
          <div className="grid grid-cols-2 gap-x-6 sm:grid-cols-4">
            <Kv k="Open" v={fmtPrice(tick.open)} />
            <Kv k="High" v={fmtPrice(tick.high)} />
            <Kv k="Low" v={fmtPrice(tick.low)} />
            <Kv k="Close" v={fmtPrice(tick.close)} />
          </div>
          <div className="text-[11px] text-muted-foreground">
            Exchange time {fmtTimeIST(tick.exchange_ts_ms ?? null)} IST · source {tick.source}
            {tick.mode ? ` (${tick.mode})` : ""}
          </div>
        </div>
      )}
    </Panel>
  );
}

const QUOTE_MODES = ["LTP", "OHLC", "FULL"] as const;

/** Market Quote API (REST) in LTP / OHLC / FULL mode for any master instrument. */
function QuotePanel() {
  const [inst, setInst] = useState<Instrument | null>(null);
  const [mode, setMode] = useState<(typeof QUOTE_MODES)[number]>("FULL");
  const quote = useMutation({
    mutationFn: () =>
      post<{ fetched: Snapshot[]; unfetched: unknown[] }>("/api/market/quote", {
        mode,
        items: [[inst!.exch_seg, inst!.token]],
      }),
  });
  const q = quote.data?.fetched[0];
  return (
    <Panel title="Market Quote API (REST snapshot)" right={<span className="text-[11px] text-muted-foreground">rate-limited · not live</span>}>
      <div className="flex flex-wrap items-center gap-2">
        <InstrumentSearch onSelect={(i) => { setInst(i); quote.reset(); }} />
        <select
          aria-label="Quote mode"
          value={mode}
          onChange={(e) => setMode(e.target.value as (typeof QUOTE_MODES)[number])}
          className="h-8 rounded-md border border-input bg-background px-2 text-xs"
        >
          {QUOTE_MODES.map((m) => (
            <option key={m}>{m}</option>
          ))}
        </select>
        <Button size="sm" disabled={!inst || quote.isPending} onClick={() => quote.mutate()}>
          {quote.isPending ? "Fetching…" : "Get quote"}
        </Button>
        {inst ? (
          <span className="text-xs text-muted-foreground">
            {inst.symbol} · {inst.exch_seg}:{inst.token}
          </span>
        ) : null}
      </div>
      {quote.error ? <div className="pt-2"><ErrorPanel error={quote.error} /></div> : null}
      {quote.data && !q ? (
        <div className="pt-2 text-xs">
          <DataUnavailable reason={`Broker returned no quote. Unfetched: ${JSON.stringify(quote.data.unfetched)}`} />
        </div>
      ) : null}
      {q ? (
        <div className="grid gap-x-6 pt-2 sm:grid-cols-3 lg:grid-cols-4">
          {Object.entries(q)
            .filter(([k]) => !["bids", "asks"].includes(k))
            .map(([k, v]) => (
              <Kv key={k} k={k} v={k === "received_at_ms" ? fmtDateTimeIST(v as number) : v === null || v === undefined ? "—" : String(v)} />
            ))}
        </div>
      ) : null}
    </Panel>
  );
}
