"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  ActivityIcon,
  CheckCircle2Icon,
  CircleDashedIcon,
  KeyRoundIcon,
  PlugZapIcon,
  RadioIcon,
  ReceiptTextIcon,
  ShieldCheckIcon,
  XCircleIcon,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ErrorPanel, Kv, Loading, PageHeader, Panel } from "@/components/terminal/panels";
import { BrokerStateBadge, FeedStateBadge, Pill, type Tone } from "@/components/terminal/status";
import { api, get, post } from "@/lib/api";
import { display, fmtAge, fmtDateTimeIST } from "@/lib/format";
import { qk } from "@/lib/queries";
import type { AngelCredentials, AngelProfile, AngelStatus, FeedStatus, TestConnectionResult } from "@/lib/types";
import { cn } from "@/lib/utils";

const BASE = "/api/broker/angelone";
const STATUS_KEY = ["angelone", "status"] as const;
const CREDS_KEY = ["angelone", "credentials"] as const;

const AUTH_HELP: Record<string, string> = {
  DISCONNECTED: "No broker session. Save your credentials, then Connect.",
  CONNECTING: "Logging in to Angel One…",
  AUTHENTICATED: "Login accepted, API key and profile verified. Angel One ends every session at 12 midnight IST.",
  AUTH_FAILED: "Angel One rejected the login. Check the API key, client code, PIN and TOTP secret.",
  TOKEN_EXPIRED: "The access token was rejected; it is being renewed with the refresh token.",
  REAUTH_REQUIRED: "The session ended (midnight, refresh failure or changed credentials). Connect to log in again.",
  API_UNAVAILABLE: "A saved session exists but Angel One could not be reached to verify it.",
};

export function BrokerView() {
  const qc = useQueryClient();
  const status = useQuery({ queryKey: STATUS_KEY, queryFn: () => get<AngelStatus>(`${BASE}/status`), refetchInterval: 3_000 });
  const creds = useQuery({ queryKey: CREDS_KEY, queryFn: () => get<AngelCredentials>(`${BASE}/credentials`) });
  const [test, setTest] = useState<TestConnectionResult | null>(null);
  const [profile, setProfile] = useState<AngelProfile | null>(null);

  const afterStatus = (s: AngelStatus) => {
    qc.setQueryData(STATUS_KEY, s);
    void qc.invalidateQueries({ queryKey: qk.broker });
    void qc.invalidateQueries({ queryKey: qk.dashboard });
  };

  const connect = useMutation({
    mutationFn: () => post<AngelStatus>(`${BASE}/connect`),
    onSuccess: (s) => {
      afterStatus(s);
      toast.success("Logged in to Angel One");
    },
    onSettled: () => qc.invalidateQueries({ queryKey: STATUS_KEY }),
  });
  const reconnect = useMutation({
    mutationFn: () => post<AngelStatus>(`${BASE}/reconnect`),
    onSuccess: (s) => {
      afterStatus(s);
      toast.success("Reconnected");
    },
    onSettled: () => qc.invalidateQueries({ queryKey: STATUS_KEY }),
  });
  const disconnect = useMutation({
    mutationFn: () => post<AngelStatus>(`${BASE}/disconnect`),
    onSuccess: (s) => {
      afterStatus(s);
      setProfile(null);
      toast.success("Disconnected from Angel One");
    },
  });
  const testConn = useMutation({
    mutationFn: () => post<TestConnectionResult>(`${BASE}/test-connection`),
    onMutate: () => setTest(null),
    onSuccess: (r) => {
      setTest(r);
      afterStatus(r.status);
    },
    onSettled: () => qc.invalidateQueries({ queryKey: STATUS_KEY }),
  });
  const fetchProfile = useMutation({ mutationFn: () => get<AngelProfile>(`${BASE}/profile`), onSuccess: setProfile });

  const busy = connect.isPending || reconnect.isPending || disconnect.isPending || testConn.isPending;
  const s = status.data;
  const actionError = connect.error ?? reconnect.error ?? disconnect.error ?? testConn.error ?? fetchProfile.error;

  return (
    <>
      <PageHeader
        title="Broker Connection"
        subtitle="Credentials are sent only to this application's backend, stored encrypted, and never returned to the browser."
        actions={
          <span className="flex items-center gap-2 rounded-md border border-border bg-card px-2.5 py-1">
            <span className="grid size-6 place-items-center rounded bg-[#1d4ed8] text-[10px] font-bold text-white">A1</span>
            <span className="text-xs leading-tight">
              <span className="block font-semibold">Angel One</span>
              <span className="block text-muted-foreground">SmartAPI</span>
            </span>
          </span>
        }
      />
      {status.error ? <ErrorPanel error={status.error} onRetry={() => status.refetch()} /> : null}
      {!s ? (
        <Loading />
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-3 rounded-md border border-border bg-card px-3 py-2.5">
            <ActivityIcon className="size-4 text-muted-foreground" />
            <span className="text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">Connection</span>
            <BrokerStateBadge state={s.connection_state} />
            <span className="text-xs text-muted-foreground">
              {s.connection_state === "DEGRADED"
                ? s.degraded_reasons.join(" · ")
                : s.connection_state === "CONNECTED"
                  ? "Authenticated, REST API answering, market and order-update feeds live."
                  : s.connection_state === "CONNECTING" && s.authenticated
                    ? "Authenticated; WebSocket feeds are connecting…"
                    : AUTH_HELP[s.state]}
            </span>
          </div>
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
            <StatusTile
              title="Authentication"
              icon={<ShieldCheckIcon className="size-4" />}
              value={<BrokerStateBadge state={s.state} />}
              note={
                s.login_guard.blocked_until
                  ? `Logins blocked until ${fmtDateTimeIST(s.login_guard.blocked_until)} after ${s.login_guard.consecutive_failures} rejected attempts. Re-save the credentials to unblock.`
                  : AUTH_HELP[s.state]
              }
            />
            <StatusTile
              title="REST API"
              icon={<PlugZapIcon className="size-4" />}
              value={
                <Pill tone={s.rest.reachable === null ? "muted" : s.rest.reachable ? "ok" : "bad"}>
                  {s.rest.reachable === null ? "Not checked" : s.rest.reachable ? "Reachable" : "Unreachable"}
                </Pill>
              }
              note={
                s.rest.reachable === false && s.rest.last_failure_at
                  ? `Failing since ${fmtDateTimeIST(s.rest.last_failure_at)}; re-checked every 20 s`
                  : s.rest.last_ok_at
                    ? `Last successful call ${fmtDateTimeIST(s.rest.last_ok_at)}`
                    : "No successful broker call yet"
              }
            />
            <FeedTile title="Market feed (smart-stream)" icon={<RadioIcon className="size-4" />} feed={s.websocket.market_feed}>
              {s.websocket.subscriptions} subscription(s) · index auto-subscribe {s.websocket.auto_index_subscriptions ? "on" : "off"}
            </FeedTile>
            <FeedTile title="Order-update feed" icon={<ReceiptTextIcon className="size-4" />} feed={s.websocket.order_feed} />
          </div>

          <Panel bodyClassName="flex flex-wrap items-center gap-2">
            <Button disabled={busy || !s.credentials_complete} onClick={() => connect.mutate()}>
              {connect.isPending ? "Connecting…" : "Connect"}
            </Button>
            <Button variant="outline" disabled={busy || !s.credentials_complete} onClick={() => testConn.mutate()}>
              {testConn.isPending ? "Testing…" : "Test connection"}
            </Button>
            <Button variant="outline" disabled={busy || !s.credentials_complete} onClick={() => reconnect.mutate()}>
              {reconnect.isPending ? "Reconnecting…" : "Reconnect"}
            </Button>
            <Button variant="outline" disabled={busy || !s.authenticated || fetchProfile.isPending} onClick={() => fetchProfile.mutate()}>
              Fetch profile
            </Button>
            <Button variant="destructive" disabled={busy || s.state === "DISCONNECTED"} onClick={() => disconnect.mutate()}>
              {disconnect.isPending ? "Disconnecting…" : "Disconnect"}
            </Button>
            {!s.credentials_complete ? <span className="text-xs text-warn">Save all four credentials to enable Connect.</span> : null}
          </Panel>
          {actionError ? <ErrorPanel error={actionError} /> : null}
          {test ? <TestResults result={test} /> : null}

          <div className="grid gap-3 lg:grid-cols-2">
            <CredentialsForm creds={creds.data} loading={creds.isPending} disabled={busy} />
            <Panel title="Session">
              <Kv k="Broker" v={s.broker} />
              <Kv k="Connection" v={<BrokerStateBadge state={s.connection_state} />} />
              <Kv k="Authentication" v={<BrokerStateBadge state={s.state} />} />
              <Kv k="Client code" v={s.client_code ?? "—"} />
              <Kv k="User name" v={s.user_name ?? "—"} />
              <Kv k="Authenticated at" v={fmtDateTimeIST(s.authenticated_at)} />
              <Kv k="Session ends" v={fmtDateTimeIST(s.session_expires_at)} />
              <Kv k="Time to session end" v={s.seconds_to_session_expiry != null ? fmtAge(s.seconds_to_session_expiry * 1000) : "—"} />
              <Kv k="Access token expires" v={fmtDateTimeIST(s.jwt_expires_at)} />
              <Kv k="State since" v={fmtDateTimeIST(s.state_changed_at)} />
              <Kv k="Feed reconnects" v={`market ${s.websocket.market_feed.reconnects} · orders ${s.websocket.order_feed.reconnects}`} />
              <Kv
                k="Failed logins"
                v={`${s.login_guard.consecutive_failures} of ${s.login_guard.max_consecutive_failures} before a cooldown`}
              />
              <Kv
                k="API key"
                v={
                  !s.api_key_configured
                    ? "not configured"
                    : s.api_key_verified_at
                      ? `verified by Angel One ${fmtDateTimeIST(s.api_key_verified_at)}`
                      : `saved (${s.api_key_source}), not verified yet`
                }
              />
              {s.last_error ? (
                <div className="mt-2 rounded border border-down/40 bg-down/5 p-2 text-xs">
                  <div className="font-semibold">Last broker error</div>
                  <div>
                    {display(s.last_error.message)}
                    {s.last_error.code ? ` [${display(s.last_error.code)}]` : ""}
                    {s.last_error.http_status ? ` HTTP ${display(s.last_error.http_status)}` : ""}
                  </div>
                  {s.last_error.at ? <div className="text-muted-foreground">{fmtDateTimeIST(String(s.last_error.at))}</div> : null}
                </div>
              ) : null}
              {s.header_warnings.length ? (
                <ul className="list-disc pt-2 pl-4 text-[11px] text-warn">
                  {s.header_warnings.map((w) => (
                    <li key={w}>{w}</li>
                  ))}
                </ul>
              ) : null}
            </Panel>
          </div>
          {profile ? (
            <Panel title="Profile (getProfile)">
              <Kv k="Client code" v={profile.client_code ?? "—"} />
              <Kv k="Name" v={profile.name ?? "—"} />
              <Kv k="Broker id" v={profile.broker_id ?? "—"} />
              <Kv k="Exchanges" v={profile.exchanges.join(", ") || "—"} />
              <Kv k="Products" v={profile.products.join(", ") || "—"} />
              <Kv k="Last login" v={profile.last_login_time || "—"} />
              <Kv k="Fetched" v={fmtDateTimeIST(profile.fetched_at)} />
            </Panel>
          ) : null}
        </>
      )}
    </>
  );
}

function FeedTile({ title, icon, feed, children }: { title: string; icon: React.ReactNode; feed: FeedStatus; children?: React.ReactNode }) {
  const detail =
    feed.state === "CONNECTED"
      ? `Up ${fmtAge((feed.connected_for_s ?? 0) * 1000)} · last message ${feed.last_message_age_s ?? "—"}s ago · pong ${feed.last_pong_age_s ?? "—"}s ago`
      : (feed.last_error ?? (feed.state === "STOPPED" ? "Not running (no authenticated session)" : feed.state));
  return (
    <StatusTile title={title} icon={icon} value={<FeedStateBadge label="" state={feed.state} stale={feed.stale} />} note={detail}>
      {children}
    </StatusTile>
  );
}

function StatusTile({
  title,
  icon,
  value,
  note,
  children,
}: {
  title: string;
  icon: React.ReactNode;
  value: React.ReactNode;
  note?: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="flex flex-col gap-1.5 rounded-md border border-border bg-card p-3">
      <div className="flex items-center gap-1.5 text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">
        {icon}
        {title}
      </div>
      <div>{value}</div>
      {note ? <div className="text-[11px] text-muted-foreground">{note}</div> : null}
      {children ? <div className="text-[11px] text-muted-foreground">{children}</div> : null}
    </div>
  );
}

const STEP_LABEL: Record<string, string> = {
  credentials: "1. Credentials configured",
  authenticate: "2. Authenticate (loginByPassword + TOTP)",
  api_key: "3. Verify API key (getRMS)",
  profile: "4. Fetch user profile",
  session: "5. Validate session",
  feed_token: "6. Feed token",
  websocket: "7. WebSocket V2 handshake + heartbeat",
};

function TestResults({ result }: { result: TestConnectionResult }) {
  const tone = (v: string): Tone => (v === "passed" ? "ok" : v === "failed" ? "bad" : "muted");
  return (
    <Panel
      title="Connection test"
      right={
        <>
          <Pill tone={tone(result.rest)}>REST {result.rest}</Pill>
          <Pill tone={tone(result.websocket)}>WebSocket {result.websocket}</Pill>
        </>
      }
      bodyClassName="p-0"
    >
      <table className="w-full text-xs">
        <tbody>
          {result.steps.map((st) => (
            <tr key={st.name} className="border-t border-border first:border-t-0">
              <td className="w-6 px-3 py-1.5">
                {st.status === "passed" ? (
                  <CheckCircle2Icon className="size-4 text-up" />
                ) : st.status === "failed" ? (
                  <XCircleIcon className="size-4 text-down" />
                ) : (
                  <CircleDashedIcon className="size-4 text-muted-foreground" />
                )}
              </td>
              <td className="px-2 py-1.5 font-medium whitespace-nowrap">{STEP_LABEL[st.name] ?? st.name}</td>
              <td className={cn("px-2 py-1.5", st.status === "failed" ? "text-down" : "text-muted-foreground")}>{st.detail}</td>
              <td className="num px-3 py-1.5 text-right text-muted-foreground">{st.duration_ms != null ? `${st.duration_ms} ms` : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  );
}

function CredentialsForm({ creds, loading, disabled }: { creds: AngelCredentials | undefined; loading: boolean; disabled: boolean }) {
  const qc = useQueryClient();
  const [apiKey, setApiKey] = useState("");
  const [clientCode, setClientCode] = useState("");
  const [pin, setPin] = useState("");
  const [secret, setSecret] = useState("");
  const save = useMutation({
    mutationFn: () =>
      api<AngelCredentials>("PUT", `${BASE}/credentials`, {
        body: { api_key: apiKey || null, client_code: clientCode || null, pin: pin || null, totp_secret: secret || null },
      }),
    onSuccess: (v) => {
      qc.setQueryData(CREDS_KEY, v);
      void qc.invalidateQueries({ queryKey: STATUS_KEY });
      setApiKey("");
      setClientCode("");
      setPin("");
      setSecret("");
      toast.success("Credentials saved (encrypted)");
    },
  });
  const clear = useMutation({
    mutationFn: () => api<AngelCredentials>("DELETE", `${BASE}/credentials`),
    onSuccess: (v) => {
      qc.setQueryData(CREDS_KEY, v);
      void qc.invalidateQueries({ queryKey: STATUS_KEY });
      toast.success("Saved credentials removed");
    },
  });
  const dirty = !!(apiKey || clientCode || pin || secret);
  const field = (label: string, cfg: AngelCredentials[keyof Omit<AngelCredentials, "complete" | "updated_at">] | undefined) =>
    cfg?.configured ? (
      <span className="font-normal text-up">
        saved{cfg.masked && cfg.masked !== "configured" ? `: ${cfg.masked}` : ""}
        {cfg.source === "environment" ? " (from environment)" : ""}
      </span>
    ) : (
      <span className="font-normal text-warn">not set</span>
    );

  return (
    <Panel title="Angel One credentials" right={<KeyRoundIcon className="size-3.5 text-muted-foreground" />}>
      {loading ? (
        <Loading />
      ) : (
        <form
          className="flex flex-col gap-2.5"
          autoComplete="off"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <div className="grid gap-2.5 sm:grid-cols-2">
            <div className="flex flex-col gap-1">
              <Label htmlFor="ak" className="justify-between">
                API key {field("api", creds?.api_key)}
              </Label>
              <Input id="ak" type="password" autoComplete="off" value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder={creds?.api_key.configured ? "leave empty to keep" : "from SmartAPI → My Apps"} />
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="cc" className="justify-between">
                Client code {field("cc", creds?.client_code)}
              </Label>
              <Input id="cc" autoComplete="off" value={clientCode} onChange={(e) => setClientCode(e.target.value.toUpperCase().trim())} placeholder={creds?.client_code.configured ? "leave empty to keep" : "e.g. A1234567"} />
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="pin" className="justify-between">
                PIN (MPIN) {field("pin", creds?.pin)}
              </Label>
              <Input id="pin" type="password" inputMode="numeric" autoComplete="off" value={pin} onChange={(e) => setPin(e.target.value.replace(/\D/g, ""))} placeholder={creds?.pin.configured ? "leave empty to keep" : "4-digit MPIN"} />
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="ts" className="justify-between">
                TOTP secret {field("ts", creds?.totp_secret)}
              </Label>
              <Input id="ts" type="password" autoComplete="off" value={secret} onChange={(e) => setSecret(e.target.value)} placeholder={creds?.totp_secret.configured ? "leave empty to keep" : "base32 key from 'Enable TOTP'"} />
            </div>
          </div>
          <p className="text-[11px] text-muted-foreground">
            The TOTP secret is the setup key shown when you enable TOTP on smartapi.angelone.in (not the 6-digit code); the
            backend generates the current code at login. Saved values are never shown again.
            {creds?.updated_at ? ` Last saved ${fmtDateTimeIST(creds.updated_at)}.` : ""}
          </p>
          {save.error ? <ErrorPanel error={save.error} /> : null}
          {clear.error ? <ErrorPanel error={clear.error} /> : null}
          <div className="flex gap-2">
            <Button type="submit" disabled={disabled || save.isPending || !dirty}>
              {save.isPending ? "Saving…" : "Save credentials"}
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={disabled || clear.isPending || !(creds?.client_code.configured || creds?.api_key.source === "stored")}
              onClick={() => clear.mutate()}
            >
              Remove saved credentials
            </Button>
          </div>
        </form>
      )}
    </Panel>
  );
}
