"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { RefreshCwIcon, ShieldOffIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { asRows, BrokerTable, type Column } from "@/components/terminal/broker-table";
import { InstrumentSearch } from "@/components/terminal/instrument-search";
import { BrokerNotice, ErrorPanel, FetchedAt, Kv, Loading, PageHeader, Panel, useBrokerReady } from "@/components/terminal/panels";
import { Pill } from "@/components/terminal/status";
import { get, newIdempotencyKey, post } from "@/lib/api";
import { display, fmtDateTimeIST, fmtNum } from "@/lib/format";
import { qk, useAccount, useTradingStatus } from "@/lib/queries";
import type { AccountResponse, BrokerRow, Instrument, LocalOrder } from "@/lib/types";
import { cn } from "@/lib/utils";

const ORDER_TYPES = ["MARKET", "LIMIT", "STOPLOSS_LIMIT", "STOPLOSS_MARKET"] as const;
const PRODUCT_TYPES = ["CARRYFORWARD", "INTRADAY", "DELIVERY", "MARGIN"] as const;
const OPEN_STATUSES = new Set(["open", "open pending", "trigger pending", "modify pending", "validation pending", "put order req received"]);

const ORDER_COLS: Column[] = [
  { key: "updatetime", label: "Updated" },
  { key: "tradingsymbol", label: "Symbol" },
  { key: "exchange", label: "Exch" },
  {
    key: "transactiontype",
    label: "Side",
    render: (r) => <span className={cn(r.transactiontype === "BUY" ? "text-up" : r.transactiontype === "SELL" ? "text-down" : "")}>{display(r.transactiontype)}</span>,
  },
  { key: "ordertype", label: "Type" },
  { key: "producttype", label: "Product" },
  { key: "quantity", label: "Qty", numeric: true },
  { key: "filledshares", label: "Filled", numeric: true },
  { key: "unfilledshares", label: "Unfilled", numeric: true },
  { key: "price", label: "Price", numeric: true },
  { key: "triggerprice", label: "Trigger", numeric: true },
  { key: "averageprice", label: "Avg fill", numeric: true },
  {
    key: "status",
    label: "Status (broker)",
    render: (r) => <StatusPill status={String(r.orderstatus ?? r.status ?? "")} />,
  },
  { key: "text", label: "Broker message" },
  { key: "orderid", label: "Order ID" },
  { key: "ordertag", label: "Tag" },
];

function StatusPill({ status }: { status: string }) {
  const s = status.toLowerCase();
  const tone = s === "complete" ? "ok" : s === "rejected" ? "bad" : s === "cancelled" ? "muted" : s ? "warn" : "muted";
  return <Pill tone={tone}>{status || "—"}</Pill>;
}

export function OrdersView() {
  const ready = useBrokerReady();
  const trading = useTradingStatus();
  const allowed = trading.data?.order_routing_allowed === true;
  const orders = useAccount("orders", { enabled: ready, intervalMs: 10_000 });
  const qc = useQueryClient();
  const refresh = useMutation({
    mutationFn: () => get<AccountResponse>("/api/account/orders?force=true"),
    onSuccess: (d) => qc.setQueryData(qk.account("orders"), d),
  });
  const [modifying, setModifying] = useState<BrokerRow | null>(null);
  const [cancelling, setCancelling] = useState<BrokerRow | null>(null);

  return (
    <>
      <PageHeader
        title="Order Book"
        subtitle="SmartAPI getOrderBook. Order status is always the broker-reported value; it is never assumed."
        actions={
          <>
            <FetchedAt ms={orders.data?.fetched_at_ms} cached={orders.data?.cached} source={orders.data?.source} />
            <Button size="sm" variant="outline" disabled={!ready || refresh.isPending} onClick={() => refresh.mutate()}>
              <RefreshCwIcon /> Refresh
            </Button>
          </>
        }
      />
      <BrokerNotice />
      <TradingPanel />
      {allowed ? <OrderTicket /> : null}
      {refresh.error ? <ErrorPanel error={refresh.error} /> : null}
      {orders.error ? <ErrorPanel error={orders.error} onRetry={() => orders.refetch()} /> : null}
      {ready && orders.isPending ? <Loading /> : null}
      {orders.data ? (
        <BrokerTable
          rows={asRows(orders.data.data)}
          columns={ORDER_COLS}
          filterKeys={["tradingsymbol", "orderid", "status"]}
          empty="No orders today."
          rowKey={(r, i) => String(r.orderid ?? i)}
          actions={
            allowed
              ? (r) =>
                  OPEN_STATUSES.has(String(r.status ?? "").toLowerCase()) ? (
                    <span className="flex gap-1">
                      <Button size="xs" variant="outline" onClick={() => setModifying(r)}>
                        Modify
                      </Button>
                      <Button size="xs" variant="destructive" onClick={() => setCancelling(r)}>
                        Cancel
                      </Button>
                    </span>
                  ) : null
              : undefined
          }
        />
      ) : null}
      <LocalOrders />
      {allowed && modifying ? <ModifyDialog order={modifying} onClose={() => setModifying(null)} /> : null}
      {allowed && cancelling ? <CancelDialog order={cancelling} onClose={() => setCancelling(null)} /> : null}
    </>
  );
}

function TradingPanel() {
  const trading = useTradingStatus();
  if (trading.error) return <ErrorPanel error={trading.error} />;
  if (!trading.data) return null;
  if (trading.data.order_routing_allowed) {
    return (
      <div className="rounded-md border border-down/50 bg-down/10 px-3 py-2 text-xs">
        <b>LIVE ORDER ROUTING IS ENABLED</b> by server configuration (LIVE_TRADING_ENABLED=true, TRADING_MODE=LIVE). Orders are
        placed only when you submit and confirm them manually below.
      </div>
    );
  }
  return (
    <div className="flex items-start gap-2 rounded-md border border-border bg-muted/30 px-3 py-2 text-xs">
      <ShieldOffIcon className="mt-0.5 size-4 text-muted-foreground" />
      <div>
        <div className="font-semibold">Order routing is disabled</div>
        <div className="text-muted-foreground">
          LIVE_TRADING_ENABLED={String(trading.data.live_trading_enabled)}, TRADING_MODE={trading.data.trading_mode}. Order entry, modify
          and cancel are hidden. {trading.data.note} Any order request reaching the backend is recorded as BLOCKED.
        </div>
      </div>
    </div>
  );
}

/** Manual order entry. Rendered only when the server allows live order routing. */
function OrderTicket() {
  const qc = useQueryClient();
  const [inst, setInst] = useState<Instrument | null>(null);
  const [side, setSide] = useState<"BUY" | "SELL">("BUY");
  const [ordertype, setOrdertype] = useState<(typeof ORDER_TYPES)[number]>("LIMIT");
  const [producttype, setProducttype] = useState<(typeof PRODUCT_TYPES)[number]>("CARRYFORWARD");
  const [duration, setDuration] = useState<"DAY" | "IOC">("DAY");
  const [lots, setLots] = useState("1");
  const [price, setPrice] = useState("");
  const [trigger, setTrigger] = useState("");
  const [confirmKey, setConfirmKey] = useState<string | null>(null);

  const qty = inst ? Number(lots) * inst.lot_size : 0;
  const body = inst
    ? {
        variety: ordertype.startsWith("STOPLOSS") ? "STOPLOSS" : "NORMAL",
        tradingsymbol: inst.symbol,
        symboltoken: inst.token,
        exchange: inst.exch_seg,
        transactiontype: side,
        ordertype,
        producttype,
        duration,
        quantity: qty,
        price: ordertype === "LIMIT" || ordertype === "STOPLOSS_LIMIT" ? price || "0" : "0",
        triggerprice: ordertype.startsWith("STOPLOSS") ? trigger || "0" : "0",
      }
    : null;

  const validate = useMutation({ mutationFn: () => post<{ valid: boolean; instrument: Record<string, unknown> }>("/api/orders/validate", body) });
  const place = useMutation({
    mutationFn: (key: string) => post<LocalOrder & { duplicate_request?: boolean }>("/api/orders/place", body, { "Idempotency-Key": key }),
    onSuccess: (r) => {
      setConfirmKey(null);
      toast.message(`Order ${r.local_state}${r.broker_order_id ? ` · broker id ${r.broker_order_id}` : ""}${r.broker_status ? ` · ${r.broker_status}` : ""}`);
      void qc.invalidateQueries({ queryKey: qk.localOrders });
      void qc.invalidateQueries({ queryKey: qk.account("orders") });
    },
  });

  const field = "h-8 rounded-md border border-input bg-background px-2 text-xs";
  return (
    <Panel title="Order ticket (manual)">
      <div className="flex flex-wrap items-end gap-2 text-xs">
        <InstrumentSearch onSelect={(i) => { setInst(i); validate.reset(); }} defaultExchange="NFO" placeholder="Instrument…" />
        <select aria-label="Side" value={side} onChange={(e) => setSide(e.target.value as "BUY" | "SELL")} className={field}>
          <option>BUY</option>
          <option>SELL</option>
        </select>
        <select aria-label="Order type" value={ordertype} onChange={(e) => setOrdertype(e.target.value as (typeof ORDER_TYPES)[number])} className={field}>
          {ORDER_TYPES.map((o) => <option key={o}>{o}</option>)}
        </select>
        <select aria-label="Product" value={producttype} onChange={(e) => setProducttype(e.target.value as (typeof PRODUCT_TYPES)[number])} className={field}>
          {PRODUCT_TYPES.map((o) => <option key={o}>{o}</option>)}
        </select>
        <select aria-label="Validity" value={duration} onChange={(e) => setDuration(e.target.value as "DAY" | "IOC")} className={field}>
          <option>DAY</option>
          <option>IOC</option>
        </select>
        <label className="flex flex-col text-[11px] text-muted-foreground">
          Lots
          <input value={lots} onChange={(e) => setLots(e.target.value.replace(/\D/g, ""))} className={cn(field, "w-16 text-foreground")} />
        </label>
        {ordertype === "LIMIT" || ordertype === "STOPLOSS_LIMIT" ? (
          <label className="flex flex-col text-[11px] text-muted-foreground">
            Price
            <input value={price} onChange={(e) => setPrice(e.target.value.replace(/[^\d.]/g, ""))} className={cn(field, "w-24 text-foreground")} />
          </label>
        ) : null}
        {ordertype.startsWith("STOPLOSS") ? (
          <label className="flex flex-col text-[11px] text-muted-foreground">
            Trigger
            <input value={trigger} onChange={(e) => setTrigger(e.target.value.replace(/[^\d.]/g, ""))} className={cn(field, "w-24 text-foreground")} />
          </label>
        ) : null}
        <Button size="sm" variant="outline" disabled={!body || validate.isPending} onClick={() => validate.mutate()}>
          Validate
        </Button>
        <Button size="sm" disabled={!body || !qty} onClick={() => { place.reset(); setConfirmKey(newIdempotencyKey()); }}>
          Review & place
        </Button>
      </div>
      {inst ? (
        <div className="pt-2 text-[11px] text-muted-foreground">
          {inst.symbol} · lot {inst.lot_size} (master) · tick {inst.tick_size ?? "—"} · freeze qty {inst.freeze_qty ?? "—"} · quantity {fmtNum(qty)}
        </div>
      ) : null}
      {validate.error ? <div className="pt-2"><ErrorPanel error={validate.error} /></div> : null}
      {validate.data ? <div className="pt-2 text-xs text-up">Local validation passed (lot, tick and freeze checks against the master). Not sent to broker.</div> : null}

      <Dialog open={confirmKey !== null} onOpenChange={(o) => !o && !place.isPending && setConfirmKey(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Confirm live order</DialogTitle>
            <DialogDescription>This sends a real order to Angel One. Review every field.</DialogDescription>
          </DialogHeader>
          {body ? (
            <div className="text-xs">
              {Object.entries(body).map(([k, v]) => (
                <Kv key={k} k={k} v={String(v)} />
              ))}
              <Kv k="Idempotency key" v={confirmKey} />
            </div>
          ) : null}
          {place.error ? <ErrorPanel error={place.error} /> : null}
          <DialogFooter>
            <Button variant="outline" disabled={place.isPending} onClick={() => setConfirmKey(null)}>
              Back
            </Button>
            <Button variant={side === "SELL" ? "destructive" : "default"} disabled={place.isPending || !confirmKey} onClick={() => confirmKey && place.mutate(confirmKey)}>
              {place.isPending ? "Submitting…" : `Place ${side}`}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Panel>
  );
}

function ModifyDialog({ order, onClose }: { order: BrokerRow; onClose: () => void }) {
  const qc = useQueryClient();
  const [key] = useState(newIdempotencyKey);
  const [qty, setQty] = useState(String(order.quantity ?? ""));
  const [price, setPrice] = useState(String(order.price ?? ""));
  const [trigger, setTrigger] = useState(String(order.triggerprice ?? "0"));
  const [ordertype, setOrdertype] = useState(String(order.ordertype ?? "LIMIT"));
  const m = useMutation({
    mutationFn: () =>
      post<LocalOrder>(
        "/api/orders/modify",
        {
          variety: order.variety ?? "NORMAL",
          orderid: order.orderid,
          tradingsymbol: order.tradingsymbol,
          symboltoken: order.symboltoken,
          exchange: order.exchange,
          ordertype,
          producttype: order.producttype,
          duration: order.duration ?? "DAY",
          quantity: Number(qty),
          price: price || "0",
          triggerprice: trigger || "0",
        },
        { "Idempotency-Key": key },
      ),
    onSuccess: (r) => {
      toast.message(`Modify ${r.local_state}${r.broker_status ? ` · ${r.broker_status}` : ""}`);
      void qc.invalidateQueries({ queryKey: qk.account("orders") });
      void qc.invalidateQueries({ queryKey: qk.localOrders });
      onClose();
    },
  });
  const field = "h-8 w-full rounded-md border border-input bg-background px-2 text-xs";
  return (
    <Dialog open onOpenChange={(o) => !o && !m.isPending && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Modify order {String(order.orderid)}</DialogTitle>
          <DialogDescription>{String(order.tradingsymbol)} · {String(order.transactiontype)}</DialogDescription>
        </DialogHeader>
        <div className="grid grid-cols-2 gap-2 text-xs">
          <label className="flex flex-col gap-1">Order type
            <select value={ordertype} onChange={(e) => setOrdertype(e.target.value)} className={field}>
              {ORDER_TYPES.map((o) => <option key={o}>{o}</option>)}
            </select>
          </label>
          <label className="flex flex-col gap-1">Quantity
            <input value={qty} onChange={(e) => setQty(e.target.value.replace(/\D/g, ""))} className={field} />
          </label>
          <label className="flex flex-col gap-1">Price
            <input value={price} onChange={(e) => setPrice(e.target.value.replace(/[^\d.]/g, ""))} className={field} />
          </label>
          <label className="flex flex-col gap-1">Trigger
            <input value={trigger} onChange={(e) => setTrigger(e.target.value.replace(/[^\d.]/g, ""))} className={field} />
          </label>
        </div>
        {m.error ? <ErrorPanel error={m.error} /> : null}
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={m.isPending}>Close</Button>
          <Button onClick={() => m.mutate()} disabled={m.isPending || !qty}>{m.isPending ? "Submitting…" : "Submit modification"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function CancelDialog({ order, onClose }: { order: BrokerRow; onClose: () => void }) {
  const qc = useQueryClient();
  const [key] = useState(newIdempotencyKey);
  const m = useMutation({
    mutationFn: () => post<LocalOrder>("/api/orders/cancel", { variety: order.variety ?? "NORMAL", orderid: order.orderid }, { "Idempotency-Key": key }),
    onSuccess: (r) => {
      toast.message(`Cancel ${r.local_state}${r.broker_status ? ` · ${r.broker_status}` : ""}`);
      void qc.invalidateQueries({ queryKey: qk.account("orders") });
      void qc.invalidateQueries({ queryKey: qk.localOrders });
      onClose();
    },
  });
  return (
    <Dialog open onOpenChange={(o) => !o && !m.isPending && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Cancel order {String(order.orderid)}?</DialogTitle>
          <DialogDescription>{String(order.tradingsymbol)} · {String(order.transactiontype)} {String(order.quantity)} @ {String(order.price)}</DialogDescription>
        </DialogHeader>
        {m.error ? <ErrorPanel error={m.error} /> : null}
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={m.isPending}>Keep order</Button>
          <Button variant="destructive" onClick={() => m.mutate()} disabled={m.isPending}>{m.isPending ? "Cancelling…" : "Cancel order"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Order intents recorded by this application (idempotency + broker status synchronisation). */
function LocalOrders() {
  const qc = useQueryClient();
  const local = useQuery({ queryKey: qk.localOrders, queryFn: () => get<LocalOrder[]>("/api/orders/local"), refetchInterval: 15_000 });
  const sync = useMutation({
    mutationFn: (id: number) => post<LocalOrder>(`/api/orders/local/${id}/sync`),
    onSuccess: () => qc.invalidateQueries({ queryKey: qk.localOrders }),
    onError: (e) => toast.error((e as Error).message),
  });
  return (
    <Panel title="Order requests from this terminal" right={<span className="text-[11px] text-muted-foreground">local audit + broker sync</span>} bodyClassName="p-0">
      {local.error ? <div className="p-3"><ErrorPanel error={local.error} /></div> : null}
      <div className="overflow-auto">
        <table className="w-full text-xs">
          <thead className="bg-muted/60 text-[11px] text-muted-foreground">
            <tr>
              {["Created", "Action", "Symbol", "Local state", "Broker order", "Broker status", "Filled", "Avg", "Last sync", "Error", ""].map((h) => (
                <th key={h} className="px-2 py-1.5 text-left font-medium whitespace-nowrap">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {(local.data ?? []).length === 0 ? (
              <tr><td colSpan={11} className="p-4 text-center text-muted-foreground">No order requests recorded.</td></tr>
            ) : (
              local.data!.map((o) => (
                <tr key={o.id} className="border-t border-border">
                  <td className="px-2 py-1 whitespace-nowrap">{fmtDateTimeIST(o.created_at)}</td>
                  <td className="px-2 py-1">{o.action}</td>
                  <td className="px-2 py-1">{display(o.request.tradingsymbol ?? o.request.orderid)}</td>
                  <td className="px-2 py-1"><Pill tone={o.local_state === "BLOCKED" || o.local_state === "SUBMIT_FAILED" ? "bad" : o.local_state === "SUBMIT_UNCERTAIN" ? "warn" : "info"}>{o.local_state}</Pill></td>
                  <td className="px-2 py-1">{o.broker_order_id ?? "—"}</td>
                  <td className="px-2 py-1"><StatusPill status={o.broker_status ?? ""} /> {o.broker_status_text ? <span className="text-muted-foreground">{o.broker_status_text}</span> : null}</td>
                  <td className="num px-2 py-1">{o.filled_qty ?? "—"}</td>
                  <td className="num px-2 py-1">{fmtNum(o.average_price)}</td>
                  <td className="px-2 py-1 whitespace-nowrap">{fmtDateTimeIST(o.last_synced_at)}</td>
                  <td className="px-2 py-1 text-down">{o.error ?? ""}</td>
                  <td className="px-2 py-1">
                    {o.local_state !== "BLOCKED" && !o.status_is_final ? (
                      <Button size="xs" variant="outline" disabled={sync.isPending} onClick={() => sync.mutate(o.id)}>Sync</Button>
                    ) : null}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}
