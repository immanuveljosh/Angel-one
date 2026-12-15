"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import {
  CandlestickSeries,
  ColorType,
  HistogramSeries,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type UTCTimestamp,
} from "lightweight-charts";
import { RefreshCwIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { InstrumentSearch } from "@/components/terminal/instrument-search";
import { BrokerNotice, ErrorPanel, Loading, PageHeader, Panel, useBrokerReady } from "@/components/terminal/panels";
import { DataUnavailable, FlashPrice, FreshnessBadge, Pill } from "@/components/terminal/status";
import { get, qs } from "@/lib/api";
import { useFeed, useTick, type FeedItem } from "@/lib/feed";
import { fmtDateTimeIST, fmtTimeIST } from "@/lib/format";
import { candleBucket, istCrosshair, istInputToIso, istInputValue, istTickMark } from "@/lib/ist";
import { qk } from "@/lib/queries";
import type { CandlesResponse, DashboardResponse, Instrument, IntervalInfo } from "@/lib/types";

const DEFAULT_LOOKBACK_DAYS: Record<string, number> = {
  ONE_MINUTE: 5,
  THREE_MINUTE: 10,
  FIVE_MINUTE: 15,
  TEN_MINUTE: 30,
  FIFTEEN_MINUTE: 45,
  THIRTY_MINUTE: 90,
  ONE_HOUR: 180,
  ONE_DAY: 730,
};

interface Bar {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
}

export function ChartView() {
  const params = useSearchParams();
  const brokerReady = useBrokerReady();
  const paramExch = params.get("exch");
  const paramToken = params.get("token");
  const dash = useQuery({ queryKey: qk.dashboard, queryFn: () => get<DashboardResponse>("/api/market/dashboard") });
  const nifty = dash.data?.indices.find((i) => i.key === "NSE:NIFTY")?.instrument ?? null;

  const [picked, setPicked] = useState<Instrument | null>(null);
  const fromParam = useQuery({
    queryKey: ["instrument", paramExch, paramToken],
    queryFn: () => get<Instrument>(`/api/instruments/${encodeURIComponent(paramExch!)}/${encodeURIComponent(paramToken!)}`),
    enabled: !!paramExch && !!paramToken,
  });
  const inst = picked ?? fromParam.data ?? nifty;

  const intervals = useQuery({
    queryKey: ["historical", "intervals"],
    queryFn: () => get<{ intervals: IntervalInfo[] }>("/api/historical/intervals"),
    staleTime: Infinity,
  });
  const [interval, setIntervalValue] = useState("FIVE_MINUTE");
  const ivInfo = intervals.data?.intervals.find((i) => i.value === interval);
  const [range, setRange] = useState<{ from: string; to: string } | null>(null);
  // Default window ends at `anchor`; it is re-anchored to "now" by user actions (reload / interval change).
  const [anchor, setAnchor] = useState(() => Date.now());
  const effectiveRange = useMemo(() => {
    if (range) return range;
    const days = DEFAULT_LOOKBACK_DAYS[interval] ?? 5;
    return { from: istInputValue(anchor - days * 86_400_000), to: istInputValue(anchor) };
  }, [range, interval, anchor]);

  const candles = useQuery({
    queryKey: ["historical", inst?.exch_seg, inst?.token, interval, effectiveRange.from, effectiveRange.to],
    queryFn: () =>
      get<CandlesResponse>(
        `/api/historical/candles${qs({
          exchange: inst!.exch_seg,
          token: inst!.token,
          interval,
          from: istInputToIso(effectiveRange.from),
          to: istInputToIso(effectiveRange.to),
        })}`,
      ),
    enabled: !!inst && brokerReady, // getCandleData needs an authenticated broker session
    retry: false,
    staleTime: 30_000,
  });

  const feedItems = useMemo<FeedItem[]>(() => (inst ? [{ exch_seg: inst.exch_seg, token: inst.token, mode: "QUOTE" }] : []), [inst]);
  useFeed("chart", feedItems);
  const tick = useTick(inst?.exch_seg, inst?.token);

  return (
    <>
      <PageHeader
        title="NIFTY Live Chart"
        subtitle="Historical candles from SmartAPI getCandleData; the last bar is updated from live WebSocket ticks."
        actions={
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              if (range) void candles.refetch();
              else setAnchor(Date.now());
            }}
            disabled={!inst || candles.isFetching}
          >
            <RefreshCwIcon /> Reload candles
          </Button>
        }
      />
      <BrokerNotice />
      <Panel bodyClassName="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1">
          <span className="text-[11px] text-muted-foreground">Instrument</span>
          <InstrumentSearch onSelect={setPicked} placeholder="Change instrument…" />
        </div>
        <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
          Interval
          <select
            value={interval}
            onChange={(e) => {
              setIntervalValue(e.target.value);
              setRange(null);
              setAnchor(Date.now());
            }}
            className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
          >
            {(intervals.data?.intervals ?? []).map((i) => (
              <option key={i.value} value={i.value}>
                {i.value} (max {i.max_days_per_request}d / request)
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
          From (IST)
          <input
            type="datetime-local"
            value={effectiveRange.from}
            onChange={(e) => setRange({ ...effectiveRange, from: e.target.value })}
            className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
          />
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-muted-foreground">
          To (IST)
          <input
            type="datetime-local"
            value={effectiveRange.to}
            onChange={(e) => setRange({ ...effectiveRange, to: e.target.value })}
            className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
          />
        </label>
      </Panel>
      <Panel
        title={inst ? `${inst.symbol} · ${inst.exch_seg}:${inst.token} · ${interval}` : "Chart"}
        right={
          <>
            {tick ? <FlashPrice value={tick.ltp} className="text-sm font-semibold" /> : null}
            <FreshnessBadge snap={tick} />
          </>
        }
        bodyClassName="p-0"
      >
        {!inst ? (
          <div className="p-3">{dash.isPending || fromParam.isPending ? <Loading /> : <DataUnavailable reason="Select an instrument." />}</div>
        ) : !brokerReady ? (
          <div className="p-3">
            <DataUnavailable reason="Historical candles require an authenticated broker session (SmartAPI getCandleData)." />
          </div>
        ) : candles.error ? (
          <div className="p-3">
            <ErrorPanel error={candles.error} onRetry={() => candles.refetch()} />
          </div>
        ) : candles.isPending ? (
          <div className="p-3">
            <Loading label="Loading candles from SmartAPI…" />
          </div>
        ) : candles.data.candles.length === 0 ? (
          <div className="p-3">
            <DataUnavailable reason="SmartAPI returned no candles for this range. Nothing is synthesised." />
          </div>
        ) : (
          <CandleChart data={candles.data} intervalS={ivInfo?.seconds ?? 300} ltp={tick?.source === "smartapi_ws" ? tick.ltp : null} tickAt={tick?.exchange_ts_ms ?? tick?.client_at ?? null} />
        )}
      </Panel>
      {candles.data ? (
        <div className="flex flex-wrap gap-3 text-[11px] text-muted-foreground">
          <span>{candles.data.candles.length} candles</span>
          <span>source {candles.data.source}</span>
          <span>{candles.data.served_from_cache ? "served from local cache of broker data" : `${candles.data.broker_requests} broker request(s)`}</span>
          {candles.data.rejected_records ? <Pill tone="warn">{candles.data.rejected_records} invalid records rejected</Pill> : null}
          <span>
            {fmtDateTimeIST(candles.data.from)} → {fmtDateTimeIST(candles.data.to)}
          </span>
        </div>
      ) : null}
    </>
  );
}

function CandleChart({
  data,
  intervalS,
  ltp,
  tickAt,
}: {
  data: CandlesResponse;
  intervalS: number;
  ltp: number | null | undefined;
  tickAt: number | null;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const lastBarRef = useRef<Bar | null>(null);
  const [live, setLive] = useState<{ bucket: number; since: number; partial: boolean } | null>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const css = getComputedStyle(document.documentElement);
    const up = css.getPropertyValue("--up").trim() || "#26a69a";
    const down = css.getPropertyValue("--down").trim() || "#ef5350";
    const chart = createChart(el, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: "transparent" },
        textColor: "rgba(220,225,235,0.75)",
        fontSize: 11,
        attributionLogo: false,
      },
      grid: { vertLines: { color: "rgba(255,255,255,0.04)" }, horzLines: { color: "rgba(255,255,255,0.04)" } },
      rightPriceScale: { borderColor: "rgba(255,255,255,0.1)" },
      timeScale: {
        borderColor: "rgba(255,255,255,0.1)",
        timeVisible: intervalS < 86_400,
        secondsVisible: false,
        tickMarkFormatter: (t: unknown, type: number) => istTickMark(Number(t), type),
      },
      localization: { timeFormatter: (t: unknown) => istCrosshair(Number(t)) },
    });
    const series = chart.addSeries(CandlestickSeries, {
      upColor: up,
      downColor: down,
      borderUpColor: up,
      borderDownColor: down,
      wickUpColor: up,
      wickDownColor: down,
    });
    const vol = chart.addSeries(HistogramSeries, { priceScaleId: "vol", priceFormat: { type: "volume" }, color: "rgba(120,140,170,0.35)" });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    const bars = data.candles.map((c) => ({ time: c.time as UTCTimestamp, open: c.open, high: c.high, low: c.low, close: c.close }));
    series.setData(bars);
    vol.setData(data.candles.map((c) => ({ time: c.time as UTCTimestamp, value: c.volume })));
    chart.timeScale().fitContent();
    chartRef.current = chart;
    seriesRef.current = series;
    lastBarRef.current = bars.length ? { ...bars[bars.length - 1] } : null;
    return () => {
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
      lastBarRef.current = null;
    };
  }, [data, intervalS]);

  // Live update of the forming bar from real WebSocket LTP ticks only.
  useEffect(() => {
    const series = seriesRef.current;
    if (!series || ltp === null || ltp === undefined || !tickAt) return;
    const t = Math.floor(tickAt / 1000);
    const bucket = candleBucket(t, intervalS);
    const last = lastBarRef.current;
    let bar: Bar;
    let partial = false;
    if (last && last.time === bucket) {
      bar = { ...last, high: Math.max(last.high, ltp), low: Math.min(last.low, ltp), close: ltp };
    } else if (!last || bucket > last.time) {
      // New period with no broker candle yet: open is the first tick seen here (partial bar).
      bar = { time: bucket, open: ltp, high: ltp, low: ltp, close: ltp };
      partial = true;
    } else {
      return; // tick older than the last broker candle; ignore
    }
    series.update({ ...bar, time: bar.time as UTCTimestamp });
    lastBarRef.current = bar;
    setLive((prev) =>
      prev && prev.bucket === bucket ? prev : { bucket, since: tickAt, partial: partial || (prev?.partial ?? false) && prev?.bucket === bucket },
    );
  }, [ltp, tickAt, intervalS]);

  return (
    <div className="relative">
      <div ref={ref} className="h-[520px] w-full" />
      <div className="pointer-events-none absolute top-2 left-2 rounded bg-background/70 px-2 py-1 text-[11px] text-muted-foreground">
        {live
          ? live.partial
            ? `Last bar: built from live ticks since ${fmtTimeIST(live.since)} IST (partial — open is first tick observed)`
            : `Last bar: broker candle updated with live ticks (since ${fmtTimeIST(live.since)} IST)`
          : "All bars: SmartAPI historical candles"}
      </div>
    </div>
  );
}
