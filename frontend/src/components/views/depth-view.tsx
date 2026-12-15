"use client";

import { useMemo, useState } from "react";
import { useSearchParams } from "next/navigation";
import { useMutation, useQuery } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { InstrumentSearch } from "@/components/terminal/instrument-search";
import { BrokerNotice, ErrorPanel, Kv, Loading, PageHeader, Panel } from "@/components/terminal/panels";
import { DataUnavailable, FlashPrice, FreshnessBadge } from "@/components/terminal/status";
import { get, post, qs } from "@/lib/api";
import { useFeed, useMarket, useTick, type FeedItem } from "@/lib/feed";
import { DASH, fmtDateIST, fmtInt, fmtPrice, fmtTimeIST } from "@/lib/format";
import type { DepthLevel, Instrument, Snapshot } from "@/lib/types";

/** Nearest NIFTY index future, located in the instrument master (never hardcoded). */
function useNearestNiftyFuture(enabled: boolean) {
  return useQuery({
    queryKey: ["instruments", "nearest-future", "NIFTY"],
    queryFn: async () => {
      const list = await get<Instrument[]>(
        `/api/instruments/search${qs({ q: "NIFTY", exch_seg: "NFO", instrument_type: "FUTIDX", limit: 50 })}`,
      );
      const today = new Date().toISOString().slice(0, 10);
      return (
        list
          .filter((i) => i.name === "NIFTY" && i.expiry && i.expiry >= today)
          .sort((a, b) => (a.expiry! < b.expiry! ? -1 : 1))[0] ?? null
      );
    },
    enabled,
    staleTime: 10 * 60_000,
  });
}

export function DepthView() {
  const params = useSearchParams();
  const pe = params.get("exch");
  const pt = params.get("token");
  const [picked, setPicked] = useState<Instrument | null>(null);
  const fromParam = useQuery({
    queryKey: ["instrument", pe, pt],
    queryFn: () => get<Instrument>(`/api/instruments/${encodeURIComponent(pe!)}/${encodeURIComponent(pt!)}`),
    enabled: !!pe && !!pt,
  });
  const fut = useNearestNiftyFuture(!pe && !picked);
  const inst = picked ?? fromParam.data ?? (pe ? null : fut.data) ?? null;

  const items = useMemo<FeedItem[]>(() => (inst ? [{ exch_seg: inst.exch_seg, token: inst.token, mode: "SNAP_QUOTE" }] : []), [inst]);
  useFeed("depth", items);
  const tick = useTick(inst?.exch_seg, inst?.token);
  const ingest = useMarket((s) => s.ingest);

  const rest = useMutation({
    mutationFn: () => post<{ fetched: Snapshot[]; unfetched: unknown[] }>("/api/market/quote", { mode: "FULL", items: [[inst!.exch_seg, inst!.token]] }),
    onSuccess: (d) => ingest(d.fetched),
  });

  const bids = tick?.bids ?? [];
  const asks = tick?.asks ?? [];
  const maxQty = Math.max(1, ...bids.map((b) => b.quantity ?? 0), ...asks.map((a) => a.quantity ?? 0));

  return (
    <>
      <PageHeader
        title="Market Depth"
        subtitle="Best five bid/ask levels as provided by SmartAPI (SnapQuote WebSocket mode or Quote API FULL). No deeper levels are shown or inferred."
        actions={
          <Button size="sm" variant="outline" disabled={!inst || rest.isPending} onClick={() => rest.mutate()}>
            {rest.isPending ? "Fetching…" : "Fetch REST snapshot"}
          </Button>
        }
      />
      <BrokerNotice />
      <Panel bodyClassName="flex flex-wrap items-center gap-3">
        <InstrumentSearch onSelect={setPicked} defaultExchange="NFO" placeholder="Choose a contract…" />
        {inst ? (
          <div className="text-xs">
            <span className="font-semibold">{inst.symbol}</span>{" "}
            <span className="text-muted-foreground">
              {inst.exch_seg}:{inst.token} · lot {inst.lot_size} · tick {inst.tick_size ?? DASH}
              {inst.expiry ? ` · exp ${fmtDateIST(inst.expiry)}` : ""}
            </span>
          </div>
        ) : null}
      </Panel>
      {rest.error ? <ErrorPanel error={rest.error} /> : null}
      {fromParam.error ? <ErrorPanel error={fromParam.error} /> : null}
      {!inst ? (
        fut.isPending || fromParam.isPending ? <Loading /> : <DataUnavailable reason="Select an instrument to view its depth." />
      ) : (
        <div className="grid gap-3 lg:grid-cols-[1fr_320px]">
          <Panel title="Best 5 levels" right={<FreshnessBadge snap={tick} />} bodyClassName="p-0">
            {!tick ? (
              <div className="p-3">
                <DataUnavailable reason="No SnapQuote tick yet. Depth appears once the broker streams it (or use Fetch REST snapshot)." />
              </div>
            ) : (
              <div className="grid grid-cols-2">
                <DepthSide title="Bids (buy)" levels={bids} maxQty={maxQty} side="bid" />
                <DepthSide title="Asks (sell)" levels={asks} maxQty={maxQty} side="ask" />
              </div>
            )}
          </Panel>
          <Panel title="Quote">
            {tick ? (
              <>
                <div className="pb-2">
                  <FlashPrice value={tick.ltp} className="text-2xl font-semibold" />
                </div>
                <Kv k="Open" v={fmtPrice(tick.open)} />
                <Kv k="High" v={fmtPrice(tick.high)} />
                <Kv k="Low" v={fmtPrice(tick.low)} />
                <Kv k="Close" v={fmtPrice(tick.close)} />
                <Kv k="Avg traded price" v={fmtPrice(tick.avg_price)} />
                <Kv k="Volume" v={fmtInt(tick.volume)} />
                <Kv k="Open interest" v={fmtInt(tick.open_interest)} />
                <Kv k="Total buy qty" v={fmtInt(tick.total_buy_qty)} />
                <Kv k="Total sell qty" v={fmtInt(tick.total_sell_qty)} />
                <Kv k="Upper circuit" v={fmtPrice(tick.upper_circuit)} />
                <Kv k="Lower circuit" v={fmtPrice(tick.lower_circuit)} />
                <Kv k="52w high" v={fmtPrice(tick.week52_high)} />
                <Kv k="52w low" v={fmtPrice(tick.week52_low)} />
                <Kv k="Exchange time" v={tick.exchange_ts_ms ? `${fmtTimeIST(tick.exchange_ts_ms)} IST` : (tick.exch_feed_time ?? DASH)} />
                <Kv k="Source" v={`${tick.source}${tick.mode ? ` (${tick.mode})` : tick.quote_mode ? ` (${tick.quote_mode})` : ""}`} />
              </>
            ) : (
              <DataUnavailable />
            )}
          </Panel>
        </div>
      )}
    </>
  );
}

function DepthSide({ title, levels, maxQty, side }: { title: string; levels: DepthLevel[]; maxQty: number; side: "bid" | "ask" }) {
  const rows = levels.slice(0, 5);
  return (
    <div className={side === "bid" ? "border-r border-border" : ""}>
      <div className={`px-3 py-1 text-[11px] font-semibold ${side === "bid" ? "text-up" : "text-down"}`}>{title}</div>
      <table className="w-full text-xs">
        <thead className="text-[11px] text-muted-foreground">
          <tr>
            <th className="px-3 py-1 text-right font-medium">Orders</th>
            <th className="px-3 py-1 text-right font-medium">Qty</th>
            <th className="px-3 py-1 text-right font-medium">Price</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr>
              <td colSpan={3} className="px-3 py-4 text-center text-muted-foreground">
                No levels provided
              </td>
            </tr>
          ) : (
            rows.map((l, i) => (
              <tr
                key={i}
                className="border-t border-border"
                style={{
                  background: `linear-gradient(to ${side === "bid" ? "left" : "right"}, color-mix(in oklch, var(--${side === "bid" ? "up" : "down"}) 16%, transparent) ${((l.quantity ?? 0) / maxQty) * 100}%, transparent 0)`,
                }}
              >
                <td className="num px-3 py-1 text-right">{fmtInt(l.orders)}</td>
                <td className="num px-3 py-1 text-right">{fmtInt(l.quantity)}</td>
                <td className={`num px-3 py-1 text-right font-medium ${side === "bid" ? "text-up" : "text-down"}`}>{fmtPrice(l.price)}</td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
