"use client";

import Link from "next/link";
import { useEffect, useMemo } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { CandlestickChartIcon, LayersIcon, Trash2Icon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { InstrumentSearch } from "@/components/terminal/instrument-search";
import { BrokerNotice, ErrorPanel, Loading, PageHeader, Panel } from "@/components/terminal/panels";
import { FlashPrice, FreshnessBadge } from "@/components/terminal/status";
import { del, get, post } from "@/lib/api";
import { useFeed, useMarket, useTick, type FeedItem } from "@/lib/feed";
import { DASH, fmtDateIST, fmtInt, fmtPct, fmtPrice, fmtSigned, signClass, toNum } from "@/lib/format";
import { qk } from "@/lib/queries";
import type { Instrument, WatchlistEntry } from "@/lib/types";
import { cn } from "@/lib/utils";

export function WatchlistView() {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: qk.watchlist, queryFn: () => get<WatchlistEntry[]>("/api/watchlist") });
  const ingest = useMarket((s) => s.ingest);
  useEffect(() => {
    const snaps = (list.data ?? []).map((w) => w.quote).filter((q) => q !== null);
    if (snaps.length) ingest(snaps);
  }, [list.data, ingest]);

  const add = useMutation({
    mutationFn: (i: Instrument) => post<{ id: number; duplicate: boolean }>("/api/watchlist", { exch_seg: i.exch_seg, token: i.token }),
    onSuccess: (r, i) => {
      if (r.duplicate) toast.info(`${i.symbol} is already in the watchlist`);
      else toast.success(`Added ${i.symbol}`);
      void qc.invalidateQueries({ queryKey: qk.watchlist });
    },
    onError: (e) => toast.error((e as Error).message),
  });
  const remove = useMutation({
    mutationFn: (id: number) => del<{ deleted: boolean }>(`/api/watchlist/${id}`),
    onSuccess: (r) => {
      if (!r.deleted) toast.warning("Item was already removed");
      void qc.invalidateQueries({ queryKey: qk.watchlist });
    },
    onError: (e) => toast.error((e as Error).message),
  });

  const items = useMemo<FeedItem[]>(
    () => (list.data ?? []).map((w) => ({ exch_seg: w.exch_seg, token: w.token, mode: "QUOTE" as const })),
    [list.data],
  );
  useFeed("watchlist", items);

  return (
    <>
      <PageHeader title="Watchlist" subtitle="Persisted on the server. Prices stream from the SmartAPI WebSocket (QUOTE mode)." />
      <BrokerNotice />
      <Panel bodyClassName="flex flex-wrap items-center gap-3">
        <InstrumentSearch onSelect={(i) => add.mutate(i)} placeholder="Add instrument from master…" />
        {add.isPending ? <span className="text-xs text-muted-foreground">Adding…</span> : null}
      </Panel>
      {list.error ? <ErrorPanel error={list.error} onRetry={() => list.refetch()} /> : null}
      <Panel bodyClassName="p-0">
        {list.isPending ? (
          <div className="p-3">
            <Loading />
          </div>
        ) : (
          <div className="overflow-auto">
            <table className="w-full text-xs">
              <thead className="bg-muted/60 text-[11px] text-muted-foreground">
                <tr>
                  <th className="px-2 py-1.5 text-left font-medium">Symbol</th>
                  <th className="px-2 py-1.5 text-left font-medium">Exch</th>
                  <th className="px-2 py-1.5 text-right font-medium">LTP</th>
                  <th className="px-2 py-1.5 text-right font-medium" title="Computed in browser: LTP − close">Chg vs close</th>
                  <th className="px-2 py-1.5 text-right font-medium">Open</th>
                  <th className="px-2 py-1.5 text-right font-medium">High</th>
                  <th className="px-2 py-1.5 text-right font-medium">Low</th>
                  <th className="px-2 py-1.5 text-right font-medium">Close</th>
                  <th className="px-2 py-1.5 text-right font-medium">Volume</th>
                  <th className="px-2 py-1.5 text-left font-medium">Data</th>
                  <th className="px-2 py-1.5" />
                </tr>
              </thead>
              <tbody>
                {(list.data ?? []).length === 0 ? (
                  <tr>
                    <td colSpan={11} className="p-6 text-center text-muted-foreground">
                      Watchlist is empty. Search the instrument master above to add instruments.
                    </td>
                  </tr>
                ) : (
                  list.data!.map((w) => <WatchRow key={w.id} w={w} onRemove={() => remove.mutate(w.id)} removing={remove.isPending && remove.variables === w.id} />)
                )}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </>
  );
}

function WatchRow({ w, onRemove, removing }: { w: WatchlistEntry; onRemove: () => void; removing: boolean }) {
  const t = useTick(w.exch_seg, w.token);
  const ltp = toNum(t?.ltp);
  const close = toNum(t?.close);
  const chg = ltp !== null && close ? ltp - close : null;
  return (
    <tr className="border-t border-border hover:bg-muted/30">
      <td className="px-2 py-1">
        <div className="font-medium">{w.symbol}</div>
        <div className="text-[10px] text-muted-foreground">
          {w.instrument ? `${w.instrument.instrument_type || "EQ/other"}${w.instrument.expiry ? ` · ${fmtDateIST(w.instrument.expiry)}` : ""} · lot ${w.instrument.lot_size}` : "not in active master"}
        </div>
      </td>
      <td className="px-2 py-1 text-muted-foreground">
        {w.exch_seg}:{w.token}
      </td>
      <td className="px-2 py-1 text-right font-semibold">{ltp !== null ? <FlashPrice value={ltp} /> : DASH}</td>
      <td className={cn("num px-2 py-1 text-right", signClass(chg))}>
        {fmtSigned(chg)} <span className="text-[10px]">({fmtPct(chg !== null && close ? (chg / close) * 100 : null)})</span>
      </td>
      <td className="num px-2 py-1 text-right">{fmtPrice(t?.open)}</td>
      <td className="num px-2 py-1 text-right">{fmtPrice(t?.high)}</td>
      <td className="num px-2 py-1 text-right">{fmtPrice(t?.low)}</td>
      <td className="num px-2 py-1 text-right">{fmtPrice(t?.close)}</td>
      <td className="num px-2 py-1 text-right">{fmtInt(t?.volume)}</td>
      <td className="px-2 py-1">
        <FreshnessBadge snap={t} />
      </td>
      <td className="px-2 py-1">
        <span className="flex justify-end gap-1">
          <Button size="icon-xs" variant="ghost" title="Market depth" nativeButton={false} render={<Link href={`/depth?exch=${w.exch_seg}&token=${w.token}`} />}>
            <LayersIcon />
          </Button>
          <Button size="icon-xs" variant="ghost" title="Chart" nativeButton={false} render={<Link href={`/chart?exch=${w.exch_seg}&token=${w.token}`} />}>
            <CandlestickChartIcon />
          </Button>
          <Button size="icon-xs" variant="ghost" title="Remove" onClick={onRemove} disabled={removing}>
            <Trash2Icon />
          </Button>
        </span>
      </td>
    </tr>
  );
}
