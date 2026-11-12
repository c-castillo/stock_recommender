#!/usr/bin/env python3
"""Re-read the archived bench names (.whatsapp/bench-archive.json) with chart-read.

Prints, per name, whether OWN TREND now passes, or whether the close is back at/above
a rising 200-day (the DIP-BUY TRACK's first condition), and how far the close is from it.
A name that qualifies is a candidate to bring back: record_main_analyst_add <ticker>.
"""
import json, re, subprocess, sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
arch = json.loads((root / ".whatsapp/bench-archive.json").read_text())
tickers = [n["ticker"] for n in arch["names"] if n["revive_when"] and not n["revive_when"].startswith("never")]
out = subprocess.run([sys.executable, str(root / "scripts/chart-read.py"), *tickers], capture_output=True, text=True).stdout
blocks = re.split(r"^=== ", out, flags=re.M)[1:]
print(f"Archived bench re-read ({len(blocks)} names)\n")
for b in blocks:
    t = b.split(" ")[0]
    trend = re.search(r"OWN TREND (passes|FAILS): (.*)", b)
    s200 = re.search(r"SMA200 ([\d.,]+) · (rising|falling).*?price (above|below) by ([+-][\d.]+)%", b)
    status = "PASSES OWN TREND" if trend and trend.group(1) == "passes" else "fails own trend"
    dip = ""
    if s200:
        dip = f" | 200-day {s200.group(2)}, close {s200.group(3)} by {abs(float(s200.group(4)))}%"
        if s200.group(2) == "rising" and s200.group(3) == "above":
            status += " ★ DIP-BUY BASE (200-day rising, close above)"
    print(f"{t:10} {status}{dip}")
