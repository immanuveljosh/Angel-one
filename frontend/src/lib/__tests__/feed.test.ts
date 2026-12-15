import { beforeEach, describe, expect, it } from "vitest";

import { freshnessOf, keyOf, useMarket, type StampedSnapshot } from "@/lib/feed";
import type { Snapshot } from "@/lib/types";

const ws = (ltp: number | null, extra: Partial<Snapshot> = {}): Snapshot => ({
  exch_seg: "NSE",
  token: "99926000",
  source: "smartapi_ws",
  ltp,
  ...extra,
});

describe("freshness classification", () => {
  const now = 1_000_000;
  const stamped = (s: Snapshot, ageMs: number): StampedSnapshot => ({ ...s, client_at: now - ageMs });

  it("no snapshot or no LTP is NO_DATA (never a default price)", () => {
    expect(freshnessOf(undefined, now, 15, true).status).toBe("NO_DATA");
    expect(freshnessOf(stamped(ws(null), 0), now, 15, true).status).toBe("NO_DATA");
  });
  it("recent WebSocket tick over an open socket is LIVE", () => {
    expect(freshnessOf(stamped(ws(100), 2_000), now, 15, true)).toEqual({ status: "LIVE", ageMs: 2_000 });
  });
  it("old tick is STALE, never LIVE", () => {
    expect(freshnessOf(stamped(ws(100), 16_000), now, 15, true).status).toBe("STALE");
  });
  it("any tick is STALE when the browser socket is down", () => {
    expect(freshnessOf(stamped(ws(100), 100), now, 15, false).status).toBe("STALE");
  });
  it("REST quotes are SNAPSHOT, not LIVE", () => {
    expect(freshnessOf(stamped(ws(100, { source: "smartapi_quote" }), 100), now, 15, true).status).toBe("SNAPSHOT");
  });
});

describe("market store ingest", () => {
  beforeEach(() => useMarket.setState({ ticks: {} }));

  it("stores ticks by exchange:token and back-dates by server age", () => {
    useMarket.getState().ingest([ws(101, { age_ms: 5_000 })]);
    const t = useMarket.getState().ticks[keyOf("NSE", "99926000")];
    expect(t.ltp).toBe(101);
    expect(Date.now() - t.client_at).toBeGreaterThanOrEqual(5_000);
  });
  it("a REST snapshot never overwrites a newer WebSocket tick", () => {
    useMarket.getState().ingest([ws(101)]);
    useMarket.getState().ingest([ws(99, { source: "smartapi_quote", age_ms: 1_000 })]);
    expect(useMarket.getState().ticks[keyOf("NSE", "99926000")].ltp).toBe(101);
  });
  it("a newer WebSocket tick replaces a REST snapshot", () => {
    useMarket.getState().ingest([ws(99, { source: "smartapi_quote" })]);
    useMarket.getState().ingest([ws(102)]);
    const t = useMarket.getState().ticks[keyOf("NSE", "99926000")];
    expect([t.ltp, t.source]).toEqual([102, "smartapi_ws"]);
  });
  it("ignores malformed snapshots", () => {
    useMarket.getState().ingest([{ ...ws(1), token: "" }]);
    expect(Object.keys(useMarket.getState().ticks)).toHaveLength(0);
  });
});
