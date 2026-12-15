"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { ErrorPanel, Kv, Loading, PageHeader, Panel } from "@/components/terminal/panels";
import { Pill } from "@/components/terminal/status";
import { get, post } from "@/lib/api";
import { display, fmtDateTimeIST, fmtInt } from "@/lib/format";
import { qk, useTradingStatus } from "@/lib/queries";

interface VersionInfo {
  id: number;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  sha256: string | null;
  record_count: number;
  rejected_count: number;
  inserted_count: number;
  updated_count: number;
  deactivated_count: number;
  error?: string | null;
}

interface InstrumentStatus {
  version: VersionInfo | null;
  active_instruments: number;
  history: VersionInfo[];
  last_sync_error: string | null;
  rejection_samples: unknown[];
}

interface Diagnostics {
  config: Record<string, unknown>;
}

export function SettingsView() {
  const qc = useQueryClient();
  const trading = useTradingStatus();
  const inst = useQuery({ queryKey: qk.instruments, queryFn: () => get<InstrumentStatus>("/api/instruments/status") });
  const diag = useQuery({ queryKey: qk.diagnostics, queryFn: () => get<Diagnostics>("/api/diagnostics") });
  const refresh = useMutation({
    mutationFn: (force: boolean) => post<Record<string, unknown>>(`/api/instruments/refresh?force=${force}`),
    onSuccess: (r) => {
      toast.success(`Instrument master sync: ${String(r.status ?? "done")}`);
      void qc.invalidateQueries({ queryKey: qk.instruments });
      void qc.invalidateQueries({ queryKey: qk.dashboard });
    },
  });

  return (
    <>
      <PageHeader title="Settings" subtitle="Server-side configuration is controlled by environment variables and shown read-only here." />
      <div className="grid gap-3 lg:grid-cols-2">
        <Panel title="Trading safety">
          {trading.error ? <ErrorPanel error={trading.error} /> : null}
          {trading.data ? (
            <>
              <Kv k="LIVE_TRADING_ENABLED" v={String(trading.data.live_trading_enabled)} />
              <Kv k="TRADING_MODE" v={trading.data.trading_mode} />
              <Kv
                k="Order routing"
                v={trading.data.order_routing_allowed ? <Pill tone="bad">enabled</Pill> : <Pill tone="muted">disabled</Pill>}
              />
              <p className="pt-2 text-xs text-muted-foreground">
                {trading.data.note} These flags can only be changed on the server (environment variables) and require a
                restart; they cannot be changed from the browser. This terminal contains no strategies, signals or automated
                order placement.
              </p>
            </>
          ) : (
            <Loading />
          )}
        </Panel>
        <Panel title="Server configuration (no secrets)">
          {diag.error ? <ErrorPanel error={diag.error} /> : null}
          {diag.data ? Object.entries(diag.data.config).map(([k, v]) => <Kv key={k} k={k} v={display(v)} />) : <Loading />}
        </Panel>
      </div>
      <Panel
        title="Instrument master"
        right={
          <>
            <Button size="xs" variant="outline" disabled={refresh.isPending} onClick={() => refresh.mutate(false)}>
              {refresh.isPending ? "Syncing…" : "Sync now"}
            </Button>
            <Button size="xs" variant="outline" disabled={refresh.isPending} onClick={() => refresh.mutate(true)}>
              Force re-import
            </Button>
          </>
        }
      >
        {refresh.error ? <ErrorPanel error={refresh.error} /> : null}
        {inst.error ? <ErrorPanel error={inst.error} /> : null}
        {inst.data ? (
          <>
            <div className="grid gap-x-6 sm:grid-cols-2 lg:grid-cols-4">
              <Kv k="Active instruments" v={fmtInt(inst.data.active_instruments)} />
              <Kv k="Last status" v={inst.data.version?.status ?? "never synced"} />
              <Kv k="Finished" v={fmtDateTimeIST(inst.data.version?.finished_at)} />
              <Kv k="Rejected records" v={fmtInt(inst.data.version?.rejected_count)} />
            </div>
            {inst.data.last_sync_error ? <div className="pt-2 text-xs text-down">Last sync error: {inst.data.last_sync_error}</div> : null}
            <div className="overflow-auto pt-3">
              <table className="w-full text-xs">
                <thead className="text-[11px] text-muted-foreground">
                  <tr>
                    {["#", "Started", "Finished", "Status", "Records", "Rejected", "Inserted", "Updated", "Deactivated", "SHA-256"].map((h) => (
                      <th key={h} className="px-2 py-1 text-left font-medium">
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {inst.data.history.map((v) => (
                    <tr key={v.id} className="border-t border-border">
                      <td className="px-2 py-1">{v.id}</td>
                      <td className="px-2 py-1 whitespace-nowrap">{fmtDateTimeIST(v.started_at)}</td>
                      <td className="px-2 py-1 whitespace-nowrap">{fmtDateTimeIST(v.finished_at)}</td>
                      <td className="px-2 py-1">
                        <Pill tone={v.status === "SUCCESS" ? "ok" : v.status === "FAILED" ? "bad" : "muted"}>{v.status}</Pill>
                      </td>
                      <td className="num px-2 py-1">{fmtInt(v.record_count)}</td>
                      <td className="num px-2 py-1">{fmtInt(v.rejected_count)}</td>
                      <td className="num px-2 py-1">{fmtInt(v.inserted_count)}</td>
                      <td className="num px-2 py-1">{fmtInt(v.updated_count)}</td>
                      <td className="num px-2 py-1">{fmtInt(v.deactivated_count)}</td>
                      <td className="px-2 py-1 font-mono text-[10px] text-muted-foreground">{v.sha256?.slice(0, 16) ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {inst.data.rejection_samples.length ? (
              <details className="pt-2 text-xs">
                <summary className="cursor-pointer text-muted-foreground">Rejected record samples ({inst.data.rejection_samples.length})</summary>
                <pre className="max-h-64 overflow-auto pt-1 text-[11px] whitespace-pre-wrap">{JSON.stringify(inst.data.rejection_samples, null, 2)}</pre>
              </details>
            ) : null}
          </>
        ) : (
          <Loading />
        )}
      </Panel>
    </>
  );
}
