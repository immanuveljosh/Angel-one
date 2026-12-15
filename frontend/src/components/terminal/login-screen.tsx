"use client";

import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { LockIcon } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { post } from "@/lib/api";
import { qk } from "@/lib/queries";
import { ErrorPanel } from "./panels";

/** Website owner sign-in. This is NOT the Angel One login (that happens on the Broker page). */
export function LoginScreen() {
  const qc = useQueryClient();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const login = useMutation({
    mutationFn: () => post<{ user: string }>("/api/auth/login", { username, password }),
    onSuccess: (data) => {
      setPassword("");
      qc.setQueryData(qk.me, data);
    },
  });

  return (
    <main className="flex min-h-screen items-center justify-center p-4">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          login.mutate();
        }}
        className="flex w-full max-w-sm flex-col gap-3 rounded-lg border border-border bg-card p-5"
      >
        <div className="flex items-center gap-2">
          <LockIcon className="size-4 text-primary" />
          <h1 className="text-sm font-semibold">NIFTY Terminal · Owner sign-in</h1>
        </div>
        <p className="text-xs text-muted-foreground">
          Sign in to this terminal. Your Angel One credentials are entered separately on the Broker Connection page and are
          only ever sent to this application&apos;s backend.
        </p>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="username">Username</Label>
          <Input id="username" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="password">Password</Label>
          <Input
            id="password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </div>
        {login.error ? <ErrorPanel error={login.error} /> : null}
        <Button type="submit" disabled={login.isPending || !username || !password}>
          {login.isPending ? "Signing in…" : "Sign in"}
        </Button>
      </form>
    </main>
  );
}
