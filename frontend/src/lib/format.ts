/** Display helpers. Missing values render as an em dash; nothing is defaulted to zero. */

export const DASH = "—";

export function toNum(v: unknown): number | null {
  if (v === null || v === undefined || v === "") return null;
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : null;
}

const nfCache = new Map<string, Intl.NumberFormat>();
function nf(min: number, max: number): Intl.NumberFormat {
  const k = `${min}:${max}`;
  let f = nfCache.get(k);
  if (!f) {
    f = new Intl.NumberFormat("en-IN", { minimumFractionDigits: min, maximumFractionDigits: max });
    nfCache.set(k, f);
  }
  return f;
}

export function fmtPrice(v: unknown, digits = 2): string {
  const n = toNum(v);
  return n === null ? DASH : nf(digits, digits).format(n);
}

export function fmtNum(v: unknown, maxDigits = 2): string {
  const n = toNum(v);
  return n === null ? DASH : nf(0, maxDigits).format(n);
}

export function fmtInt(v: unknown): string {
  const n = toNum(v);
  return n === null ? DASH : nf(0, 0).format(n);
}

export function fmtPct(v: unknown, digits = 2): string {
  const n = toNum(v);
  return n === null ? DASH : `${n > 0 ? "+" : ""}${nf(digits, digits).format(n)}%`;
}

export function fmtSigned(v: unknown, digits = 2): string {
  const n = toNum(v);
  return n === null ? DASH : `${n > 0 ? "+" : ""}${nf(digits, digits).format(n)}`;
}

export function signClass(v: unknown): string {
  const n = toNum(v);
  if (n === null || n === 0) return "";
  return n > 0 ? "text-up" : "text-down";
}

const istTime = new Intl.DateTimeFormat("en-IN", {
  timeZone: "Asia/Kolkata",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});
const istDateTime = new Intl.DateTimeFormat("en-IN", {
  timeZone: "Asia/Kolkata",
  day: "2-digit",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});
const istDate = new Intl.DateTimeFormat("en-IN", {
  timeZone: "Asia/Kolkata",
  day: "2-digit",
  month: "short",
  year: "numeric",
});

export function fmtTimeIST(ms: number | null | undefined): string {
  return ms ? istTime.format(new Date(ms)) : DASH;
}

export function fmtDateTimeIST(v: string | number | null | undefined): string {
  if (v === null || v === undefined || v === "") return DASH;
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? String(v) : `${istDateTime.format(d)} IST`;
}

export function fmtDateIST(v: string | null | undefined): string {
  if (!v) return DASH;
  // ISO dates (YYYY-MM-DD) are calendar dates: render without timezone shifting.
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(v);
  if (m) {
    const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    return `${m[3]} ${months[Number(m[2]) - 1]} ${m[1]}`;
  }
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? v : istDate.format(d);
}

export function fmtAge(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return DASH;
  if (ms < 1000) return "<1s";
  const s = Math.floor(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

export function display(v: unknown): string {
  if (v === null || v === undefined || v === "") return DASH;
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}
