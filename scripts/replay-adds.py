#!/usr/bin/env python3
"""Replay of the ADD TO HELD rule on five years of daily bars.

  python3 scripts/replay-adds.py

Price history only, no trade of the user's. A position opens at the close when
the name passes OWN TREND with no DeMark exhaustion, with the stop of STOP
HIERARCHY; the stop only moves up (PROFIT LOCK, the 90% floor on the average
cost) and the time stop halves a position not above its cost after 20
sessions. Each variant differs only in when it buys another tranche of the
same size. Reported per variant: what the added tranches made on their own, and
what the whole book of positions made per dollar-year invested.

Exits fill at the stop (or at the high when the whole bar is under it), so gaps
are understated; the universe is names that matter today, so every figure is
flattered. Compare the variants with each other, not with a bank account.
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import levels  # noqa: E402

CACHE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".whatsapp", "cache")
TICKERS = (
    "AAPL MSFT NVDA GOOGL META AMD AVGO MU INTC TSM ADI GLW ANET CSCO DELL SMCI PANW CRWD SNOW SPOT "
    "NOW ORCL CRM ADBE NFLX TSLA UBER SHOP PLTR LLY UNH JNJ ABBV PHVS HQY JPM GS BAC V COIN "
    "CAT GE GNRC ETN VRT CEG VST BE CDW PTRN XOM CVX COP KO PEP PG MCD HD CLX NKE "
    "SPY QQQ SMH IGV XLF XLV XLE XLI XLU XLP XLY XLC EWY EWZ GLD IWM"
).split()
COST = 0.006          # round trip
CASH = 0.035
MAX_TRANCHES = 3
SPACING = 5           # sessions between two buys of one name
WARMUP = 260

VARIANTS = {
    "no adds": None,
    "THE RULE": lambda s: (s["winner"] and s["breakout"]) or (s["below"] and s["room"] >= 2),
    "below cost, 2 ATR room": lambda s: s["below"] and s["room"] >= 2,
    "below cost, stop reset": lambda s: s["below"],
    "any: trend + DeMark": lambda s: True,
    "winners only": lambda s: s["winner"],
    "winners + 20d breakout": lambda s: s["winner"] and s["breakout"],
    "below cost only": lambda s: s["below"],
    "below cost + Fib hold": lambda s: s["below"] and s["fib"],
    "above cost only": lambda s: not s["below"],
    "20d breakout": lambda s: s["breakout"],
    "Fib support hold": lambda s: s["fib"],
    "breakout or Fib hold": lambda s: s["breakout"] or s["fib"],
}


def fetch(ticker):
    path = os.path.join(CACHE, f"replay-{ticker}-6y.json")
    try:
        raw = json.load(open(path))
    except (OSError, ValueError):
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=6y&interval=1d"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as res:
            r = json.load(res)["chart"]["result"][0]
        q = r["indicators"]["quote"][0]
        raw = [[t, h, l, c] for t, h, l, c in zip(r["timestamp"], q["high"], q["low"], q["close"])
               if None not in (h, l, c)]
        os.makedirs(CACHE, exist_ok=True)
        json.dump(raw, open(path, "w"))
        time.sleep(0.4)
    return [(dt.date.fromtimestamp(t), h, l, c) for t, h, l, c in raw]


class Signals:
    """The per-bar facts of one name, computed once and shared by the variants."""

    def __init__(self, rows):
        self.rows = rows
        self.close = [r[3] for r in rows]
        total, self.sums = 0.0, [0.0]
        for c in self.close:
            total += c
            self.sums.append(total)
        self.memo = {}

    def sma(self, n, i):
        return (self.sums[i + 1] - self.sums[i + 1 - n]) / n

    def trend(self, i):
        return self.close[i] > self.sma(50, i) and self.sma(200, i) > self.sma(200, i - 20)

    def once(self, key, i, fn):
        if (key, i) not in self.memo:
            self.memo[key, i] = fn(self.rows[max(0, i - 600):i + 1])
        return self.memo[key, i]

    def fib_hold(self, i):
        """The bar reached a Fibonacci support (within half an ATR) and closed over it, up on the day."""
        def look(rows):
            atr, low, close = levels.atr14(rows), rows[-1][2], rows[-1][3]
            if close <= rows[-2][3]:
                return False
            return any(s["kind"] == "fib" and low <= s["price"] + 0.5 * atr and low >= s["price"] - atr
                       for s in levels.supports(rows))
        return self.once("fib", i, look)


def replay(sig, trigger, reset=False):
    """Positions of one name under one variant: [(tranches, exits)] as
    (price, units, bar) lists; one unit is one dollar at its own buy price."""
    rows, close, out = sig.rows, sig.close, []
    pos, wait = None, 0
    for i in range(WARMUP, len(rows)):
        _, high, low, c = rows[i]
        if pos:
            if low <= pos["stop"]:
                pos["sells"].append((min(pos["stop"], high), pos["shares"], i, "stop"))
                out.append(pos)
                pos, wait = None, i + 5
                continue
            atr = levels.atr14(rows[i - 20:i + 1])
            pos["best"] = max(pos["best"], c)
            avg = pos["spent"] / pos["bought"]
            if not pos["halved"] and i - pos["buys"][0][2] >= 20 and c <= avg:
                pos["sells"].append((c, pos["shares"] / 2, i, "time"))
                pos["shares"] /= 2
                pos["halved"] = True
            lock = levels.profit_lock(avg, pos["best"], c, atr)
            pos["stop"] = max(pos["stop"], lock or 0)
            if (trigger and not pos["halved"] and len(pos["buys"]) < MAX_TRANCHES
                    and i - pos["buys"][-1][2] >= SPACING and sig.trend(i) and c - pos["stop"] >= atr):
                state = {
                    "winner": pos["best"] - avg >= atr,
                    "room": (c - pos["stop"]) / atr,
                    "below": c < avg,
                    "breakout": c > max(close[i - 20:i]),
                }
                state = Lazy(state, lambda: sig.fib_hold(i))
                if trigger(state) and not sig.once("dm", i, levels.exhausted):
                    pos["buys"].append((c, 1 / c, i))
                    pos["shares"] += 1 / c
                    pos["bought"] += 1 / c
                    pos["spent"] += 1
                    # A winner's best close counts from the last buy (PROFIT LOCK).
                    pos["best"] = c
                    # The loss cap on the new average cost; a stop never moves down.
                    floor = 0.9 * pos["spent"] / pos["bought"]
                    # `reset` tests what the live rule forbids: lowering the stop
                    # to the loss floor of the new average cost.
                    pos["stop"] = floor if reset and state["below"] else max(pos["stop"], floor)
        elif i >= wait and sig.trend(i) and not sig.once("dm", i, levels.exhausted):
            stop = sig.once("stop", i, levels.stop_for)
            pos = {"buys": [(c, 1 / c, i)], "sells": [], "shares": 1 / c, "bought": 1 / c, "spent": 1.0,
                   "best": c, "halved": False, "stop": stop["stop"] if stop else 0.9 * c}
    if pos:
        pos["sells"].append((close[-1], pos["shares"], len(rows) - 1, "open"))
        out.append(pos)
    return out


class Lazy(dict):
    """The Fibonacci check is slow, so it runs only for a trigger that asks."""

    def __init__(self, base, fib):
        super().__init__(base)
        self.fib = fib

    def __missing__(self, key):
        self[key] = self.fib()
        return self[key]


def tranche_returns(pos):
    """[(return net of costs, sessions held, stopped)] per added tranche: each
    sale is shared pro rata, so a tranche's exit is the average sale after it."""
    out = []
    for price, _, at in pos["buys"][1:]:
        after = [s for s in pos["sells"] if s[2] >= at]
        # A time-stop halving happens before no later buy, so every sale after
        # a buy takes the same fraction of that tranche.
        total = sum(s[1] for s in after)
        sale = sum(s[0] * s[1] for s in after) / total
        days = sum((s[2] - at) * s[1] for s in after) / total
        out.append((sale / price - 1 - COST, days, after[-1][3] == "stop"))
    return out


def summary(positions, since, until):
    adds, pnl, dollar_years, worst, count = [], 0.0, 0.0, 0.0, 0
    for p, dates in positions:
        if not since <= dates[p["buys"][0][2]] < until:
            continue
        count += 1
        gain = sum(s[0] * s[1] for s in p["sells"]) - p["spent"] - COST * p["spent"]
        pnl += gain
        worst = min(worst, gain)
        for price, units, at in p["buys"]:
            end = p["sells"][-1][2]
            dollar_years += price * units * max(1, end - at) / 252
        adds += tranche_returns(p)
    wins = sum(r for r, _, _ in adds if r > 0)
    losses = -sum(r for r, _, _ in adds if r < 0)
    n = len(adds)
    return {
        "positions": count, "adds": n,
        "add_mean": 100 * sum(r for r, _, _ in adds) / n if n else None,
        "add_win": 100 * sum(r > 0 for r, _, _ in adds) / n if n else None,
        "add_pf": wins / losses if losses else None,
        "add_stopped": 100 * sum(s for _, _, s in adds) / n if n else None,
        "add_excess": 100 * sum(r - CASH * d / 252 for r, d, _ in adds) / n if n else None,
        "pnl": pnl, "per_year": 100 * pnl / dollar_years if dollar_years else 0, "worst": 100 * worst,
    }


def main():
    sigs = {}
    for t in TICKERS:
        try:
            rows = fetch(t)
        except Exception as e:
            print(f"  {t}: no bars ({e})", file=sys.stderr)
            continue
        if len(rows) > WARMUP + 60:
            sigs[t] = Signals(rows)
    results = {name: [] for name in VARIANTS}
    for t, sig in sigs.items():
        dates = [r[0] for r in sig.rows]
        for name, trigger in VARIANTS.items():
            results[name] += [(p, dates) for p in replay(sig, trigger, name.endswith("stop reset"))]
        print(f"  {t} done", file=sys.stderr, flush=True)
    first = min(s.rows[WARMUP][0] for s in sigs.values())
    last = max(s.rows[-1][0] for s in sigs.values())
    mid = dt.date(2024, 1, 1)
    print(f"{len(sigs)} names, entries {first} to {last}. P&L in units of one tranche.")
    for label, since, until in (("ALL", first, dt.date.max), ("before 2024", first, mid), ("2024 on", mid, dt.date.max)):
        print(f"\n== {label}")
        print(f"{'variant':26}{'adds':>6}{'mean%':>7}{'win%':>6}{'PF':>6}{'stop%':>7}{'vs cash%':>9}"
              f"{'book P&L':>10}{'%/yr inv':>9}{'worst%':>8}")
        for name, pos in results.items():
            s = summary(pos, since, until)
            f = lambda v, d=1: "—" if v is None else f"{v:.{d}f}"  # noqa: E731
            print(f"{name:26}{s['adds']:>6}{f(s['add_mean'], 2):>7}{f(s['add_win'], 0):>6}{f(s['add_pf'], 2):>6}"
                  f"{f(s['add_stopped'], 0):>7}{f(s['add_excess'], 2):>9}{s['pnl']:>10.2f}{s['per_year']:>9.1f}{s['worst']:>8.0f}")


if __name__ == "__main__":
    main()
