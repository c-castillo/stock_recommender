#!/usr/bin/env python3
"""The stored queues in one view: report-idea queue, watchlist and bench, the ADD
bench, the archived names and the archived rejected ideas.   pnpm queues   (no network but the dashboard's ledger)
"""
import datetime as dt
import json
import pathlib
import urllib.request

STORE = pathlib.Path(__file__).resolve().parent.parent / ".whatsapp"
ROOT = STORE.parent


def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def api(path):
    try:
        with urllib.request.urlopen("http://localhost:3000" + path, timeout=10) as r:
            return json.load(r)
    except OSError:
        return None


def trigger(v):
    if not v:
        return "—"
    parts = [f"close > {v['above']}" if v.get("above") else "", f"close < {v['below']}" if v.get("below") else "",
             f"from {v['after']}" if v.get("after") else ""]
    return " / ".join(p for p in parts if p) or "—"


def table(title, header, rows):
    print(f"\n## {title} ({len(rows)})")
    if not rows:
        return
    rows = [header] + [[str(c) for c in r] for r in rows]
    widths = [max(len(r[i]) for r in rows) for i in range(len(header))]
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())


def main():
    banned = load(ROOT / "lib/market/banned.json", {})
    path = STORE / "report-bench.json"
    screen, verdicts = load(path, {}), load(STORE / "report-verdicts.json", {})
    if path.exists():
        print(f"Report-idea screen of {dt.datetime.fromtimestamp(path.stat().st_mtime):%Y-%m-%d %H:%M}")

    def rows(key):
        return [r for r in screen.get(key, []) if r["ticker"] not in banned]

    table("Queue", ["Ticker", "Why", "Verdict", "Trigger"],
          [[r["ticker"], r.get("why", ""), (v := verdicts.get(r["ticker"]) or {}).get("verdict", "—"), trigger(v)]
           for r in rows("queue")])
    table("Watchlist", ["Ticker", "Close", "Stop", "Verdict", "Trigger"],
          [[r["ticker"], r["close"], r["stop"], (v := verdicts.get(r["ticker"]) or {}).get("verdict", "—"), trigger(v)]
           for r in rows("watchlist")])
    table("Bench (one gate short)", ["Ticker", "Close", "Blocker"],
          [[r["ticker"], r["close"], r.get("blocker", "—")] for r in rows("bench")])

    adds, book = api("/api/main-analyst-adds"), api("/api/portfolio")
    if adds is None or book is None:
        print("\n## ADD bench: dashboard not running (pnpm dev)")
    else:
        held = {p["ticker"] for p in book["positions"]}
        table("ADD bench (not held)", ["Ticker", "Added"],
              [[a["ticker"], a.get("addedOn", "")] for a in adds.get("adds", [])
               if a.get("active") and a["ticker"] not in held | set(banned)])

    archive = load(STORE / "bench-archive.json", {})
    table(f"Archived {archive.get('archivedOn', '')}", ["Ticker", "Revive when"],
          [[r["ticker"], r["revive_when"]] for r in archive.get("names", []) if r["ticker"] not in banned])

    rejects = load(STORE / "report-rejects.json", {})
    table("Rejected report ideas (archived)", ["Ticker", "Rejected", "Archived", "Reason"],
          [[t, v["date"], v["archivedOn"], v["reason"]] for t, v in sorted(rejects.items(), key=lambda kv: kv[1]["date"])
           if t not in banned])


if __name__ == "__main__":
    main()
