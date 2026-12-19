#!/usr/bin/env python3
"""Screen the report/PDF ideas against the entry rules, and queue the best for a verdict.

  python3 scripts/report-ideas.py > .whatsapp/reports/TODAY.ideas.md
  python3 scripts/report-ideas.py verdict TICKER BUY|WAIT|REJECT --reason "…" [--above X] [--below X] [--after DATE]

READY is the queue the analyst must answer with a verdict: the six best
watchlist names, ranked on the chart first and the report support second (a
name that only sits on a house list ranks last among equals). A verdict is
remembered in .whatsapp/report-verdicts.json: a REJECT or WAIT leaves the queue
until its trigger fires, its support changes or 30 days pass. A REJECT whose
reports have all left the ideas window (IDEAS_WINDOW_DAYS in
lib/ai/content-loader.ts) would never be read again, so it moves to
.whatsapp/report-rejects.json with its reason: the record stays, and a new report
on the name brings it back to the screen as "new".

Reads the "Ideas in reports and PDFs, by ticker" section of `media_digests`,
keeps the tickers with at least one bullish rating that are not held and not on
the ADD ledger, and reads each with chart-read.py:

  WATCHLIST  passes the mechanical gates today (trend or dip base, a Fibonacci
             support within 1.5 ATR, no DeMark exhaustion, room above the stop).
             A candidate for the full read, never a BUY by itself.
  BENCH      one gate short and close to it.

The bench is written to .whatsapp/report-bench.json and is rebuilt on every
run. It is separate from the main analyst ADD ledger: a report idea never gets
the ADD override.
"""
import argparse
import collections
import datetime as dt
import json
import statistics
import re
import subprocess
import sys
from pathlib import Path

from marketdata import HEDGES, Closes, api

ROOT = Path(__file__).resolve().parent.parent
BENCH = ROOT / ".whatsapp/report-bench.json"
BULLISH = re.compile(r"Overweight|\bOW\b|\bBuy\b|Outperform|Top Pick", re.I)
NOT_BULLISH = re.compile(r"cautious|Removed|Underweight|Negative", re.I)
NEAR_PCT = 3.0  # how far under an average still counts as bench
VERDICTS = ROOT / ".whatsapp/report-verdicts.json"
REJECTS = ROOT / ".whatsapp/report-rejects.json"
QUEUE = 6
STALE_DAYS = 30  # a REJECT or WAIT is looked at again after this
FLAT_SLOPE = 0.5  # % in 20 sessions under which a 200-day counts as flat
INDEX_FUNDS = {"SPY", "QQQ", "DIA", "IWM"}  # a market view, not a pick


def ideas():
    text = subprocess.run([sys.executable, str(ROOT / "scripts/mcp-call.py"), "media_digests", "{}"],
                          capture_output=True, text=True, cwd=ROOT, check=True).stdout
    section = text.partition("## Ideas in reports and PDFs, by ticker")[2]
    if not section:
        sys.exit("no ideas section in media_digests")
    found, cur = collections.defaultdict(list), None
    for line in section.split("\n")[1:]:
        if line.startswith("## "):
            break
        head = re.match(r"^- ([A-Z][A-Z0-9.\-]{0,9})(?::\s+(.*))?$", line)
        if head:
            cur = head[1]
            if head[2]:
                found[cur].append(head[2])
        elif cur and line.strip().startswith("•"):
            found[cur].append(line.strip().lstrip("• "))
    return found


def support(rows):
    """The bullish ideas as 'house date rating target', one per row."""
    out = []
    for row in rows:
        part = [p.strip() for p in row.split("·")]
        if len(part) > 1 and BULLISH.search(part[1]) and not NOT_BULLISH.search(part[1]):
            target = re.search(r"target \$?([\d,.]+)", row)
            out.append(f"{part[0]} {part[1]}" + (f" ${target[1].rstrip('.')}" if target else ""))
    return out


def known():
    out = set(HEDGES)
    out |= set(load_json(ROOT / "lib/market/banned.json"))
    out |= {p["ticker"] for p in api("/api/portfolio")["positions"]}
    out |= {a["ticker"] for a in api("/api/main-analyst-adds").get("adds", []) if a.get("active")}
    orders = api("/api/portfolio").get("orders") or {}
    out |= {o["ticker"] for o in orders.get("open", []) if o["side"] == "buy"}
    return out


def exhaustion(block):
    bad = []
    for frame in ("daily",):  # weekly Sell counts stopped blocking on 2026-12-19 (playbook TECHNICAL BUY)
        line = re.search(rf"DeMark {frame}:.*", block)
        if not line:
            continue
        nine = re.search(r"SELL setup 9 on \S+ \((\d+) bars ago", line[0])
        if nine and int(nine[1]) <= 4:
            bad.append(f"{frame} Sell 9, {nine[1]} bars ago")
        thirteen = re.search(r"sell countdown 13 completed \S+ \((\d+) bars ago", line[0])
        if thirteen and int(thirteen[1]) < 12:
            bad.append(f"{frame} Sell 13, {thirteen[1]} bars ago")
        counting = re.search(r"sell countdown at (\d+)", line[0])
        if counting and int(counting[1]) >= 11:
            bad.append(f"{frame} Sell countdown at {counting[1]}")
    return bad


def judge(block):
    """('watchlist'|'bench', row) or None."""
    own = re.search(r"close ([\d,.]+).*?SMA50 ([\d,.]+).*?SMA200 ([\d,.]+) (?:not )?rising ([+-][\d.]+)%",
                    block.split("\n")[1])
    atr = re.search(r"ATR14 ([\d.]+)", block)
    if not own or not atr:
        return None
    close, sma50, sma200 = (float(own[i].replace(",", "")) for i in (1, 2, 3))
    atr, slope = float(atr[1]), float(own[4])
    if slope <= 0:
        return None
    kind = "technical" if close > sma50 else "dip"
    # Only the dip-buy needs the close at or above the 200-day; OWN TREND does not.
    under200 = (sma200 - close) / close * 100 if kind == "dip" else 0
    if under200 > NEAR_PCT:
        return None
    stop = re.search(r"rests at ([\d.]+)", block)
    stop = float(stop[1]) if stop else close * 0.9
    high = re.search(r"2y high ([\d.]+)", block)
    high = float(high[1]) if high else close
    fib = [(float(level), name.strip())
           for level, name in re.findall(r"^\s+([\d.]+)\s+-[\d.]+%\s+[\d.]+ ATR\s+(Fib 0\.\d+ .*)$", block, re.M)
           if close - float(level) <= 1.5 * atr]
    risk, room = (close - stop) / close * 100, (high - close) / close * 100
    countdown = re.search(r"DeMark daily:.*sell countdown at (1[12]\+?)", block)
    row = {"close": close, "kind": kind, "stop": round(stop, 2), "riskPct": round(risk, 1),
           "roomPct": round(room, 1), "fib": fib[0][0] if fib else None,
           "sellCountdown": countdown[1] if countdown else None, "slope200": slope}
    blockers = []
    if under200 > 0:
        blockers.append(f"close {under200:.1f}% under the rising 200-day {sma200:.2f}")
    blockers += exhaustion(block)
    if not fib:
        blockers.append("no Fibonacci support within 1.5 ATR")
    if kind == "technical" and room <= risk:
        blockers.append(f"room {room:.1f}% under the {risk:.1f}% risk")
    if not blockers:
        return "watchlist", row
    if len(blockers) == 1:
        return "bench", dict(row, blocker=blockers[0])
    return None


def support_score(rows):
    """2 for a price target, 1 for a second house; a lone list membership scores 0."""
    houses = {re.split(r" \d\d-\d\d", row)[0] for row in rows}
    return (2 if any("$" in row for row in rows) else 0) + (1 if len(houses) > 1 else 0)


def chart_score(row, strength, correlation):
    ratio = row["roomPct"] / row["riskPct"] if row["riskPct"] else 0
    score = 2 if ratio >= 2 else 1 if ratio >= 1 else 0
    score -= 2 if row["sellCountdown"] else 0
    score -= 2 if row["slope200"] < FLAT_SLOPE else 0
    score += 1 if strength is not None and strength > 0 else 0
    score += 1 if correlation is not None and correlation < 0.4 else 0
    return score


def against_market(closes, ticker):
    """(3-month return less SPY's, in points; 3-month correlation with SMH)."""
    series = {t: closes.of(t) for t in (ticker, "SPY", "SMH")}
    days = sorted(set.intersection(*(set(s) for s in series.values())))[-64:]
    if len(days) < 40:
        return None, None
    change = {t: s[days[-1]] / s[days[0]] - 1 for t, s in series.items()}
    daily = {t: [s[b] / s[a] - 1 for a, b in zip(days, days[1:])] for t, s in series.items()}
    return (round(100 * (change[ticker] - change["SPY"]), 1),
            round(statistics.correlation(daily[ticker], daily["SMH"]), 2))


def fired(verdict, close):
    if close is not None and verdict.get("above") is not None and close >= verdict["above"]:
        return True
    if close is not None and verdict.get("below") is not None and close <= verdict["below"]:
        return True
    return bool(verdict.get("after")) and dt.date.today().isoformat() >= verdict["after"]


def due(verdict, rows, close):
    """Why a name may enter the queue, or None while its last verdict stands."""
    if not verdict:
        return "new"
    if verdict["verdict"] == "BUY":
        return "BUY not ordered yet"
    if verdict["verdict"] == "WAIT" and fired(verdict, close):
        return "trigger fired"
    if sorted(rows) != verdict.get("support"):
        return "new report support"
    if (dt.date.today() - dt.date.fromisoformat(verdict["date"])).days >= STALE_DAYS:
        return f"{STALE_DAYS} days since the verdict"
    return None


def load_json(path):
    return json.loads(path.read_text()) if path.exists() else {}


def retire(verdicts, found, today):
    """Split off the REJECTs whose ticker no report in the window mentions:
    (verdicts kept, {ticker: verdict + archivedOn})."""
    gone = {t: dict(v, archivedOn=today) for t, v in verdicts.items()
            if v["verdict"] == "REJECT" and t not in found}
    return {t: v for t, v in verdicts.items() if t not in gone}, gone


def record(argv):
    ap = argparse.ArgumentParser(prog="report-ideas.py verdict")
    ap.add_argument("ticker")
    ap.add_argument("verdict", choices=["BUY", "WAIT", "REJECT"])
    ap.add_argument("--reason", required=True)
    ap.add_argument("--above", type=float)
    ap.add_argument("--below", type=float)
    ap.add_argument("--after")
    a = ap.parse_args(argv)
    if a.verdict == "WAIT" and a.above is None and a.below is None and not a.after:
        ap.error("WAIT needs a trigger: --above, --below or --after")
    if a.after:
        dt.date.fromisoformat(a.after)
    entry = {"verdict": a.verdict, "date": dt.date.today().isoformat(), "reason": a.reason,
             "support": sorted(support(ideas().get(a.ticker, []))),
             "above": a.above, "below": a.below, "after": a.after}
    store = load_json(VERDICTS)
    store[a.ticker] = entry
    VERDICTS.write_text(json.dumps(store, indent=1))
    print(f"{a.ticker}: {a.verdict} recorded")


def main():
    found, skip = ideas(), known()
    bullish = {t: support(rows) for t, rows in found.items()}
    verdicts, retired = retire(load_json(VERDICTS), found, dt.date.today().isoformat())
    if retired:
        VERDICTS.write_text(json.dumps(verdicts, indent=1))
        REJECTS.write_text(json.dumps(load_json(REJECTS) | retired, indent=1))
    archived = load_json(REJECTS)
    todo = sorted(t for t, s in bullish.items()
                  if (s or t in verdicts) and t not in skip and "." not in t)
    reads = {}
    for i in range(0, len(todo), 10):
        out = subprocess.run([sys.executable, str(ROOT / "scripts/chart-read.py"), *todo[i:i + 10]],
                             capture_output=True, text=True, cwd=ROOT).stdout
        for block in out.split("=== ")[1:]:
            reads[block.split()[0]] = block
    lists = {"watchlist": [], "bench": []}
    for ticker, block in reads.items():
        verdict = judge(block)
        if verdict:
            lists[verdict[0]].append(dict(ticker=ticker, support=bullish[ticker], **verdict[1]))
    closes = Closes("1y")
    for row in lists["watchlist"]:
        strength, correlation = against_market(closes, row["ticker"])
        row.update(vsSpy=strength, smhCorr=correlation, chartScore=chart_score(row, strength, correlation),
                   supportScore=support_score(row["support"]))
    closes.save()
    for rows in lists.values():
        rows.sort(key=lambda r: (-r.get("chartScore", 0), -support_score(r["support"]), r["riskPct"]))
    price = {t: float(m[1]) for t, b in reads.items() if (m := re.search(r"close ([\d.]+)", b.split("\n")[1]))}
    waiting = [{"ticker": t, "why": "trigger fired"} for t, v in verdicts.items()
               if t in todo and v["verdict"] == "WAIT" and fired(v, price.get(t))]
    taken = {w["ticker"] for w in waiting}
    for row in lists["watchlist"]:
        why = due(verdicts.get(row["ticker"]), row["support"], row["close"])
        if why and row["ticker"] not in taken | INDEX_FUNDS:
            waiting.append(dict(row, why=why))
    queue = waiting[:QUEUE]
    unpriced = sorted(set(todo) - set(reads))
    BENCH.write_text(json.dumps(dict(lists, queue=queue, unpriced=unpriced), indent=1))

    print(f"## Report ideas screen: {len(found)} tickers with ideas, {len(todo)} bullish and not held/ADD, "
          f"{len(reads)} priced")
    print(f"\n### READY ({len(queue)}): give each a verdict this run")
    for r in queue:
        old = verdicts.get(r["ticker"]) or archived.get(r["ticker"])
        print(f"- {r['ticker']} [{r['why']}]"
              + (f" close {r['close']}, stop {r['stop']} ({r['riskPct']}%), room {r['roomPct']}%, chart score "
                 f"{r.get('chartScore')}, vs SPY 3M {r.get('vsSpy')}, SMH corr {r.get('smhCorr')}; "
                 f"{'; '.join(r['support'][:3])}" if "close" in r else "")
              + (f" | last verdict {old['verdict']} {old['date']}: {old['reason']}" if old else ""))
    for name, rows in lists.items():
        print(f"\n### {name.upper()} ({len(rows)})")
        print("Ticker|Close|Type|Fib|Stop|Risk %|Room %|Sell count|Blocker|Support")
        print("---|---|---|---|---|---|---|---|---|---")
        for r in rows:
            print("|".join(str(x) for x in (
                r["ticker"], r["close"], r["kind"], r["fib"] or "—", r["stop"], r["riskPct"], r["roomPct"],
                r["sellCountdown"] or "—", r.get("blocker", "—"), "; ".join(r["support"][:3]))))
    if unpriced:
        print(f"\nNot priced: {', '.join(unpriced)}")
    if retired:
        print(f"\nRejected ideas archived today (no report in the window): {', '.join(sorted(retired))}")


if __name__ == "__main__":
    record(sys.argv[2:]) if sys.argv[1:2] == ["verdict"] else main()
