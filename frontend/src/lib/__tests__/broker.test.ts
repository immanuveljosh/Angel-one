import { describe, expect, it } from "vitest";

import { brokerStateLabel, feedTone } from "@/lib/broker";

describe("broker state labels", () => {
  it("never shows a healthy label for a degraded or failed connection", () => {
    expect(brokerStateLabel("CONNECTED")).toEqual({ label: "Connected", tone: "ok" });
    expect(brokerStateLabel("DEGRADED").tone).toBe("warn");
    expect(brokerStateLabel("AUTHENTICATION_FAILED").tone).toBe("bad");
    expect(brokerStateLabel("REAUTHENTICATION_REQUIRED").label).toBe("Reauthentication required");
  });

  it("keeps the authentication vocabulary distinct from the connection one", () => {
    expect(brokerStateLabel("AUTHENTICATED").label).toBe("Authenticated");
    expect(brokerStateLabel("API_UNAVAILABLE").tone).toBe("warn");
    expect(brokerStateLabel(undefined).label).toBe("Unknown");
    expect(brokerStateLabel("SOMETHING_NEW").label).toBe("SOMETHING_NEW");
  });

  it("treats a stale connected feed as a warning", () => {
    expect(feedTone("CONNECTED")).toBe("ok");
    expect(feedTone("CONNECTED", true)).toBe("warn");
    expect(feedTone("RECONNECTING")).toBe("warn");
    expect(feedTone("AUTH_FAILED")).toBe("bad");
    expect(feedTone(undefined)).toBe("muted");
  });
});
