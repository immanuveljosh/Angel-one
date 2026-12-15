"use client";

import { useMemo } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { RefreshCwIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { asRows, BrokerTable, type Column } from "@/components/terminal/broker-table";
import { BrokerNotice, ErrorPanel, FetchedAt, Kv, Loading, PageHeader, Panel, useBrokerReady } from "@/components/terminal/panels";
import { DataUnavailable, FlashPrice, FreshnessBadge } from "@/components/terminal/status";
import { get } from "@/lib/api";
import { useFeed, useTick, type FeedItem } from "@/lib/feed";
import { display, fmtNum, fmtPrice, signClass } from "@/lib/format";
import { qk, useAccount } from "@/lib/queries";
import type { AccountResponse, BrokerRow } from "@/lib/types";
import { cn } from "@/lib/utils";

function useForceRefresh(resource: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => get<AccountResponse>(`/api/account/${resource}?force=true`),
    onSuccess: (d) => qc.setQueryData(qk.account(resource), d),
  });
}

function AccountFrame({
  title,
  subtitle,
  resource,
  intervalMs,
  children,
}: {
  title: string;
  subtitle: string;
  resource: string;
  intervalMs?: number;
  children: (data: unknown) => React.ReactNode;
}) {
  const ready = useBrokerReady();
  const q = useAccount(resource, { enabled: ready, intervalMs });
  const refresh = useForceRefresh(resource);
  return (
    <>
      <PageHeader
        title={title}
        subtitle={subtitle}
        actions={
          <>
            <FetchedAt ms={q.data?.fetched_at_ms} cached={q.data?.cached} source={q.data?.source} />
            <Button size="sm" variant="outline" disabled={!ready || refresh.isPending} onClick={() => refresh.mutate()}>
              <RefreshCwIcon /> Refresh
            </Button>
          </>
        }
      />
      <BrokerNotice />
      {refresh.error ? <ErrorPanel error={refresh.error} /> : null}
      {q.error ? <ErrorPanel error={q.error} onRetry={() => q.refetch()} /> : null}
      {!ready ? null : q.isPending ? <Loading /> : q.data ? children(q.data.data) : null}
    </>
  );
}

// ------------------------------------------------------------------------------------------ funds
const FUND_FIELDS: [string, string][] = [
  ["net", "Net"],
  ["availablecash", "Available cash"],
  ["availableintradaypayin", "Available intraday pay-in"],
  ["availablelimitmargin", "Available limit margin"],
  ["collateral", "Collateral"],
  ["m2munrealized", "M2M unrealised"],
  ["m2mrealized", "M2M realised"],
  ["utiliseddebits", "Utilised debits"],
  ["utilisedspan", "Utilised SPAN"],
  ["utilisedoptionpremium", "Utilised option premium"],
  ["utilisedholdingsales", "Utilised holding sales"],
  ["utilisedexposure", "Utilised exposure"],
  ["utilisedturnover", "Utilised turnover"],
  ["utilisedpayout", "Utilised payout"],
];

export function FundsView() {
  return (
    <AccountFrame title="Account Funds" subtitle="SmartAPI getRMS (funds and margins), values exactly as returned." resource="funds" intervalMs={30_000}>
      {(data) => {
        if (!data || typeof data !== "object") return <DataUnavailable reason="Broker returned no RMS data." />;
        const d = data as BrokerRow;
        const known = new Set(FUND_FIELDS.map(([k]) => k));
        const extra = Object.keys(d).filter((k) => !known.has(k));
        return (
          <div className="grid gap-3 lg:grid-cols-2">
            <Panel title="Funds & margins (₹)">
              {FUND_FIELDS.map(([k, label]) => (
                <Kv key={k} k={label} v={k in d ? fmtPrice(d[k]) : <span title="Field not returned by broker">not returned</span>} />
              ))}
            </Panel>
            {extra.length ? (
              <Panel title="Other fields returned by broker">
                {extra.map((k) => (
                  <Kv key={k} k={k} v={display(d[k])} />
                ))}
              </Panel>
            ) : null}
          </div>
        );
      }}
    </AccountFrame>
  );
}

// ------------------------------------------------------------------------------------------ holdings
const HOLDING_COLS: Column[] = [
  { key: "tradingsymbol", label: "Symbol" },
  { key: "exchange", label: "Exch" },
  { key: "isin", label: "ISIN" },
  { key: "quantity", label: "Qty", numeric: true },
  { key: "t1quantity", label: "T1 qty", numeric: true },
  { key: "realisedquantity", label: "Realised qty", numeric: true },
  { key: "averageprice", label: "Avg price", numeric: true },
  { key: "ltp", label: "LTP (broker)", numeric: true },
  { key: "close", label: "Close", numeric: true },
  { key: "profitandloss", label: "P&L (broker)", numeric: true, signed: true },
  { key: "pnlpercentage", label: "P&L % (broker)", numeric: true, signed: true },
  { key: "product", label: "Product" },
];

const TOTAL_FIELDS: [string, string][] = [
  ["totalholdingvalue", "Total holding value"],
  ["totalinvvalue", "Total investment value"],
  ["totalprofitandloss", "Total P&L"],
  ["totalpnlpercentage", "Total P&L %"],
];

export function PortfolioView() {
  return (
    <AccountFrame title="Portfolio" subtitle="SmartAPI getAllHolding: holdings and totals as reported by the broker." resource="all_holdings" intervalMs={30_000}>
      {(data) => {
        const d = (data ?? {}) as { holdings?: unknown; totalholding?: BrokerRow | null };
        const totals = d.totalholding ?? null;
        return (
          <>
            <Panel title="Totals (broker-reported)">
              {totals ? (
                <div className="grid gap-x-6 sm:grid-cols-2 lg:grid-cols-4">
                  {TOTAL_FIELDS.map(([k, label]) => (
                    <Kv key={k} k={label} v={<span className={signClass(k.includes("profit") || k.includes("pnl") ? totals[k] : null)}>{fmtNum(totals[k])}</span>} />
                  ))}
                </div>
              ) : (
                <DataUnavailable reason="Broker returned no totals." />
              )}
            </Panel>
            <BrokerTable
              rows={asRows(d.holdings)}
              columns={HOLDING_COLS}
              filterKeys={["tradingsymbol", "isin"]}
              empty="No holdings returned by the broker."
            />
          </>
        );
      }}
    </AccountFrame>
  );
}

// ------------------------------------------------------------------------------------------ positions
const POSITION_COLS: Column[] = [
  { key: "tradingsymbol", label: "Symbol" },
  { key: "exchange", label: "Exch" },
  { key: "producttype", label: "Product" },
  { key: "netqty", label: "Net qty", numeric: true, signed: true },
  { key: "buyqty", label: "Buy qty", numeric: true },
  { key: "sellqty", label: "Sell qty", numeric: true },
  { key: "buyavgprice", label: "Buy avg", numeric: true },
  { key: "sellavgprice", label: "Sell avg", numeric: true },
  { key: "netprice", label: "Net price", numeric: true },
  { key: "netvalue", label: "Net value", numeric: true, signed: true },
  { key: "lotsize", label: "Lot", numeric: true },
  { key: "expirydate", label: "Expiry" },
  { key: "strikeprice", label: "Strike", numeric: true },
  { key: "optiontype", label: "Opt" },
  { key: "pnl", label: "P&L (broker)", numeric: true, signed: true },
  { key: "unrealised", label: "Unrealised (broker)", numeric: true, signed: true },
  { key: "realised", label: "Realised (broker)", numeric: true, signed: true },
];

function LiveLtp({ row }: { row: BrokerRow }) {
  const tick = useTick(String(row.exchange ?? ""), String(row.symboltoken ?? ""));
  return (
    <span className="inline-flex items-center gap-1">
      {tick?.ltp != null ? <FlashPrice value={tick.ltp} /> : "—"}
      <FreshnessBadge snap={tick} compact />
    </span>
  );
}

export function PositionsView() {
  return (
    <AccountFrame
      title="Positions"
      subtitle="SmartAPI getPosition. P&L columns show only values the broker returns; the live LTP column comes from the WebSocket feed."
      resource="positions"
      intervalMs={15_000}
    >
      {(data) => <PositionsTable rows={asRows(data)} />}
    </AccountFrame>
  );
}

function PositionsTable({ rows }: { rows: BrokerRow[] }) {
  const items = useMemo<FeedItem[]>(
    () =>
      rows
        .filter((r) => r.exchange && r.symboltoken)
        .map((r) => ({ exch_seg: String(r.exchange), token: String(r.symboltoken), mode: "LTP" as const })),
    [rows],
  );
  useFeed("positions", items);
  const cols = useMemo<Column[]>(
    () => [...POSITION_COLS.slice(0, 10), { key: "__live_ltp", label: "LTP (live feed)", numeric: true, render: (r) => <LiveLtp row={r} /> }, ...POSITION_COLS.slice(10)],
    [],
  );
  return <BrokerTable rows={rows} columns={cols} filterKeys={["tradingsymbol", "symbolname"]} empty="No open positions returned by the broker." />;
}

// ------------------------------------------------------------------------------------------ trades
const TRADE_COLS: Column[] = [
  { key: "filltime", label: "Fill time" },
  { key: "tradingsymbol", label: "Symbol" },
  { key: "exchange", label: "Exch" },
  { key: "transactiontype", label: "Side", render: (r) => <span className={cn(r.transactiontype === "BUY" ? "text-up" : r.transactiontype === "SELL" ? "text-down" : "")}>{display(r.transactiontype)}</span> },
  { key: "producttype", label: "Product" },
  { key: "fillsize", label: "Fill qty", numeric: true },
  { key: "fillprice", label: "Fill price", numeric: true },
  { key: "tradevalue", label: "Value", numeric: true },
  { key: "orderid", label: "Order ID" },
  { key: "fillid", label: "Fill ID" },
];

export function TradesView() {
  return (
    <AccountFrame title="Trade Book" subtitle="SmartAPI getTradeBook (today's executed trades)." resource="trades" intervalMs={15_000}>
      {(data) => (
        <BrokerTable rows={asRows(data)} columns={TRADE_COLS} filterKeys={["tradingsymbol", "orderid"]} empty="No trades today." rowKey={(r, i) => `${r.fillid ?? i}`} />
      )}
    </AccountFrame>
  );
}

