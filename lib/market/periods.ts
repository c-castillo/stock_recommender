/** Look-back windows for the trade journal. No imports: the client uses it. */

export type Period = "1m" | "3m" | "6m" | "1y" | "ytd" | "all";

export const PERIODS: { id: Period; label: string }[] = [
  { id: "1m", label: "1M" },
  { id: "3m", label: "3M" },
  { id: "6m", label: "6M" },
  { id: "1y", label: "1A" },
  { id: "ytd", label: "YTD" },
  { id: "all", label: "Todo" },
];

const MONTHS = { "1m": 1, "3m": 3, "6m": 6, "1y": 12 } as const;

/** First day (YYYY-MM-DD) inside the window ending on `today`; null for all.
 *  A day the target month lacks becomes its last day (Mar 31 → Feb 28). */
export function periodStart(period: Period, today: string): string | null {
  if (period === "all") return null;
  const [y, m, d] = today.slice(0, 10).split("-").map(Number);
  if (period === "ytd") return `${y}-01-01`;
  const month = m - 1 - MONTHS[period];
  const last = new Date(Date.UTC(y, month + 1, 0)).getUTCDate();
  return new Date(Date.UTC(y, month, Math.min(d, last))).toISOString().slice(0, 10);
}

/** A trade counts in a window by its last activity: the last sale, or the buy
 *  while nothing has been sold. */
export function inPeriod(t: { entryDate: string; exitDate: string | null }, start: string | null): boolean {
  return start == null || (t.exitDate ?? t.entryDate) >= start;
}
