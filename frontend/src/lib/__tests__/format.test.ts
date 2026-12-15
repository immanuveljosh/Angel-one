import { describe, expect, it } from "vitest";

import { DASH, fmtDateIST, fmtPct, fmtPrice, toNum } from "@/lib/format";

describe("formatting never invents values", () => {
  it("missing values render as a dash, not zero", () => {
    for (const v of [null, undefined, "", "abc"]) expect(fmtPrice(v)).toBe(DASH);
    expect(toNum("")).toBeNull();
  });
  it("formats broker numeric strings", () => {
    expect(fmtPrice("26012.5")).toBe("26,012.50");
    expect(fmtPct(-0.456)).toBe("-0.46%");
  });
  it("calendar dates are not timezone-shifted", () => {
    expect(fmtDateIST("2026-12-29")).toBe("29 Dec 2026");
  });
});
