import { describe, expect, it } from "vitest";

import { candleBucket, istDayStart, istInputToIso, istInputValue } from "@/lib/ist";

// 2026-12-15 09:15:00 IST == 2026-12-15T03:45:00Z
const OPEN = Date.UTC(2026, 11, 15, 3, 45) / 1000;

describe("IST candle buckets (aligned to the 09:15 session open)", () => {
  it("day start is 00:00 IST", () => {
    expect(istDayStart(OPEN + 3600)).toBe(Date.UTC(2026, 11, 14, 18, 30) / 1000);
  });
  it("1-minute and 5-minute buckets", () => {
    expect(candleBucket(OPEN + 59, 60)).toBe(OPEN);
    expect(candleBucket(OPEN + 60, 60)).toBe(OPEN + 60);
    expect(candleBucket(OPEN + 7 * 60 + 3, 300)).toBe(OPEN + 300);
  });
  it("30-minute bars start at 09:15, 09:45 … (not clock half-hours)", () => {
    expect(candleBucket(OPEN + 29 * 60, 1800)).toBe(OPEN);
    expect(candleBucket(OPEN + 31 * 60, 1800)).toBe(OPEN + 1800);
  });
  it("1-hour bars start at 09:15, 10:15 …", () => {
    expect(candleBucket(OPEN + 61 * 60, 3600)).toBe(OPEN + 3600);
  });
  it("daily bars are stamped 00:00 IST", () => {
    expect(candleBucket(OPEN + 5 * 3600, 86_400)).toBe(istDayStart(OPEN));
  });
});

describe("datetime-local helpers", () => {
  it("round-trips an IST wall-clock value", () => {
    const v = istInputValue(OPEN * 1000);
    expect(v).toBe("2026-12-15T09:15");
    expect(new Date(istInputToIso(v)).getTime()).toBe(OPEN * 1000);
  });
});
