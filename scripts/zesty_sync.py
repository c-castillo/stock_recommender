#!/usr/bin/env python3
"""Sync the Zesty book into the dashboard, the claude.ai connector first.

  python3 scripts/zesty_sync.py          # connector, or the web login when it was not read
  python3 scripts/zesty_sync.py --web    # the web login only

A script cannot call the connector: only the Claude session can. So the session
calls its four read tools first,

  get_positions {market: us}, get_balance {market: us},
  get_orders {market: us, status: pending}, get_orders {market: us, status: all}

and this takes their answers, word for word, from the session's own transcript
(CLAUDE_CODE_SESSION_ID) and posts them to the dashboard. An answer counts for
15 minutes, and not after a later order was confirmed or cancelled. When one is
missing, the dashboard logs in to Zesty's website instead, and says so.
"""
import datetime as dt
import glob
import json
import os
import re
import sys
import urllib.error

from marketdata import api

TOOL = "mcp__claude_ai_Zesty__"
MAX_AGE = dt.timedelta(minutes=15)
CLAUDE = os.path.realpath(os.path.expanduser("~/.claude"))
SAVED = re.compile(r"(/\S+/tool-results/[^\s\"]+)")


def answer(content):
    """A tool result as JSON. A long one is a note naming the file it was saved to."""
    text = content if isinstance(content, str) else "".join(b.get("text", "") for b in content or [])
    try:
        return json.loads(text)
    except ValueError:
        m = SAVED.search(text)
        path = os.path.realpath(m.group(1).rstrip(".")) if m else ""
        if not path.startswith(CLAUDE + os.sep):
            return None
        try:
            with open(path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        if isinstance(data, list) and data and isinstance(data[0], dict) and data[0].get("type") == "text":
            return answer(data)
        return data


def calls(lines):
    """[(time, tool, input, answer)] of the connector calls that succeeded, in order."""
    asked, out = {}, []
    for line in lines:
        if TOOL not in line and "tool_result" not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not row.get("timestamp"):  # an "api-request-blob" row: an untimed copy of a message already in the file
            continue
        content = (row.get("message") or {}).get("content")
        for b in content if isinstance(content, list) else []:
            if b.get("type") == "tool_use" and str(b.get("name")).startswith(TOOL):
                asked[b["id"]] = (b["name"][len(TOOL):], b.get("input") or {})
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in asked and not b.get("is_error"):
                name, given = asked[b["tool_use_id"]]
                at = dt.datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
                out.append((at, name, given, b.get("content")))
    return out


def payload(lines, now=None):
    """(the body to post, None) or (None, what is missing)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    made = calls(lines)
    changed = [at for at, name, _, _ in made if "confirm" in name or name == "cancel_order"]
    since = max([now - MAX_AGE] + changed)
    got = {}
    for at, name, given, content in made:
        if at <= since or given.get("market") != "us" or given.get("symbol"):
            continue
        key = f"orders_{given.get('status', 'all')}" if name == "get_orders" else name
        if key not in ("get_positions", "get_balance", "orders_pending", "orders_all"):
            continue
        data = answer(content)
        if not isinstance(data, dict):
            continue
        if key == "orders_all":  # one or more pages; the newest copy of an order wins in the app
            got[key] = (data.get("data") or data.get("items") or []) + got.get(key, [])
        elif key == "get_balance":
            got[key] = data
        else:
            got[key] = data.get("items", data.get("data"))
    missing = [k for k in ("get_positions", "get_balance", "orders_pending", "orders_all") if got.get(k) is None]
    if missing:
        return None, ", ".join(missing)
    return {"positions": got["get_positions"], "balance": got["get_balance"],
            "openOrders": got["orders_pending"], "closedOrders": got["orders_all"]}, None


def transcript():
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if not re.fullmatch(r"[\w-]+", sid):
        return []
    found = glob.glob(os.path.join(CLAUDE, "projects", "*", f"{sid}.jsonl"))
    if not found:
        return []
    with open(found[0], errors="replace") as f:
        return f.readlines()


def sync(web=False):
    """(the dashboard's answer, notes). Raises when the web login fails too."""
    notes = []
    if not web:
        body, missing = payload(transcript())
        if body:
            try:
                res = api("/api/portfolio/sync-zesty", body, timeout=60)
                if res.get("history_gap"):
                    notes.append("the order history page reaches no order on record: call get_orders with status all "
                                 "and the nextToken, then sync again")
                return res, notes
            except urllib.error.HTTPError as e:
                notes.append(f"the connector's answer was refused ({e.read().decode('utf-8', 'replace')[:160]}): used the web login")
            except Exception as e:
                notes.append(f"the connector's answer could not be stored ({e}): used the web login")
        else:
            notes.append(f"the connector was not read in the last 15 minutes ({missing}): used the web login")
    return api("/api/portfolio/sync-zesty", method="POST", timeout=240), notes


def main():
    try:
        res, notes = sync("--web" in sys.argv)
    except urllib.error.HTTPError as e:
        sys.exit(f"Zesty sync failed ({e.code}): {e.read().decode('utf-8', 'replace')[:200]}")
    for n in notes:
        print(f"NOTE: {n}")
    print(f"Zesty synced from the {res.get('source')}: {res['imported']} positions, cash ${res.get('cash_balance') or 0:,.2f}, "
          f"buying power ${res.get('buying_power') or 0:,.2f}, {len(res.get('open_orders') or [])} open orders")


if __name__ == "__main__":
    main()
