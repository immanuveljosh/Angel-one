/** IST (Asia/Kolkata, UTC+05:30, no DST) helpers for chart bucketing and date inputs. */

export const IST_OFFSET_S = 19_800;

/** "YYYY-MM-DDTHH:mm" in IST, for <input type="datetime-local">. */
export function istInputValue(ms: number): string {
  return new Date(ms + IST_OFFSET_S * 1000).toISOString().slice(0, 16);
}

/** Convert a datetime-local value entered in IST into an ISO string with +05:30 offset. */
export function istInputToIso(v: string): string {
  return `${v.length === 16 ? `${v}:00` : v}+05:30`;
}

/** Epoch seconds of 00:00 IST on the IST calendar day containing `epochS`. */
export function istDayStart(epochS: number): number {
  return Math.floor((epochS + IST_OFFSET_S) / 86_400) * 86_400 - IST_OFFSET_S;
}

/**
 * Start (epoch seconds) of the candle that contains `epochS`.
 * Intraday SmartAPI candles are aligned to the 09:15 IST session open (e.g. 30-minute bars at
 * 09:15, 09:45 …); daily candles are stamped at 00:00 IST.
 */
export function candleBucket(epochS: number, intervalS: number): number {
  const day = istDayStart(epochS);
  if (intervalS >= 86_400) return day;
  const open = day + 9 * 3600 + 15 * 60;
  if (epochS < open) return epochS - (epochS % intervalS);
  return open + Math.floor((epochS - open) / intervalS) * intervalS;
}

const tickFmt = {
  year: new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", year: "numeric" }),
  month: new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", month: "short", year: "2-digit" }),
  day: new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short" }),
  time: new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false }),
  full: new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    day: "2-digit",
    month: "short",
    year: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }),
};

/** Lightweight Charts tick-mark formatter in IST. tickMarkType: 0 year, 1 month, 2 day, 3/4 time. */
export function istTickMark(epochS: number, tickMarkType: number): string {
  const d = new Date(epochS * 1000);
  switch (tickMarkType) {
    case 0:
      return tickFmt.year.format(d);
    case 1:
      return tickFmt.month.format(d);
    case 2:
      return tickFmt.day.format(d);
    default:
      return tickFmt.time.format(d);
  }
}

export function istCrosshair(epochS: number): string {
  return `${tickFmt.full.format(new Date(epochS * 1000))} IST`;
}
