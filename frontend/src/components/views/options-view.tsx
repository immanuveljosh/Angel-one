"use client";

import Link from "next/link";
import { memo, useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDownUpIcon, CandlestickChartIcon, LayersIcon, RefreshCwIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { BrokerNotice, ErrorPanel, Loading, PageHeader, Panel } from "@/components/terminal/panels";
import { DataUnavailable, FlashPrice, FreshnessBadge, Pill } from "@/components/terminal/status";
import { get, qs } from "@/lib/api";
import { useFeed, useMarket, useTick, type FeedItem } from "@/lib/feed";
import { DASH, fmtDateIST, fmtDateTimeIST, fmtInt, fmtNum, fmtPrice } from "@/lib/format";
import { useBrokerStatus } from "@/lib/queries";
import type { ChainLeg, ChainResponse, ChainRow, Snapshot } from "@/lib/types";
import { cn } from "@/lib/utils";

const UNDERLYINGS = ["NIFTY", "BANKNIFTY"] as const;
const STRIKE_WINDOWS = [5, 10, 15, 20, 30, 40];

export function OptionsView() {
  const qc = useQueryClient();
  const broker = useBrokerStatus();
  const authed = broker.data?.state === "AUTHENTICATED";
  const [underlying, setUnderlying] = useState<(typeof UNDERLYINGS)[number]>("NIFTY");
  const [expiry, setExpiry] = useState<string | null>(null);
  const [strikes, setStrikes] = useState(20);
  const [allGreeks, setAllGreeks] = useState(false);
  const [desc, setDesc] = useState(false);
  const [strikeFilter, setStrikeFilter] = useState("");

  const expiries = useQuery({
    queryKey: ["options", "expiries", underlying],
    queryFn: () => get<{ expiries: string[] }>(`/api/options/expiries${qs({ underlying })}`),
    staleTime: 5 * 60_000,
  });
  const activeExpiry = expiry && expiries.data?.expiries.includes(expiry) ? expiry : (expiries.data?.expiries[0] ?? null);

  const chain = useQuery({
    queryKey: ["options", "chain", underlying, activeExpiry, strikes, authed],
    queryFn: () => get<ChainResponse>(`/api/options/chain${qs({ underlying, expiry: activeExpiry, strikes })}`),
    enabled: !!activeExpiry,
    refetchInterval: 60_000, // re-centre on ATM and refresh Greeks (server caches Greeks)
    retry: false,
  });

  // Seed the store with REST/hub snapshots included in the chain response.
  const ingest = useMarket((s) => s.ingest);
  useEffect(() => {
    if (!chain.data) return;
    const snaps: Snapshot[] = [];
    if (chain.data.spot.quote) snaps.push(chain.data.spot.quote);
    for (const r of chain.data.rows) for (const leg of [r.ce, r.pe]) if (leg?.quote) snaps.push(leg.quote);
    ingest(snaps);
  }, [chain.data, ingest]);

  const feedItems = useMemo<FeedItem[]>(() => {
    if (!chain.data) return [];
    const items: FeedItem[] = [];
    const spot = chain.data.spot.instrument;
    if (spot) items.push({ exch_seg: spot.exch_seg, token: spot.token, mode: "QUOTE" });
    for (const r of chain.data.rows)
      for (const leg of [r.ce, r.pe]) if (leg) items.push({ exch_seg: leg.exch_seg, token: leg.token, mode: "SNAP_QUOTE" });
    return items;
  }, [chain.data]);
  useFeed("chain", feedItems);

  const spotTick = useTick(chain.data?.spot.instrument?.exch_seg, chain.data?.spot.instrument?.token);

  const refreshGreeks = useMutation({
    mutationFn: () => get(`/api/options/greeks${qs({ underlying, expiry: activeExpiry, force: true })}`),
    onSettled: () => qc.invalidateQueries({ queryKey: ["options", "chain", underlying] }),
  });

  const rows = useMemo(() => {
    let r = chain.data?.rows ?? [];
    const f = strikeFilter.trim();
    if (f) r = r.filter((x) => String(x.strike).includes(f));
    return desc ? [...r].reverse() : r;
  }, [chain.data, strikeFilter, desc]);

  const greeksError = chain.data?.greeks_meta?.error;

  return (
    <>
      <PageHeader
        title="Options Chain"
        subtitle="Built from the instrument master, live SnapQuote ticks, the Market Quote API (initial snapshot) and the optionGreek API."
        actions={
          <>
            <Button size="sm" variant="outline" onClick={() => chain.refetch()} disabled={chain.isFetching}>
              <RefreshCwIcon /> Refresh chain
            </Button>
            <Button size="sm" variant="outline" onClick={() => refreshGreeks.mutate()} disabled={!authed || !activeExpiry || refreshGreeks.isPending}>
              <RefreshCwIcon /> Refresh Greeks
            </Button>
          </>
        }
      />
      <BrokerNotice />
      <Panel bodyClassName="flex flex-wrap items-end gap-3 text-xs">
        <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
          Underlying
          <select
            value={underlying}
            onChange={(e) => {
              setUnderlying(e.target.value as (typeof UNDERLYINGS)[number]);
              setExpiry(null);
            }}
            className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
          >
            {UNDERLYINGS.map((u) => (
              <option key={u}>{u}</option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
          Expiry (from instrument master)
          <select
            value={activeExpiry ?? ""}
            onChange={(e) => setExpiry(e.target.value)}
            className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
          >
            {(expiries.data?.expiries ?? []).map((e) => (
              <option key={e} value={e}>
                {fmtDateIST(e)}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
          Strikes each side of ATM
          <select
            value={strikes}
            onChange={(e) => setStrikes(Number(e.target.value))}
            className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
          >
            {STRIKE_WINDOWS.map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
          Find strike
          <input
            value={strikeFilter}
            onChange={(e) => setStrikeFilter(e.target.value.replace(/[^\d.]/g, ""))}
            placeholder="e.g. 26000"
            className="h-8 w-28 rounded-md border border-input bg-background px-2 text-xs text-foreground"
          />
        </label>
        <Button size="sm" variant="outline" onClick={() => setDesc((d) => !d)}>
          <ArrowDownUpIcon /> Strikes {desc ? "descending" : "ascending"}
        </Button>
        <label className="flex h-8 items-center gap-1.5 text-muted-foreground">
          <Checkbox checked={allGreeks} onCheckedChange={(v) => setAllGreeks(Boolean(v))} /> Gamma / Theta / Vega
        </label>
        <div className="ml-auto flex flex-col items-end gap-1">
          <div className="flex items-center gap-2">
            <span className="text-[11px] text-muted-foreground">{underlying} spot</span>
            {spotTick?.ltp != null ? <FlashPrice value={spotTick.ltp} className="text-base font-semibold" /> : <span className="text-xs font-semibold tracking-widest text-muted-foreground">DATA UNAVAILABLE</span>}
            <FreshnessBadge snap={spotTick} />
          </div>
          {chain.data ? (
            <div className="flex flex-wrap justify-end gap-2 text-[11px] text-muted-foreground">
              <span>ATM {chain.data.atm_strike !== null ? fmtNum(chain.data.atm_strike) : "unknown (no spot)"}</span>
              <span>lot {chain.data.lot_size ?? DASH}</span>
              <span>
                {chain.data.rows.length} of {chain.data.strike_count_total} strikes
              </span>
              <span>expiry code {chain.data.expiry_code}</span>
            </div>
          ) : null}
        </div>
      </Panel>

      {expiries.error ? <ErrorPanel error={expiries.error} /> : null}
      {expiries.data && expiries.data.expiries.length === 0 ? (
        <DataUnavailable reason={`No active ${underlying} option expiries in the instrument master.`} />
      ) : null}
      {chain.error ? <ErrorPanel error={chain.error} onRetry={() => chain.refetch()} /> : null}
      {refreshGreeks.error ? <ErrorPanel error={refreshGreeks.error} /> : null}
      {chain.data ? (
        <div className="flex flex-wrap gap-2 text-[11px] text-muted-foreground">
          {chain.data.greeks_meta ? (
            greeksError ? (
              <Pill tone="warn" title={JSON.stringify(greeksError)}>
                Greeks unavailable: {String((greeksError as { message?: string }).message ?? "broker error")}
              </Pill>
            ) : (
              <span>
                Greeks: {chain.data.greeks_meta.count} contracts from {chain.data.greeks_meta.source}, fetched{" "}
                {fmtDateTimeIST(chain.data.greeks_meta.fetched_at_ms ?? null)}
              </span>
            )
          ) : (
            <Pill tone="muted">Greeks not requested (broker not connected)</Pill>
          )}
          {chain.data.seeded_from_quote_api ? <span>· {chain.data.seeded_from_quote_api} legs seeded from the Quote API</span> : null}
          {chain.data.seed_error ? <Pill tone="warn">Quote seed failed: {chain.data.seed_error}</Pill> : null}
          {Object.entries(chain.data.unavailable_fields).map(([k, v]) => (
            <Pill key={k} tone="muted" title={v}>
              {k}: not provided
            </Pill>
          ))}
        </div>
      ) : null}

      <Panel bodyClassName="p-0">
        {chain.isPending && activeExpiry ? (
          <div className="p-3">
            <Loading label="Building chain…" />
          </div>
        ) : (
          <div className="max-h-[70vh] overflow-auto">
            <table className="w-full border-collapse text-xs">
              <thead className="sticky top-0 z-10 bg-muted/90 backdrop-blur">
                <tr className="text-[10px] tracking-wide text-muted-foreground uppercase">
                  <th colSpan={allGreeks ? 11 : 8} className="border-b border-border py-1 text-center text-up">
                    Calls (CE)
                  </th>
                  <th className="border-x border-b border-border py-1" />
                  <th colSpan={allGreeks ? 11 : 8} className="border-b border-border py-1 text-center text-down">
                    Puts (PE)
                  </th>
                </tr>
                <tr className="text-[11px] text-muted-foreground">
                  {sideHeaders(allGreeks).map((h) => (
                    <Th key={`ce-${h}`}>{h}</Th>
                  ))}
                  <th className="border-x border-border px-2 py-1 text-center font-semibold text-foreground">Strike</th>
                  {sideHeaders(allGreeks)
                    .slice()
                    .reverse()
                    .map((h) => (
                      <Th key={`pe-${h}`}>{h}</Th>
                    ))}
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <ChainRowView key={r.strike} row={r} allGreeks={allGreeks} />
                ))}
                {rows.length === 0 && chain.data ? (
                  <tr>
                    <td colSpan={23} className="p-6 text-center text-muted-foreground">
                      No strikes match.
                    </td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
      <p className="text-[11px] text-muted-foreground">
        Shaded cells are in-the-money relative to the latest spot. &ldquo;—&rdquo; means the broker has not provided that value
        (no tick yet, or the optionGreek API did not return the strike). OI change is not provided by SmartAPI and is not computed.
      </p>
    </>
  );
}

function sideHeaders(allGreeks: boolean): string[] {
  // Order for the CE side (outer → strike). PE side is mirrored.
  return allGreeks
    ? ["OI", "Volume", "IV", "Vega", "Theta", "Gamma", "Delta", "Bid", "Ask", "LTP", ""]
    : ["OI", "Volume", "IV", "Delta", "Bid", "Ask", "LTP", ""];
}

function Th({ children }: { children: React.ReactNode }) {
  return <th className="px-2 py-1 text-right font-medium whitespace-nowrap">{children}</th>;
}

const ChainRowView = memo(function ChainRowView({ row, allGreeks }: { row: ChainRow; allGreeks: boolean }) {
  return (
    <tr className={cn("border-t border-border hover:bg-muted/30", row.is_atm && "bg-primary/10")}>
      <LegCells leg={row.ce} allGreeks={allGreeks} side="ce" />
      <td className={cn("num border-x border-border px-2 py-1 text-center font-semibold", row.is_atm && "text-primary")}>
        {fmtNum(row.strike)}
        {row.is_atm ? <span className="ml-1 text-[9px]">ATM</span> : null}
      </td>
      <LegCells leg={row.pe} allGreeks={allGreeks} side="pe" />
    </tr>
  );
});

function LegCells({ leg, allGreeks, side }: { leg: ChainLeg | null; allGreeks: boolean; side: "ce" | "pe" }) {
  const tick = useTick(leg?.exch_seg, leg?.token);
  const n = sideHeaders(allGreeks).length;
  if (!leg) {
    return (
      <>
        {Array.from({ length: n }, (_, i) => (
          <td key={i} className="px-2 py-1 text-right text-muted-foreground/50" title="No contract listed for this strike">
            {DASH}
          </td>
        ))}
      </>
    );
  }
  const g = leg.greeks;
  const itm = leg.moneyness === "ITM";
  const cell = (key: string, content: React.ReactNode, title?: string) => (
    <td key={key} title={title} className={cn("num px-2 py-1 text-right whitespace-nowrap", itm && "bg-warn/[0.06]")}>
      {content}
    </td>
  );
  const bid = tick?.bids?.[0]?.price;
  const ask = tick?.asks?.[0]?.price;
  const cells: React.ReactNode[] = [
    cell("oi", fmtInt(tick?.open_interest), "Open interest (SnapQuote / Quote API)"),
    cell("vol", fmtInt(tick?.volume), "Volume traded today"),
    cell("iv", g?.iv != null ? fmtNum(g.iv, 2) : DASH, g ? "Implied volatility (optionGreek API)" : "Not returned by optionGreek API"),
  ];
  if (allGreeks) {
    cells.push(
      cell("vega", g?.vega != null ? fmtNum(g.vega, 4) : DASH),
      cell("theta", g?.theta != null ? fmtNum(g.theta, 4) : DASH),
      cell("gamma", g?.gamma != null ? fmtNum(g.gamma, 6) : DASH),
    );
  }
  cells.push(
    cell("delta", g?.delta != null ? fmtNum(g.delta, 4) : DASH),
    cell("bid", fmtPrice(bid), "Best bid (depth level 1)"),
    cell("ask", fmtPrice(ask), "Best ask (depth level 1)"),
    <td key="ltp" className={cn("px-2 py-1 text-right font-semibold whitespace-nowrap", itm && "bg-warn/[0.06]")}>
      {tick?.ltp != null ? <FlashPrice value={tick.ltp} /> : <span title="No tick or quote received">{DASH}</span>}
    </td>,
    <td key="act" className={cn("px-1 py-1 whitespace-nowrap", itm && "bg-warn/[0.06]")}>
      <span className="flex items-center justify-end gap-0.5">
        <FreshnessBadge snap={tick} compact />
        <Link title={`Depth: ${leg.symbol}`} href={`/depth?exch=${leg.exch_seg}&token=${leg.token}`} className="rounded p-0.5 text-muted-foreground hover:bg-accent hover:text-foreground">
          <LayersIcon className="size-3" />
        </Link>
        <Link title={`Chart: ${leg.symbol}`} href={`/chart?exch=${leg.exch_seg}&token=${leg.token}`} className="rounded p-0.5 text-muted-foreground hover:bg-accent hover:text-foreground">
          <CandlestickChartIcon className="size-3" />
        </Link>
      </span>
    </td>,
  );
  return <>{side === "ce" ? cells : cells.slice().reverse()}</>;
}
