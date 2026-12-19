#!/usr/bin/env python3
"""ADD TO HELD: for every held long, the size of the add or the one thing blocking it.

  python3 scripts/add-check.py

The playbook's ADD TO HELD rule (replayed by scripts/replay-adds.py). It reads
the book from the dashboard and daily bars from Yahoo; a session still open is
left out, since an add is decided on a close.
"""
import datetime as dt
import importlib.util
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import levels  # noqa: E402
from marketdata import OUTSIDE_RULES, RISK_PER_POSITION, ROOT, UNDERLYING, api, load, ny_now, phase  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "chart_read", os.path.join(os.path.dirname(os.path.abspath(__file__)), "chart-read.py"))
chart_read = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chart_read)

BREAKOUT = 20     # closes the add's close has to top, for a winner
ROOM_ATR = 2.0    # room to the resting stop, for an add under the cost
SPACING = 5       # sessions between two buys of one name
STEP = 0.05       # one add, as a share of the book
MAX_WEIGHT = 0.15  # the most one name may be after the add


def judge(position, rows, stop, closed, total, slope_rows=None):
    """(shares, text): shares > 0 is the add, 0 comes with its one blocker.
    `rows` are daily bars, `stop` the resting stop or None, `closed` the
    broker's fills, `total` the book's value; `slope_rows` carries the 200-day
    of a young listing's original share."""
    shares_held, cost = position["shares"], position.get("avg_cost")
    long = slope_rows or rows
    if not cost or len(long) < 220 or len(rows) < 60:
        return 0, "no cost or too little history"
    c = [r[3] for r in rows]
    long_c = [r[3] for r in long]
    close, sma50 = c[-1], sum(c[-50:]) / 50
    if close <= sma50:
        return 0, f"trend: close {close:.2f} not above the 50-day {sma50:.2f}"
    if sum(long_c[-200:]) <= sum(long_c[-220:-20]):
        return 0, "trend: the 200-day is not rising"
    if levels.exhausted(rows):
        return 0, "DeMark sell signal"
    if not stop:
        return 0, "no resting stop"
    atr = levels.atr14(rows)
    bought = [o["createdAt"][:10] for o in closed
              if o["ticker"] == position["ticker"] and o["side"] == "buy" and (o.get("filledQty") or 0) > 0]
    if bought and sum(r[0].isoformat() > max(bought) for r in rows) < SPACING:
        return 0, f"bought {max(bought)}, under {SPACING} sessions ago"
    if close < cost:
        kind = "AVERAGE-DOWN"
        if close - stop < ROOM_ATR * atr:
            return 0, f"under cost with {(close - stop) / atr:.1f} ATR to the {stop:.2f} stop, needs {ROOM_ATR:g}"
    else:
        kind = "WINNER"
        since = levels.last_bought_on(position["ticker"], shares_held, closed)
        best = max([r[3] for r in rows if since and r[0].isoformat() >= since] or [close])
        if best - cost < levels.LOCK_AT_ATR * atr:
            return 0, f"not a winner yet: best close {best:.2f}, needs {cost + atr:.2f}"
        high = max(c[-BREAKOUT - 1:-1])
        if close <= high:
            return 0, f"winner, waits for a close over {high:.2f}"
        if close - stop < atr:
            return 0, f"under 1 ATR to the {stop:.2f} stop"
    dollars = min(STEP * total, RISK_PER_POSITION * total * close / (close - stop),
                  MAX_WEIGHT * total - shares_held * close)
    n = max(0, math.floor(dollars / close))
    if not n:
        return 0, f"at the {MAX_WEIGHT:.0%} cap for one name"
    return n, f"{kind}: {n} sh at {close:.2f} (${n * close:,.0f}), stop {stop:.2f} on all {shares_held + n:g} sh"


def closed_bars(ticker, now=None):
    now = now or ny_now()
    rows = chart_read.bars(ticker, "1d")
    return rows[:-1] if phase(now) == "open" and rows[-1][0] == now.date() else rows


def signals(book, gate=None):
    """{ticker: (shares, text)} for every held long. While THE MARKET GATE is on
    (SPY at or under its 200-day) an add is blocked and says what it would be."""
    if gate is None:
        try:
            import core
            gate = core.gate()
        except Exception:
            gate = None
    orders = book.get("orders") or {}
    total = sum(p.get("market_value") or 0 for p in book.get("positions", [])) + (book.get("cash_balance") or 0)
    banned = load(os.path.join(ROOT, "lib", "market", "banned.json"), {}) or {}
    out = {}
    for p in book.get("positions", []):
        t = p["ticker"]
        if t in OUTSIDE_RULES or not p.get("shares"):
            continue
        if t in banned:
            out[t] = (0, "banned ticker")
            continue
        stops = [o["stopPrice"] for o in orders.get("open", [])
                 if o["ticker"] == t and o["side"] == "sell" and o.get("stopPrice")]
        try:
            rows = closed_bars(t)
            under = closed_bars(UNDERLYING[t]) if t in UNDERLYING and len(rows) < 220 else None
            out[t] = judge(p, rows, max(stops, default=None), orders.get("closed", []), total, under)
            if out[t][0] and gate and gate.get("on"):
                out[t] = (0, f"MARKET GATE: SPY {gate['close']:.2f} under its 200-day {gate['sma200']:.2f}; would be {out[t][1]}")
        except Exception as e:
            out[t] = (0, f"no bars ({e})")
    return out


def main():
    print(f"# Adds to held names — {dt.date.today()}\n")
    print("| Ticker | Add | Reading |\n|---|---|---|")
    for t, (n, text) in sorted(signals(api("/api/portfolio")).items(), key=lambda x: (-x[1][0], x[0])):
        print(f"| {t} | {n or '—'} | {text} |")


if __name__ == "__main__":
    main()
