/**
 * Broker state vocabulary shown in the UI.
 *
 * Two independent dimensions come from the backend:
 * - authentication (`state`): does Angel One accept our session?
 * - connection (`connection_state`): authentication AND network health (REST API, market feed,
 *   order-update feed). CONNECTED only when everything works; DEGRADED when the session is valid
 *   but some part of the connection is not.
 */
export type Tone = "ok" | "warn" | "bad" | "info" | "muted";

export type ConnectionState =
  | "DISCONNECTED"
  | "CONNECTING"
  | "CONNECTED"
  | "DEGRADED"
  | "REAUTHENTICATION_REQUIRED"
  | "AUTHENTICATION_FAILED";

export const CONNECTION_LABEL: Record<ConnectionState, { label: string; tone: Tone }> = {
  DISCONNECTED: { label: "Disconnected", tone: "muted" },
  CONNECTING: { label: "Connecting", tone: "info" },
  CONNECTED: { label: "Connected", tone: "ok" },
  DEGRADED: { label: "Degraded", tone: "warn" },
  REAUTHENTICATION_REQUIRED: { label: "Reauthentication required", tone: "bad" },
  AUTHENTICATION_FAILED: { label: "Authentication failed", tone: "bad" },
};

export const AUTH_LABEL: Record<string, { label: string; tone: Tone }> = {
  DISCONNECTED: { label: "Not logged in", tone: "muted" },
  CONNECTING: { label: "Logging in", tone: "info" },
  AUTHENTICATED: { label: "Authenticated", tone: "ok" },
  AUTH_FAILED: { label: "Authentication failed", tone: "bad" },
  TOKEN_EXPIRED: { label: "Renewing access token", tone: "warn" },
  REAUTH_REQUIRED: { label: "Reauthentication required", tone: "bad" },
  API_UNAVAILABLE: { label: "Not verified (API unreachable)", tone: "warn" },
};

/** Label + tone for either vocabulary; connection states take precedence. */
export function brokerStateLabel(state: string | null | undefined): { label: string; tone: Tone } {
  if (!state) return { label: "Unknown", tone: "muted" };
  return CONNECTION_LABEL[state as ConnectionState] ?? AUTH_LABEL[state] ?? { label: state, tone: "muted" };
}

/** WebSocket feed state -> tone; a connected but silent feed is a warning, not healthy. */
export function feedTone(state: string | null | undefined, stale = false): Tone {
  if (state === "CONNECTED") return stale ? "warn" : "ok";
  if (state === "CONNECTING" || state === "RECONNECTING") return "warn";
  return state ? "bad" : "muted";
}
