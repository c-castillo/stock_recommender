/**
 * The Chilean bench: IPSA members the book does not hold, screened every run on
 * the technical leg alone, so a BUY never waits for an ADD or a report. A name is
 * on the bench when it is near a technical entry; everything else is parked with
 * the condition that brings it back. The screen is stateless (it is recomputed
 * from the prices each run), so nothing needs an archive file to stay current.
 *
 * The fundamental leg is NOT decided here: the analyst reads each bench name's
 * CMF statements (FUNDAMENTAL BUY tests, the income test for a dividend
 * candidate) before any order. This only says which names deserve that read.
 */
export type BenchKind = "PULLBACK" | "BREAKOUT" | "DIP-BASE";

export interface BenchInput {
  ticker: string;
  /** TradingView's close and averages: the exchange's own levels. */
  close: number;
  sma50: number;
  sma200: number;
  /** 52-week high, TradingView. */
  hi: number;
  /** Slope of the 200-day over the last 20 sessions, in %, from Yahoo's bars (direction only). */
  slope200: number | null;
}

export interface BenchRow {
  ticker: string;
  /** Null when the name is parked. */
  kind: BenchKind | null;
  /** What it is near (bench) or what brings it back (parked). */
  note: string;
  over200: number;
  over50: number;
}

const pc = (x: number) => `${x >= 0 ? "+" : ""}${(100 * x).toFixed(1)}%`;

/** Own trend (the US rule, applied to TradingView's levels): the close over a rising 200-day. */
export function screenOne(b: BenchInput): BenchRow {
  const over200 = b.close / b.sma200 - 1;
  const over50 = b.close / b.sma50 - 1;
  const toHigh = b.close / b.hi - 1;
  const rising = b.slope200 != null && b.slope200 > 0;
  const row = (kind: BenchKind | null, note: string): BenchRow => ({ ticker: b.ticker, kind, note, over200, over50 });

  if (!rising) {
    return row(null, `200-day ${b.slope200 == null ? "unknown" : "falling"} (close ${pc(over200)} vs it): back when the 200-day turns up and the close holds over it`);
  }
  if (over200 < 0) {
    return row(null, `close ${pc(over200)} under a rising 200-day: back on a close over it (dip-buy base)`);
  }
  if (over200 > 0.2) {
    return row(null, `extended, ${pc(over200)} over the 200-day: back on a pullback to its 50-day (${b.sma50.toFixed(2)})`);
  }
  // From here: over a rising 200-day, not extended = OWN TREND passes.
  if (Math.abs(over50) <= 0.03) {
    return row("PULLBACK", `at its 50-day (${pc(over50)}): entry on support, stop under the Fibonacci level or the 200-day`);
  }
  if (toHigh >= -0.03 && over50 > 0) {
    return row("BREAKOUT", `${pc(toHigh)} from its 52-week high: a close over it is the trigger (entries wait for a close, then a limit)`);
  }
  if (over200 <= 0.05) {
    return row("DIP-BASE", `${pc(over200)} over a rising 200-day: dip-buy base, needs Fibonacci support and no DeMark exhaustion`);
  }
  return row(null, `trending but away from an entry (${pc(over50)} vs the 50-day, ${pc(toHigh)} from the high): back on a pullback to ${b.sma50.toFixed(2)} or a close over ${b.hi.toFixed(2)}`);
}

export function screenBench(inputs: BenchInput[]): { bench: BenchRow[]; parked: BenchRow[] } {
  const rows = inputs.map(screenOne);
  const rank = (r: BenchRow) => Math.abs(r.over50);
  return {
    bench: rows.filter((r) => r.kind).sort((a, b) => rank(a) - rank(b)),
    parked: rows.filter((r) => !r.kind).sort((a, b) => a.ticker.localeCompare(b.ticker)),
  };
}
