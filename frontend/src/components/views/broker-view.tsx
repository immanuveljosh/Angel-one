"use client";

import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ErrorPanel, Kv, Loading, PageHeader, Panel } from "@/components/terminal/panels";
import { BROKER_STATE_LABEL, BrokerStateBadge, FeedStateBadge, Pill } from "@/components/terminal/status";
import { get, post } from "@/lib/api";
import { display, fmtAge, fmtDateTimeIST } from "@/lib/format";
import { qk, useBrokerStatus } from "@/lib/queries";
import type { BrokerStatus } from "@/lib/types";

const STATE_HELP: Record<string, string> = {
  DISCONNECTED: "No broker session. Sign in with your Angel One client code, PIN and current TOTP.",
  CONNECTING: "Login or token refresh in progress.",
  AUTHENTICATED: "Session validated with getProfile. Market data and account APIs are available until the session ends (midnight IST).",
  TOKEN_EXPIRED: "The JWT expired. The backend tries generateTokens with the refresh token automatically.",
  REAUTH_REQUIRED: "Token refresh failed or the session ended. A new login with a fresh TOTP is required.",
  API_UNAVAILABLE: "SmartAPI could not be reached or returned server errors. The backend keeps the session and retries on demand.",
};

export function BrokerView() {
  const qc = useQueryClient();
  const status = useBrokerStatus();
  const s = status.data;
  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: qk.broker });
    void qc.invalidateQueries({ queryKey: qk.dashboard });
  };

  const revalidate = useMutation({ mutationFn: () => post<Record<string, unknown>>("/api/broker/revalidate"), onSettled: invalidate });
  const logout = useMutation({
    mutationFn: () => post<Record<string, unknown>>("/api/broker/logout"),
    onSuccess: () => toast.success("Broker session ended"),
    onSettled: invalidate,
  });
  const relogin = useMutation({
    mutationFn: () => post<Record<string, unknown>>("/api/broker/relogin-stored"),
    onSuccess: () => toast.success("Logged in with stored credentials"),
    onSettled: invalidate,
  });
  const profile = useMutation({ mutationFn: () => get<Record<string, unknown>>("/api/broker/profile") });

  return (
    <>
      <PageHeader
        title="Broker Connection"
        subtitle="Angel One SmartAPI session. Credentials go only to this application's backend, where tokens are stored encrypted; the browser never receives them."
      />
      {status.error ? <ErrorPanel error={status.error} onRetry={() => status.refetch()} /> : null}
      {!s ? (
        <Loading />
      ) : (
        <div className="grid gap-3 lg:grid-cols-2">
          <Panel title="Session" right={<BrokerStateBadge state={s.state} />}>
            <p className="pb-2 text-xs text-muted-foreground">{STATE_HELP[s.state] ?? ""}</p>
            <Kv k="State" v={BROKER_STATE_LABEL[s.state]?.label ?? s.state} />
            <Kv k="State since" v={fmtDateTimeIST(s.state_changed_at)} />
            <Kv k="Client code" v={s.client_code ?? "—"} />
            <Kv k="Name" v={display(s.profile?.name)} />
            <Kv k="Exchanges" v={Array.isArray(s.profile?.exchanges) ? (s.profile!.exchanges as string[]).join(", ") : "—"} />
            <Kv k="JWT expires" v={fmtDateTimeIST(s.jwt_expires_at)} />
            <Kv k="Session ends" v={fmtDateTimeIST(s.session_expires_at)} />
            <Kv k="Time to session end" v={s.seconds_to_session_expiry != null ? fmtAge(s.seconds_to_session_expiry * 1000) : "—"} />
            <Kv k="Last validated" v={fmtDateTimeIST(s.last_validated_at)} />
            <Kv k="API reachable" v={s.api_reachable === null ? "not yet checked" : s.api_reachable ? "yes" : "no"} />
            <Kv k="Market feed" v={<FeedStateBadge state={s.feed} />} />
            <Kv k="Order updates feed" v={<FeedStateBadge state={s.order_feed} />} />
            {s.last_error ? (
              <div className="mt-2 rounded border border-down/40 bg-down/5 p-2 text-xs">
                <div className="font-semibold">Last error</div>
                <pre className="break-all whitespace-pre-wrap">{JSON.stringify(s.last_error, null, 2)}</pre>
              </div>
            ) : null}
            <div className="flex flex-wrap gap-2 pt-3">
              <Button size="sm" variant="outline" disabled={revalidate.isPending || !s.client_code} onClick={() => revalidate.mutate()}>
                {revalidate.isPending ? "Validating…" : "Revalidate session"}
              </Button>
              <Button size="sm" variant="outline" disabled={profile.isPending || s.state !== "AUTHENTICATED"} onClick={() => profile.mutate()}>
                Fetch profile
              </Button>
              <Button size="sm" variant="outline" disabled={relogin.isPending} onClick={() => relogin.mutate()}>
                {relogin.isPending ? "Logging in…" : "Re-login with stored credentials"}
              </Button>
              <Button size="sm" variant="destructive" disabled={logout.isPending || s.state === "DISCONNECTED"} onClick={() => logout.mutate()}>
                Logout from broker
              </Button>
            </div>
            {[revalidate.error, relogin.error, logout.error, profile.error].map((e, i) => (e ? <div key={i} className="pt-2"><ErrorPanel error={e} /></div> : null))}
            {revalidate.data ? <div className="pt-2 text-xs text-muted-foreground">Revalidate result: {JSON.stringify(revalidate.data)}</div> : null}
            {profile.data ? (
              <div className="pt-2">
                {Object.entries(profile.data).map(([k, v]) => (
                  <Kv key={k} k={k} v={display(v)} />
                ))}
              </div>
            ) : null}
          </Panel>
          <div className="flex flex-col gap-3">
            <LoginForm status={s} onDone={invalidate} />
            <Panel title="Configuration checks">
              <Kv k="API key configured on server" v={s.api_key_configured ? <Pill tone="ok">yes</Pill> : <Pill tone="bad">no</Pill>} />
              {s.header_warnings.length ? (
                <ul className="list-disc pt-2 pl-4 text-xs text-warn">
                  {s.header_warnings.map((w) => (
                    <li key={w}>{w}</li>
                  ))}
                </ul>
              ) : (
                <div className="pt-1 text-xs text-muted-foreground">Request headers (client IP / MAC) are configured.</div>
              )}
            </Panel>
          </div>
        </div>
      )}
    </>
  );
}

function LoginForm({ status, onDone }: { status: BrokerStatus; onDone: () => void }) {
  const [clientCode, setClientCode] = useState(status.client_code ?? "");
  const [pin, setPin] = useState("");
  const [totp, setTotp] = useState("");
  const [remember, setRemember] = useState(false);
  const [totpSecret, setTotpSecret] = useState("");
  const login = useMutation({
    mutationFn: () =>
      post<Record<string, unknown>>("/api/broker/login", {
        client_code: clientCode.trim(),
        pin,
        totp,
        remember_for_auto_relogin: remember,
        totp_secret: remember && totpSecret ? totpSecret.trim() : null,
      }),
    onSuccess: () => {
      toast.success("Broker session authenticated");
      setPin("");
      setTotp("");
      setTotpSecret("");
    },
    onSettled: onDone,
  });
  const already = status.state === "AUTHENTICATED";
  return (
    <Panel title={already ? "Log in again" : "Log in to Angel One"}>
      <form
        className="flex flex-col gap-2"
        autoComplete="off"
        onSubmit={(e) => {
          e.preventDefault();
          login.mutate();
        }}
      >
        <div className="grid grid-cols-3 gap-2">
          <div className="flex flex-col gap-1">
            <Label htmlFor="cc">Client code</Label>
            <Input id="cc" value={clientCode} onChange={(e) => setClientCode(e.target.value.toUpperCase())} required minLength={3} />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="pin">PIN</Label>
            <Input id="pin" type="password" inputMode="numeric" value={pin} onChange={(e) => setPin(e.target.value)} required minLength={4} maxLength={12} />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="totp">TOTP</Label>
            <Input
              id="totp"
              inputMode="numeric"
              pattern="\d{6}"
              maxLength={6}
              value={totp}
              onChange={(e) => setTotp(e.target.value.replace(/\D/g, "").slice(0, 6))}
              required
              placeholder="6 digits"
            />
          </div>
        </div>
        <label className="flex items-center gap-2 text-xs text-muted-foreground">
          <Checkbox checked={remember} onCheckedChange={(v) => setRemember(Boolean(v))} />
          Store PIN and TOTP secret (encrypted on the server) to allow one-click re-login
        </label>
        {remember ? (
          <div className="flex flex-col gap-1">
            <Label htmlFor="ts">TOTP secret (base32, from Angel One &ldquo;Enable TOTP&rdquo;)</Label>
            <Input id="ts" type="password" value={totpSecret} onChange={(e) => setTotpSecret(e.target.value)} />
          </div>
        ) : null}
        {login.error ? <ErrorPanel error={login.error} /> : null}
        <div>
          <Button type="submit" disabled={login.isPending || totp.length !== 6 || !pin || clientCode.length < 3}>
            {login.isPending ? "Logging in…" : "Log in"}
          </Button>
        </div>
      </form>
    </Panel>
  );
}
