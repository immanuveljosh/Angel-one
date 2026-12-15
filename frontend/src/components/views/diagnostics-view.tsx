"use client";

import { useQuery } from "@tanstack/react-query";
import { useShallow } from "zustand/react/shallow";

import { ErrorPanel, Kv, Loading, PageHeader, Panel } from "@/components/terminal/panels";
import { BrokerStateBadge, FeedStateBadge, Pill } from "@/components/terminal/status";
import { get } from "@/lib/api";
import { useMarket } from "@/lib/feed";
import { display, fmtAge, fmtDateTimeIST, fmtInt, fmtNum } from "@/lib/format";
import { qk } from "@/lib/queries";
import { cn } from "@/lib/utils";

interface RateRow {
  client_code: string;
  category: string;
  limits: { per_second: number; per_minute: number; per_hour: number };
  used_last_second: number;
  used_last_minute: number;
  used_last_hour: number;
  frozen_for_s: number;
  calls: number;
  waited_calls: number;
  total_wait_s: number;
  rejected_local: number;
  rejected_remote: number;
}

interface CallRow {
  ts: number;
  method: string;
  route: string;
  http_status: number | null;
  ok: boolean;
  latency_ms: number;
  error_code: string | null;
  error: string | null;
  rate_wait_ms: number;
  attempt: number;
}

interface Diagnostics {
  generated_at: string;
  uptime_s: number;
  trading: Record<string, unknown>;
  broker_session: Record<string, unknown> & { state: string };
  market_feed: Record<string, unknown> & { state: string; consumers?: unknown; failed_subscriptions?: unknown[]; server_errors?: unknown[] };
  order_feed: Record<string, unknown> & { state?: string };
  market_hub: Record<string, unknown>;
  rate_limits: RateRow[];
  recent_api_calls: CallRow[];
  instruments: Record<string, unknown>;
  instrument_sync_error: string | null;
}

interface AuditRow {
  id: number;
  ts: string | null;
  actor: string;
  action: string;
  outcome: string;
  details: unknown;
}

function Flat({ obj, skip = [] }: { obj: Record<string, unknown>; skip?: string[] }) {
  return (
    <>
      {Object.entries(obj)
        .filter(([k]) => !skip.includes(k))
        .map(([k, v]) => (
          <Kv key={k} k={k} v={<span className="break-all">{display(v)}</span>} />
        ))}
    </>
  );
}

export function DiagnosticsView() {
  const diag = useQuery({ queryKey: qk.diagnostics, queryFn: () => get<Diagnostics>("/api/diagnostics"), refetchInterval: 5_000 });
  const ready = useQuery({
    queryKey: ["readyz"],
    queryFn: async () => {
      const r = await fetch("/readyz", { cache: "no-store" }).catch(() => null);
      return r ? { status: r.status, body: (await r.json().catch(() => null)) as unknown } : null;
    },
    refetchInterval: 15_000,
  });
  const audit = useQuery({ queryKey: ["audit"], queryFn: () => get<AuditRow[]>("/api/audit?limit=100"), refetchInterval: 15_000 });
  const ui = useMarket(
    useShallow((s) => ({ socket: s.socket, socketError: s.socketError, lastMessageAt: s.lastMessageAt, errors: s.errors, ticks: Object.keys(s.ticks).length })),
  );
  const d = diag.data;

  return (
    <>
      <PageHeader
        title="API Diagnostics"
        subtitle={d ? `Generated ${fmtDateTimeIST(d.generated_at)} · backend uptime ${fmtAge(d.uptime_s * 1000)}` : "Live health of backend, SmartAPI session, feeds and rate limits. No secrets are shown."}
      />
      {diag.error ? <ErrorPanel error={diag.error} onRetry={() => diag.refetch()} /> : null}
      {!d ? (
        <Loading />
      ) : (
        <>
          <div className="grid gap-3 lg:grid-cols-3">
            <Panel title="Broker session" right={<BrokerStateBadge state={d.broker_session.state} />}>
              <Flat obj={d.broker_session} skip={["profile"]} />
            </Panel>
            <Panel title="SmartAPI market WebSocket" right={<FeedStateBadge state={d.market_feed.state} />}>
              <Flat obj={d.market_feed} skip={["consumers", "failed_subscriptions", "server_errors"]} />
              <details className="pt-2 text-xs">
                <summary className="cursor-pointer text-muted-foreground">Subscription consumers</summary>
                <pre className="max-h-48 overflow-auto text-[11px]">{JSON.stringify(d.market_feed.consumers, null, 2)}</pre>
              </details>
              {d.market_feed.failed_subscriptions?.length ? (
                <pre className="pt-2 text-[11px] text-down">{JSON.stringify(d.market_feed.failed_subscriptions, null, 2)}</pre>
              ) : null}
              {d.market_feed.server_errors?.length ? (
                <pre className="pt-2 text-[11px] text-down">{JSON.stringify(d.market_feed.server_errors, null, 2)}</pre>
              ) : null}
            </Panel>
            <div className="flex flex-col gap-3">
              <Panel title="Order-update WebSocket" right={<FeedStateBadge state={d.order_feed.state} />}>
                <Flat obj={d.order_feed} />
              </Panel>
              <Panel title="Browser link (this tab)">
                <Kv k="Socket" v={ui.socket} />
                <Kv k="Last message" v={ui.lastMessageAt ? fmtDateTimeIST(ui.lastMessageAt) : "—"} />
                <Kv k="Instruments with data" v={fmtInt(ui.ticks)} />
                <Kv k="Socket error" v={ui.socketError ?? "—"} />
                {ui.errors.slice(0, 5).map((e) => (
                  <div key={e.at + e.message} className="text-[11px] text-down">
                    {fmtDateTimeIST(e.at)}: {e.message}
                  </div>
                ))}
              </Panel>
            </div>
          </div>
          <div className="grid gap-3 lg:grid-cols-3">
            <Panel title="Readiness (/readyz)">
              {ready.data ? (
                <>
                  <Kv k="HTTP" v={<Pill tone={ready.data.status === 200 ? "ok" : "bad"}>{ready.data.status}</Pill>} />
                  <pre className="text-[11px]">{JSON.stringify(ready.data.body, null, 2)}</pre>
                </>
              ) : (
                <span className="text-xs text-muted-foreground">not reachable through this origin</span>
              )}
            </Panel>
            <Panel title="Market hub">
              <Flat obj={d.market_hub} />
            </Panel>
            <Panel title="Trading & instruments">
              <Flat obj={d.trading} />
              <Flat obj={d.instruments} skip={["version"]} />
              {d.instrument_sync_error ? <div className="text-xs text-down">{d.instrument_sync_error}</div> : null}
            </Panel>
          </div>
          <Panel title="Rate limiter (per client code & category)" bodyClassName="p-0">
            <div className="overflow-auto">
              <table className="w-full text-xs">
                <thead className="bg-muted/60 text-[11px] text-muted-foreground">
                  <tr>
                    {["Client", "Category", "Limit /s /min /h", "Used 1s", "Used 1m", "Used 1h", "Calls", "Waited", "Total wait", "Local rejects", "Broker rejects", "Frozen"].map((h) => (
                      <th key={h} className="px-2 py-1.5 text-left font-medium whitespace-nowrap">
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {d.rate_limits.length === 0 ? (
                    <tr>
                      <td colSpan={12} className="p-4 text-center text-muted-foreground">
                        No SmartAPI calls made yet.
                      </td>
                    </tr>
                  ) : (
                    d.rate_limits.map((r) => (
                      <tr key={r.client_code + r.category} className="border-t border-border">
                        <td className="px-2 py-1">{r.client_code}</td>
                        <td className="px-2 py-1">{r.category}</td>
                        <td className="num px-2 py-1">
                          {r.limits.per_second || "–"} / {r.limits.per_minute || "–"} / {r.limits.per_hour || "–"}
                        </td>
                        <td className="num px-2 py-1">{r.used_last_second}</td>
                        <td className="num px-2 py-1">{r.used_last_minute}</td>
                        <td className="num px-2 py-1">{r.used_last_hour}</td>
                        <td className="num px-2 py-1">{r.calls}</td>
                        <td className="num px-2 py-1">{r.waited_calls}</td>
                        <td className="num px-2 py-1">{fmtNum(r.total_wait_s, 3)}s</td>
                        <td className={cn("num px-2 py-1", r.rejected_local && "text-warn")}>{r.rejected_local}</td>
                        <td className={cn("num px-2 py-1", r.rejected_remote && "text-down")}>{r.rejected_remote}</td>
                        <td className="num px-2 py-1">{r.frozen_for_s ? `${r.frozen_for_s}s` : "—"}</td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </Panel>
          <Panel title="Recent SmartAPI calls (newest first)" bodyClassName="p-0">
            <div className="max-h-96 overflow-auto">
              <table className="w-full text-xs">
                <thead className="sticky top-0 bg-muted/90 text-[11px] text-muted-foreground">
                  <tr>
                    {["Time", "Method", "Route", "HTTP", "OK", "Latency", "Rate wait", "Attempt", "Error code", "Error"].map((h) => (
                      <th key={h} className="px-2 py-1.5 text-left font-medium">
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {d.recent_api_calls.length === 0 ? (
                    <tr>
                      <td colSpan={10} className="p-4 text-center text-muted-foreground">
                        No calls yet.
                      </td>
                    </tr>
                  ) : (
                    d.recent_api_calls.map((c, i) => (
                      <tr key={`${c.ts}-${i}`} className="border-t border-border">
                        <td className="px-2 py-1 whitespace-nowrap">{fmtDateTimeIST(c.ts * 1000)}</td>
                        <td className="px-2 py-1">{c.method}</td>
                        <td className="px-2 py-1">{c.route}</td>
                        <td className="num px-2 py-1">{c.http_status ?? "—"}</td>
                        <td className="px-2 py-1">{c.ok ? <Pill tone="ok">ok</Pill> : <Pill tone="bad">fail</Pill>}</td>
                        <td className="num px-2 py-1">{fmtNum(c.latency_ms, 0)} ms</td>
                        <td className="num px-2 py-1">{fmtNum(c.rate_wait_ms, 0)} ms</td>
                        <td className="num px-2 py-1">{c.attempt}</td>
                        <td className="px-2 py-1">{c.error_code ?? ""}</td>
                        <td className="px-2 py-1 text-down">{c.error ?? ""}</td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </Panel>
          <Panel title="Audit log" bodyClassName="p-0">
            {audit.error ? <div className="p-3"><ErrorPanel error={audit.error} /></div> : null}
            <div className="max-h-80 overflow-auto">
              <table className="w-full text-xs">
                <thead className="sticky top-0 bg-muted/90 text-[11px] text-muted-foreground">
                  <tr>
                    {["Time", "Actor", "Action", "Outcome", "Details"].map((h) => (
                      <th key={h} className="px-2 py-1.5 text-left font-medium">
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {(audit.data ?? []).map((a) => (
                    <tr key={a.id} className="border-t border-border">
                      <td className="px-2 py-1 whitespace-nowrap">{fmtDateTimeIST(a.ts)}</td>
                      <td className="px-2 py-1">{a.actor}</td>
                      <td className="px-2 py-1">{a.action}</td>
                      <td className="px-2 py-1">
                        <Pill tone={a.outcome === "success" ? "ok" : a.outcome === "blocked" ? "warn" : "bad"}>{a.outcome}</Pill>
                      </td>
                      <td className="px-2 py-1 text-[11px] break-all text-muted-foreground">{a.details ? JSON.stringify(a.details) : ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>
        </>
      )}
    </>
  );
}
