"use client";

import Link from "next/link";
import { AlertTriangleIcon, Loader2Icon, PlugZapIcon, RefreshCwIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import { fmtDateTimeIST } from "@/lib/format";
import { useBrokerStatus } from "@/lib/queries";
import { cn } from "@/lib/utils";
import { BrokerStateBadge } from "./status";

export function PageHeader({
  title,
  subtitle,
  actions,
}: {
  title: string;
  subtitle?: React.ReactNode;
  actions?: React.ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-2 border-b border-border pb-2">
      <div>
        <h1 className="text-base font-semibold tracking-tight">{title}</h1>
        {subtitle ? <div className="text-xs text-muted-foreground">{subtitle}</div> : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  );
}

export function Panel({
  title,
  right,
  children,
  className,
  bodyClassName,
}: {
  title?: React.ReactNode;
  right?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
  bodyClassName?: string;
}) {
  return (
    <section className={cn("rounded-md border border-border bg-card", className)}>
      {title || right ? (
        <header className="flex items-center justify-between gap-2 border-b border-border px-3 py-1.5">
          <h2 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">{title}</h2>
          <div className="flex items-center gap-2">{right}</div>
        </header>
      ) : null}
      <div className={cn("p-3", bodyClassName)}>{children}</div>
    </section>
  );
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 py-4 text-xs text-muted-foreground">
      <Loader2Icon className="size-3.5 animate-spin" /> {label}
    </div>
  );
}

/** Shows backend/broker errors verbatim (error class, message, code). Never a generic success. */
export function ErrorPanel({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  if (!error) return null;
  const api = error instanceof ApiError ? error : null;
  const notConnected = api?.status === 409;
  return (
    <div
      role="alert"
      className={cn(
        "flex flex-col gap-1 rounded-md border px-3 py-2 text-xs",
        notConnected ? "border-warn/40 bg-warn/5" : "border-down/40 bg-down/5",
      )}
    >
      <div className="flex items-center gap-2 font-semibold">
        {notConnected ? <PlugZapIcon className="size-3.5 text-warn" /> : <AlertTriangleIcon className="size-3.5 text-down" />}
        <span>{api ? api.kind : "Error"}</span>
        {api?.status ? <span className="font-normal text-muted-foreground">HTTP {api.status}</span> : null}
        {api?.body.broker_state ? <BrokerStateBadge state={api.body.broker_state} /> : null}
      </div>
      <div className="text-foreground/90">{(error as Error).message}</div>
      {api?.body.code_description ? <div className="text-muted-foreground">{api.body.code_description}</div> : null}
      <div className="flex gap-2 pt-1">
        {notConnected ? (
          <Button size="xs" variant="outline" nativeButton={false} render={<Link href="/broker" />}>
            Broker connection
          </Button>
        ) : null}
        {onRetry ? (
          <Button size="xs" variant="outline" onClick={onRetry}>
            <RefreshCwIcon /> Retry
          </Button>
        ) : null}
      </div>
    </div>
  );
}

/** Notice shown on broker-backed pages when the broker session is not authenticated. */
export function BrokerNotice() {
  const { data } = useBrokerStatus();
  if (!data || data.state === "AUTHENTICATED") return null;
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-md border border-warn/40 bg-warn/5 px-3 py-2 text-xs">
      <PlugZapIcon className="size-3.5 text-warn" />
      <span>Broker session is not authenticated. Broker data on this page is unavailable.</span>
      <BrokerStateBadge state={data.state} />
      <Button size="xs" variant="outline" nativeButton={false} render={<Link href="/broker" />}>
        Connect broker
      </Button>
    </div>
  );
}

export function useBrokerReady(): boolean {
  const { data } = useBrokerStatus();
  return data?.state === "AUTHENTICATED";
}

export function FetchedAt({ ms, cached, source }: { ms?: number; cached?: boolean; source?: string }) {
  if (!ms) return null;
  return (
    <span className="text-[11px] text-muted-foreground">
      {source ? `${source} · ` : ""}fetched {fmtDateTimeIST(ms)}
      {cached ? " (server cache)" : ""}
    </span>
  );
}

export function Kv({ k, v, className }: { k: React.ReactNode; v: React.ReactNode; className?: string }) {
  return (
    <div className={cn("flex items-baseline justify-between gap-3 py-0.5 text-xs", className)}>
      <span className="text-muted-foreground">{k}</span>
      <span className="num text-right">{v}</span>
    </div>
  );
}
