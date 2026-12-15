"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useMemo } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ActivityIcon,
  BriefcaseIcon,
  CandlestickChartIcon,
  GaugeIcon,
  LayersIcon,
  ListChecksIcon,
  ListIcon,
  LogOutIcon,
  PlugIcon,
  ReceiptIcon,
  SettingsIcon,
  StethoscopeIcon,
  TableIcon,
  WalletIcon,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { get, post } from "@/lib/api";
import { startFeed, stopFeed, useFeed, useMarket, useTick, type FeedItem } from "@/lib/feed";
import { fmtPct, fmtSigned, signClass, toNum } from "@/lib/format";
import { qk, useBrokerStatus, useMe, useTradingStatus } from "@/lib/queries";
import type { DashboardResponse } from "@/lib/types";
import { cn } from "@/lib/utils";
import { LoginScreen } from "./login-screen";
import { Loading } from "./panels";
import { BrokerStateBadge, FeedStateBadge, FlashPrice, FreshnessBadge, Pill } from "./status";

const NAV = [
  { href: "/", label: "Dashboard", icon: GaugeIcon },
  { href: "/chart", label: "NIFTY Live Chart", icon: CandlestickChartIcon },
  { href: "/options", label: "Options Chain", icon: TableIcon },
  { href: "/depth", label: "Market Depth", icon: LayersIcon },
  { href: "/watchlist", label: "Watchlist", icon: ListIcon },
  { href: "/portfolio", label: "Portfolio", icon: BriefcaseIcon },
  { href: "/positions", label: "Positions", icon: ActivityIcon },
  { href: "/orders", label: "Order Book", icon: ListChecksIcon },
  { href: "/trades", label: "Trade Book", icon: ReceiptIcon },
  { href: "/funds", label: "Account Funds", icon: WalletIcon },
  { href: "/broker", label: "Broker Connection", icon: PlugIcon },
  { href: "/settings", label: "Settings", icon: SettingsIcon },
  { href: "/diagnostics", label: "API Diagnostics", icon: StethoscopeIcon },
] as const;

export function AppShell({ children }: { children: React.ReactNode }) {
  const me = useMe();
  if (me.isPending) return <Loading label="Checking session…" />;
  if (me.error) {
    return (
      <div className="p-6 text-sm">
        Backend unreachable: {(me.error as Error).message}.{" "}
        <button className="underline" onClick={() => me.refetch()}>
          Retry
        </button>
      </div>
    );
  }
  if (!me.data) return <LoginScreen />;
  return <Terminal user={me.data.user}>{children}</Terminal>;
}

function Terminal({ user, children }: { user: string; children: React.ReactNode }) {
  const pathname = usePathname();
  const qc = useQueryClient();

  useEffect(() => {
    startFeed();
    return () => stopFeed();
  }, []);

  const logout = useMutation({
    mutationFn: () => post("/api/auth/logout"),
    onSettled: () => {
      stopFeed();
      qc.clear();
      qc.setQueryData(qk.me, null);
    },
  });

  return (
    <div className="flex min-h-screen">
      <aside className="sticky top-0 hidden h-screen w-52 shrink-0 flex-col border-r border-sidebar-border bg-sidebar md:flex">
        <div className="border-b border-sidebar-border px-3 py-2.5">
          <div className="text-sm font-semibold tracking-tight">NIFTY Terminal</div>
          <div className="text-[10px] text-muted-foreground">Angel One SmartAPI · market data</div>
        </div>
        <nav className="flex-1 overflow-y-auto py-1">
          {NAV.map(({ href, label, icon: Icon }) => {
            const active = href === "/" ? pathname === "/" : pathname.startsWith(href);
            return (
              <Link
                key={href}
                href={href}
                className={cn(
                  "mx-1.5 flex items-center gap-2 rounded-md px-2 py-1.5 text-xs text-sidebar-foreground/80 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground",
                  active && "bg-sidebar-accent font-medium text-sidebar-accent-foreground",
                )}
              >
                <Icon className="size-3.5" />
                {label}
              </Link>
            );
          })}
        </nav>
        <div className="flex items-center justify-between border-t border-sidebar-border px-3 py-2 text-xs">
          <span className="truncate text-muted-foreground">{user}</span>
          <Button size="icon-xs" variant="ghost" title="Sign out" onClick={() => logout.mutate()}>
            <LogOutIcon />
          </Button>
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <StatusBar />
        <nav className="flex gap-1 overflow-x-auto border-b border-border px-2 py-1 md:hidden">
          {NAV.map(({ href, label }) => (
            <Link key={href} href={href} className={cn("rounded px-2 py-1 text-xs whitespace-nowrap", pathname === href ? "bg-accent" : "text-muted-foreground")}>
              {label}
            </Link>
          ))}
        </nav>
        <main className="flex min-w-0 flex-1 flex-col gap-3 p-3">{children}</main>
      </div>
    </div>
  );
}

function StatusBar() {
  const broker = useBrokerStatus();
  const trading = useTradingStatus();
  const socket = useMarket((s) => s.socket);
  const server = useMarket((s) => s.server);
  const dash = useQuery({
    queryKey: qk.dashboard,
    queryFn: () => get<DashboardResponse>("/api/market/dashboard"),
    refetchInterval: 30_000,
  });
  const ingest = useMarket((s) => s.ingest);
  useEffect(() => {
    const snaps = (dash.data?.indices ?? []).map((i) => i.quote).filter((q) => q !== null);
    if (snaps.length) ingest(snaps);
  }, [dash.data, ingest]);
  const items = useMemo<FeedItem[]>(
    () =>
      (dash.data?.indices ?? [])
        .filter((i) => i.instrument)
        .map((i) => ({ exch_seg: i.instrument!.exch_seg, token: i.instrument!.token, mode: "QUOTE" as const })),
    [dash.data],
  );
  useFeed("dashboard", items);

  return (
    <header className="sticky top-0 z-20 flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-border bg-background/95 px-3 py-1.5 backdrop-blur">
      {(dash.data?.indices ?? []).map((i) => (
        <MiniTicker key={i.key} label={i.instrument?.name ?? i.key} exch={i.instrument?.exch_seg} token={i.instrument?.token} />
      ))}
      <div className="ml-auto flex flex-wrap items-center gap-1.5">
        {dash.data ? (
          <Pill tone={dash.data.market.phase === "OPEN" ? "ok" : "muted"} title={dash.data.market.note}>
            Market {dash.data.market.phase.replaceAll("_", " ")}
          </Pill>
        ) : null}
        <BrokerStateBadge
          state={broker.data?.connection_state ?? broker.data?.state}
          title={broker.data?.degraded_reasons?.length ? broker.data.degraded_reasons.join("; ") : undefined}
        />
        <FeedStateBadge state={server?.feed_state ?? broker.data?.feed} />
        <Pill tone={socket === "open" ? "ok" : socket === "connecting" || socket === "reconnecting" ? "warn" : "bad"} title="Browser ↔ backend socket">
          UI link {socket}
        </Pill>
        {trading.data ? (
          <Pill tone={trading.data.order_routing_allowed ? "bad" : "muted"} title={trading.data.note}>
            Trading {trading.data.order_routing_allowed ? "LIVE" : "disabled"}
          </Pill>
        ) : null}
      </div>
    </header>
  );
}

function MiniTicker({ label, exch, token }: { label: string; exch?: string; token?: string }) {
  const tick = useTick(exch, token);
  const ltp = toNum(tick?.ltp);
  const close = toNum(tick?.close);
  // Change vs previous close: both values are broker-provided (QUOTE-mode tick fields).
  const chg = ltp !== null && close !== null && close !== 0 ? ltp - close : null;
  const pct = chg !== null && close ? (chg / close) * 100 : null;
  return (
    <div className="flex items-center gap-2 text-xs">
      <span className="font-semibold">{label}</span>
      {tick && ltp !== null ? (
        <>
          <FlashPrice value={ltp} className="font-semibold" />
          <span className={cn("num", signClass(chg))} title="Computed in the browser from two broker fields: LTP − close (QUOTE tick)">
            {fmtSigned(chg)} ({fmtPct(pct)})
          </span>
          <FreshnessBadge snap={tick} compact />
        </>
      ) : (
        <span className="text-[10px] font-semibold tracking-widest text-muted-foreground">DATA UNAVAILABLE</span>
      )}
    </div>
  );
}
