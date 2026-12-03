#!/usr/bin/env python3
"""Screen the report/PDF ideas against the entry rules, and keep a bench of them.

  python3 scripts/report-ideas.py > .whatsapp/reports/TODAY.ideas.md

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
import collections
import json
import re
import subprocess
import sys
from pathlib import Path

from marketdata import HEDGES, api

ROOT = Path(__file__).resolve().parent.parent
BENCH = ROOT / ".whatsapp/report-bench.json"
BULLISH = re.compile(r"Overweight|\bOW\b|\bBuy\b|Outperform|Top Pick", re.I)
NOT_BULLISH = re.compile(r"cautious|Removed|Underweight|Negative", re.I)
NEAR_PCT = 3.0  # how far under an average still counts as bench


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
    out |= {p["ticker"] for p in api("/api/portfolio")["positions"]}
    out |= {a["ticker"] for a in api("/api/main-analyst-adds").get("adds", []) if a.get("active")}
    return out


def exhaustion(block):
    bad = []
    for frame in ("daily", "weekly"):
        line = re.search(rf"DeMark {frame}:.*", block)
        if not line:
            continue
        nine = re.search(r"SELL setup 9 on \S+ \((\d+) bars ago", line[0])
        if nine and int(nine[1]) <= 4:
            bad.append(f"{frame} Sell 9, {nine[1]} bars ago")
        thirteen = re.search(r"sell countdown 13 completed \S+ \((\d+) bars ago", line[0])
        if thirteen and int(thirteen[1]) < 12:
            bad.append(f"{frame} Sell 13, {thirteen[1]} bars ago")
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
    under200 = (sma200 - close) / close * 100
    if under200 > NEAR_PCT:
        return None
    kind = "technical" if close > sma50 else "dip"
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
           "sellCountdown": countdown[1] if countdown else None}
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


def main():
    found, skip = ideas(), known()
    bullish = {t: support(rows) for t, rows in found.items()}
    todo = sorted(t for t, s in bullish.items() if s and t not in skip and "." not in t)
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
    for rows in lists.values():
        rows.sort(key=lambda r: (-len(r["support"]), r["riskPct"]))
    unpriced = sorted(set(todo) - set(reads))
    BENCH.write_text(json.dumps(dict(lists, unpriced=unpriced), indent=1))

    print(f"## Report ideas screen: {len(found)} tickers with ideas, {len(todo)} bullish and not held/ADD, "
          f"{len(reads)} priced")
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


if __name__ == "__main__":
    main()
