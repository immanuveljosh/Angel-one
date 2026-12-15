"use client";

import { useQuery } from "@tanstack/react-query";

import { ApiError, get } from "@/lib/api";
import type { AccountResponse, BrokerStatus, TradingStatus } from "@/lib/types";

export const qk = {
  me: ["auth", "me"] as const,
  broker: ["broker", "status"] as const,
  trading: ["orders", "trading-status"] as const,
  account: (r: string) => ["account", r] as const,
  dashboard: ["market", "dashboard"] as const,
  watchlist: ["watchlist"] as const,
  instruments: ["instruments", "status"] as const,
  diagnostics: ["diagnostics"] as const,
  localOrders: ["orders", "local"] as const,
};

export function useMe() {
  return useQuery({
    queryKey: qk.me,
    queryFn: async () => {
      try {
        return await get<{ user: string }>("/api/auth/me");
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) return null;
        throw err;
      }
    },
    retry: (count, err) => !(err instanceof ApiError && err.status < 500) && count < 2,
    staleTime: 60_000,
  });
}

export function useBrokerStatus(enabled = true) {
  return useQuery({
    queryKey: qk.broker,
    queryFn: () => get<BrokerStatus>("/api/broker/status"),
    refetchInterval: 5_000,
    enabled,
  });
}

export function useTradingStatus() {
  return useQuery({
    queryKey: qk.trading,
    queryFn: () => get<TradingStatus>("/api/orders/trading-status"),
    staleTime: 30_000,
  });
}

/**
 * Funds / holdings / positions / books. Polling interval is kept >= the backend's
 * portfolio_min_refresh_seconds so the 1 request/second SmartAPI limits are never approached.
 * Polling only runs while the broker session is authenticated.
 */
export function useAccount<T = unknown>(resource: string, opts: { enabled: boolean; intervalMs?: number }) {
  return useQuery({
    queryKey: qk.account(resource),
    queryFn: () => get<AccountResponse<T>>(`/api/account/${resource}`),
    enabled: opts.enabled,
    refetchInterval: opts.intervalMs ?? 15_000,
    retry: false,
  });
}
