/**
 * Stock splits from Yahoo, for restating the broker's fills: Zesty's order
 * history is not split-adjusted.
 *
 * Kept in `.whatsapp/cache/splits.json`, one entry per ticker. A ticker is
 * asked again only when a split could matter and might be missing: it is still
 * held or has a fill newer than the entry, and the entry is not from today.
 * A ticker Yahoo cannot answer for is left out of the table.
 */

import fs from "node:fs";
import path from "node:path";

export interface Split {
  /** First session at the new price. */
  date: string;
  /** New shares per old share: 20 for a 20:1, 0.25 for a 1:4 reverse split. */
  ratio: number;
}

/** Splits by ticker. A ticker with an empty list never split; a missing one is unknown. */
export type SplitTable = Record<string, Split[]>;

interface Entry {
  asOf: string;
  splits: Split[];
}

const FILE = path.join(process.cwd(), ".whatsapp", "cache", "splits.json");
/** Tickers refused in a row before giving up until the next call. */
const MAX_REFUSALS = 3;

/** Whether shares were really split. Yahoo also lists a spin-off's price
 *  adjustment as a split (CTVA 6.665 on 2026-10-01), which changes no share
 *  count: a real one is a ratio of small numbers, 20:1, 1:4, 3:2. */
export function isShareSplit(ratio: number): boolean {
  const r = Math.max(ratio, 1 / ratio);
  return [1, 2, 3, 4, 5].some((k) => Math.abs(r * k - Math.round(r * k)) < 1e-6);
}

/** "refused" is Yahoo not answering; "unknown" is a ticker it has no data for. */
async function fetchOne(ticker: string): Promise<Split[] | "refused" | "unknown"> {
  try {
    const url =
      `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(ticker)}` +
      `?interval=3mo&range=10y&events=split`;
    const res = await fetch(url, { headers: { "User-Agent": "Mozilla/5.0" }, signal: AbortSignal.timeout(8000) });
    if (!res.ok) return res.status === 404 ? "unknown" : "refused";
    const result = (await res.json())?.chart?.result?.[0];
    if (!result) return "unknown";
    const events: { date: number; numerator: number; denominator: number }[] = Object.values(result.events?.splits ?? {});
    return events
      .map((e) => ({ date: new Date(e.date * 1000).toISOString().slice(0, 10), ratio: e.numerator / e.denominator }))
      .sort((a, b) => a.date.localeCompare(b.date));
  } catch {
    return "refused";
  }
}

/**
 * The splits of every ticker in `fills`. `held` are the tickers in the book:
 * their open shares can be split on any day.
 */
export async function loadSplits(
  fills: { ticker: string; createdAt: string }[],
  held: string[]
): Promise<SplitTable> {
  let cache: Record<string, Entry> = {};
  try {
    cache = JSON.parse(fs.readFileSync(FILE, "utf8"));
  } catch {
    // First run.
  }
  const today = new Date().toISOString().slice(0, 10);
  const newest = new Map<string, string>();
  for (const f of fills) {
    const day = f.createdAt.slice(0, 10);
    if (day > (newest.get(f.ticker) ?? "")) newest.set(f.ticker, day);
  }
  const holding = new Set(held);
  const stale = [...newest].filter(([ticker, day]) => {
    const e = cache[ticker];
    return !e || (e.asOf < today && (holding.has(ticker) || day >= e.asOf));
  });

  let refused = 0;
  let changed = false;
  for (const [ticker] of stale) {
    const splits = await fetchOne(ticker);
    if (Array.isArray(splits)) {
      cache[ticker] = { asOf: today, splits };
      changed = true;
    }
    refused = splits === "refused" ? refused + 1 : 0;
    if (refused >= MAX_REFUSALS) break;
    await new Promise((r) => setTimeout(r, 250));
  }
  if (changed) {
    fs.mkdirSync(path.dirname(FILE), { recursive: true });
    fs.writeFileSync(FILE, JSON.stringify(cache) + "\n");
  }
  return Object.fromEntries(
    [...newest.keys()].filter((t) => cache[t]).map((t) => [t, cache[t].splits.filter((s) => isShareSplit(s.ratio))])
  );
}
