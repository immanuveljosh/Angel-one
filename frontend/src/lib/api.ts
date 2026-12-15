/**
 * Browser -> backend API client.
 *
 * The browser only ever talks to this application's backend (same origin, /api/*). It never
 * receives SmartAPI credentials or tokens: the website session is an HttpOnly cookie and
 * state-changing requests carry the double-submit CSRF token from the readable `nt_csrf` cookie.
 */

export interface ApiErrorBody {
  error?: string;
  message?: string;
  code?: string | null;
  code_description?: string | null;
  http_status?: number | null;
  route?: string | null;
  broker_state?: string;
  detail?: unknown;
}

export class ApiError extends Error {
  readonly status: number;
  readonly body: ApiErrorBody;

  constructor(status: number, body: ApiErrorBody, fallback: string) {
    super(ApiError.describe(body, fallback));
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }

  /** Error class reported by the backend (e.g. NotAuthenticatedError, RateLimitedError). */
  get kind(): string {
    return this.body.error ?? `HTTP ${this.status}`;
  }

  get brokerNotConnected(): boolean {
    return this.status === 409;
  }

  private static describe(body: ApiErrorBody, fallback: string): string {
    if (body.message) return body.code ? `${body.message} (${body.code})` : body.message;
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) {
      return body.detail
        .map((d: { loc?: unknown[]; msg?: string }) => `${(d.loc ?? []).slice(1).join(".")}: ${d.msg ?? "invalid"}`)
        .join("; ");
    }
    return fallback;
  }
}

function readCookie(name: string): string | null {
  if (typeof document === "undefined") return null;
  const match = document.cookie.split("; ").find((c) => c.startsWith(`${name}=`));
  return match ? decodeURIComponent(match.slice(name.length + 1)) : null;
}

type Method = "GET" | "POST" | "PUT" | "DELETE";

export interface RequestOptions {
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
}

export async function api<T>(method: Method, path: string, opts: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json", ...opts.headers };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") {
    const csrf = readCookie("nt_csrf");
    if (csrf) headers["X-CSRF-Token"] = csrf;
  }
  let res: Response;
  try {
    res = await fetch(path, {
      method,
      headers,
      body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
      credentials: "same-origin",
      cache: "no-store",
      signal: opts.signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    throw new ApiError(0, { error: "NetworkError" }, "Backend unreachable (network error)");
  }
  const text = await res.text();
  let parsed: unknown = null;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = null;
    }
  }
  if (!res.ok) {
    const body = (parsed && typeof parsed === "object" ? parsed : {}) as ApiErrorBody;
    throw new ApiError(res.status, body, `${method} ${path} failed with HTTP ${res.status}`);
  }
  return parsed as T;
}

export const get = <T>(path: string, signal?: AbortSignal) => api<T>("GET", path, { signal });
export const post = <T>(path: string, body?: unknown, headers?: Record<string, string>) =>
  api<T>("POST", path, { body, headers });
export const del = <T>(path: string) => api<T>("DELETE", path);

export function newIdempotencyKey(): string {
  return crypto.randomUUID().replace(/-/g, "");
}

export function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}
