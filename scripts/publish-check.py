#!/usr/bin/env python3
"""Check a report's numbers against the market and the book, then publish it.

  python3 scripts/publish-check.py 2026-10-14            # check only
  python3 scripts/publish-check.py 2026-10-14 --publish  # check, back up, publish, verify

Reads `.whatsapp/reports/<date>.{md,json,orders.json}`. The checks are the
same every night, which is the point of having them in a script:

  shape      every row has a ticker, BUY|SELL|HOLD, a numeric confidence and a reasoning;
             a HOLD of a held ticker starts "HOLD N sh = $X — " (the phone page lists the book from it)
  prices     a BUY's or a held SELL's entry price is within 2% of the market
  amounts    shares × price matches the $ the order states, within 2%
  book       no sale for more shares than are held; buys fit in buying power;
             every held ticker has a row
  earnings   no discretionary SELL of a name whose results fall within three
             sessions (a fired stop or a must-fill rule sale still goes). A BUY
             is not blocked by a results date: its date is printed as a note
  risk       no BUY loses more than the risk budget between its entry and its stop
  trend      no BUY (an ADD included) of a name whose last close is not above its
             50-day average or whose 200-day average is not rising (OWN TREND);
             a row marked DIP-BUY TRACK is judged on the 200-day alone: rising,
             and under the close
  discipline no BUY of a leveraged long fund, no new stop more than 10% under
             the entry, and every held long more than 10% under its cost is sold
             (or trimmed, when the row says it is an ACTIVE or AGING ADD)
  lock       every held winner's row has a stop at or above its PROFIT LOCK level,
             unless the row sells it
  adds       a BUY of a held name passes ADD TO HELD (add-check.py), and a name it
             flags has a BUY or says "ADD blocked:"
  ideas      at most two BUYs of new names from the report-idea screen
  orders     the orders file agrees with the rows, and a sale that must fill is
             priced to fill
  gate       while SPY closes at or under its 200-day (THE MARKET GATE) no BUY of
             anything but the SPY core and hedges, and every resting BUY limit of
             another name is in the orders file as a cancel
  core       the money this report's orders leave idle is not over 5% of the book
             plus one share of the core: it goes into the core (THE SPY CORE).
             While THE RESERVE is open (core.py), the orders file's "reserved"
             buys are not idle, and the core order may not spend them

Options:
  --waive=NOK,SMCI  the user chose to sell these into their results: their earnings
                    failures become notes, and the run says so in the report
  --waive-price=KORU  the user chose to buy these at a limit priced off the pre-market
                    print: their price, amount and stop-cap failures, measured from
                    the last close, become notes
  --reprice         re-price every must-fill sale 0.5% under the live price in the
                    orders file, the rows and the report before checking (an
                    intraday run, where prices move between writing and publishing)

A failed check prints FAIL and nothing is published (exit code 1). `--publish`
then backs up the live recommendations, replaces them, verifies the dashboard
took them and saves the book snapshot for tomorrow's diff.
"""
import datetime as dt
import importlib.util
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import levels  # noqa: E402
from marketdata import COMMISSION, CORE, CORE_BUFFER, RESERVE_NAME_MAX, Closes, HEDGES, OUTSIDE_RULES, REPORTS, RISK_PER_POSITION, ROOT, UNDERLYING, api, load

_adds = importlib.util.spec_from_file_location(
    "add_check", os.path.join(os.path.dirname(os.path.abspath(__file__)), "add-check.py"))
add_check = importlib.util.module_from_spec(_adds)
_adds.loader.exec_module(add_check)
import core  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "chart_read", os.path.join(os.path.dirname(os.path.abspath(__file__)), "chart-read.py"))
chart_read = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chart_read)

HELD_ROW = re.compile(r"^HOLD\s+[\d,.]+\s*sh\s*=\s*\$")
MONEY = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)")
# An order row may lead with "Not held — " (a buy of a new name); the order follows it.
ORDER = re.compile(r"^(?:Not held\s*[—-]\s*)?(BUY|SELL)\s+([\d,.]+)\s*sh\s*[≈=~]\s*\$\s*([\d,]+(?:\.\d+)?)")
ETFS = {"SMH", "SOXX", "SPY", "QQQ", "IGV", "GLD", "SLV", "TLT", "XLK", "XLC", "XLY", "XLF", "XLE", "XLI",
        "XLB", "XLU", "XLP", "XLV", "XLRE", "IBIT", "EWY", "UUP", "KORU", "RSP", CORE}
# THE SPY CORE: idle money over this share of the book (plus one share) is not left in cash.
CORE_IDLE_MAX = 0.05
# A sale the rules require is priced under the last price so that it fills.
MUST_FILL_DISCOUNT = 0.005
# LOSS DISCIPLINE in the playbook: the most a long may lose from its cost.
MAX_LOSS = 0.10
# Leveraged long funds: never bought (217 closed trades, profit factor 0.23, −$20.5k in
# the journal). The list is the ones the groups and the journal have named, not every
# such fund: the playbook states the rule, this catches the known ones.
LEVERAGED_LONG = {
    "UXRP", "XRPT", "XXRP", "ETHU", "ETHT", "SOLT", "SOLX", "BITX", "BITU", "MSTU", "MSTX", "CONL", "CONX",  # crypto
    "SNDU", "RAM", "NVDL", "NVDU", "TSLL", "MUU", "AMDL", "SMCX", "PLTU", "RIOX", "IREX", "CLSX", "MRAL",  # single stock
    "KORU", "SOXL", "TQQQ", "UPRO", "SPXL", "TECL", "FNGU", "LABU", "USD", "QLD", "SSO",  # country, sector, index
}
# OWN TREND in the playbook: bars for the 200-day average and its reading 20 sessions back.
TREND_BARS = 220


def first_money(text):
    m = MONEY.search(text or "")
    return float(m.group(1).replace(",", "")) if m else None


def check_shape(recs, held=()):
    bad = []
    if not recs:
        return ["no recommendations"]
    for r in recs:
        t = r.get("ticker") or "?"
        if not r.get("ticker"):
            bad.append("a row has no ticker")
        if r.get("action") not in ("BUY", "SELL", "HOLD"):
            bad.append(f"{t}: action is {r.get('action')!r}")
        if not isinstance(r.get("confidence"), (int, float)):
            bad.append(f"{t}: confidence is not a number")
        if not isinstance(r.get("reasoning"), str) or not r["reasoning"].strip():
            bad.append(f"{t}: no reasoning")
        elif r.get("action") == "HOLD" and t in held and not HELD_ROW.match(r["reasoning"]):
            bad.append(f"{t}: a held HOLD row must start \"HOLD N sh = $X — \"")
    return bad


def check_prices(recs, held, prices):
    bad = []
    for r in recs:
        t = r["ticker"]
        if r["action"] == "HOLD" or (r["action"] == "SELL" and t not in held):
            continue
        entry, px = first_money(r.get("entryPrice")), prices.get(t)
        if entry is None:
            bad.append(f"{t}: {r['action']} with no $ entry price")
        elif px and abs(entry / px - 1) > 0.02:
            bad.append(f"{t}: entry ${entry:,.2f} is {100 * (entry / px - 1):+.1f}% from the market's ${px:,.2f}")
    return bad


def check_amounts(recs):
    bad = []
    for r in recs:
        m = ORDER.match(r.get("reasoning") or "")
        entry = first_money(r.get("entryPrice"))
        if not m or not entry:
            continue
        shares, stated = float(m.group(2).replace(",", "")), float(m.group(3).replace(",", ""))
        if stated and abs(shares * entry / stated - 1) > 0.02:
            bad.append(f"{r['ticker']}: {shares:g} sh × ${entry:,.2f} = ${shares * entry:,.0f}, the row says ${stated:,.0f}")
    return bad


def order_rows(recs):
    """(ticker, side, shares, entry) for the rows that are orders."""
    out = []
    for r in recs:
        m = ORDER.match(r.get("reasoning") or "")
        if m:
            out.append((r["ticker"], m.group(1), float(m.group(2).replace(",", "")), first_money(r.get("entryPrice"))))
    return out


def freed_by_cancels(orders, resting):
    """What the broker holds back for the resting buys this report cancels."""
    cancelled = {o.get("orderId") for o in orders if o.get("type") == "cancel"}
    return sum((o.get("qty") or 0) * (o.get("limitPrice") or 0) for o in resting
               if o.get("side") == "buy" and o.get("id") in cancelled)


def check_book(recs, held, power, orders=(), resting=()):
    bad = []
    rows = order_rows(recs)
    for t, side, shares, _ in rows:
        if side == "SELL" and shares > held.get(t, 0) + 1e-6:
            bad.append(f"{t}: SELL {shares:g} sh but {held.get(t, 0):g} are held")
    if power is not None:
        power += freed_by_cancels(orders, resting)
    sold = sum(s * (e or 0) for _, side, s, e in rows if side == "SELL")
    bought = sum(s * (e or 0) for _, side, s, e in rows if side == "BUY")
    if power is not None and bought > power + sold + 1:
        bad.append(f"buys cost ${bought:,.0f}: buying power is ${power:,.0f} plus ${sold:,.0f} from this report's sales")
    missing = sorted(set(held) - {r["ticker"] for r in recs})
    if missing:
        bad.append("held with no row: " + ", ".join(missing))
    return bad


def sessions_until(day, today):
    """Trading days from today up to `day`, weekends skipped (holidays are not known)."""
    n, d = 0, today
    while d < day:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


# NO SALE INTO ITS OWN RESULTS (the playbook): no discretionary SELL in the three
# sessions before a print. A BUY is not blocked (the user dropped that half on
# 2026-11-11); its results date is only reported.
NO_SALE_SESSIONS = 3


def discretionary_sales(orders):
    """Sell limits that are an opinion on price: not a fired stop or another rule sale."""
    return sorted({o["ticker"] for o in orders if o.get("side") == "sell" and o.get("type") == "limit"
                   and not o.get("stopTriggered") and not o.get("mustFill")})


def check_earnings(recs, held, calendar, today, orders=()):
    """`calendar` is {ticker: (date, when, eps)} for the BUY and sold names, or None when it could not be read."""
    bad, notes = [], []
    buys = [r["ticker"] for r in recs if r["action"] == "BUY" and ORDER.match(r.get("reasoning") or "")]
    sales = [t for t in discretionary_sales(orders) if t not in ETFS | HEDGES]
    if not buys and not sales:
        return bad, notes
    if calendar is None:
        if sales:
            bad.append("the earnings calendar could not be read: a discretionary SELL cannot be checked against its results date")
        if buys:
            notes.append("the earnings calendar could not be read: results dates of the BUYs unknown (" + ", ".join(buys) + ")")
        return bad, notes

    def ahead(t):
        """Sessions to a print that is not out yet, or None when there is none to wait for."""
        day, when = (calendar.get(t) or (None, None))[:2]
        if day is None:
            return None, None
        away = sessions_until(day, today)
        # A print before today's open is already out: the run decides on it.
        if away == 0 and when == "before the open":
            return None, day
        return away, day

    for t in buys:
        away, day = ahead(t)
        if day is None:
            notes.append(f"{t}: no results in the next 21 days")
        elif away is None:
            notes.append(f"{t}: results out before today's open ({day:%a %d-%m})")
        else:
            notes.append(f"{t}: results on {day:%a %d-%m}, {away} sessions away")
    for t in sales:
        away, day = ahead(t)
        if away is not None and away <= NO_SALE_SESSIONS:
            bad.append(f"{t}: discretionary SELL {away} session(s) before its results on {day:%a %d-%m}; "
                       "only a rule sale (stopTriggered or mustFill) may go before the print")
    return bad, notes


def check_risk(recs, total):
    bad = []
    if not total:
        return bad
    budget = total * RISK_PER_POSITION
    for r in recs:
        m = ORDER.match(r.get("reasoning") or "")
        if not m or m.group(1) != "BUY" or r["ticker"] in OUTSIDE_RULES:
            continue
        shares, entry, stop = float(m.group(2).replace(",", "")), first_money(r.get("entryPrice")), first_money(r.get("stopLoss"))
        if not entry or not stop:
            bad.append(f"{r['ticker']}: BUY with no stop level to size it against")
        elif stop < entry and shares * (entry - stop) > budget * 1.1:
            bad.append(f"{r['ticker']}: {shares:g} sh lose ${shares * (entry - stop):,.0f} at the ${stop:,.2f} stop; "
                       f"the budget is ${budget:,.0f} ({100 * RISK_PER_POSITION:.2f}% of the book), "
                       f"{int(budget // (entry - stop))} sh")
    return bad


# New names taken from the report-idea screen (report-ideas.py) in one run.
MAX_REPORT_NAMES = 2


def check_banned(recs, orders, banned):
    """Tickers the user banned: never bought, by a row or by an order."""
    names = {t for t, side, _, _ in order_rows(recs) if side == "BUY"}
    names |= {o["ticker"] for o in orders if o.get("side") == "buy"}
    return [f"{t}: BUY of a banned ticker ({banned[t]})" for t in sorted(names & set(banned))]


def check_report_names(recs, held, screened):
    names = sorted({t for t, side, _, _ in order_rows(recs) if side == "BUY" and t in screened and t not in held})
    if len(names) > MAX_REPORT_NAMES:
        return [f"{len(names)} new names from the report ideas ({', '.join(names)}): the limit is {MAX_REPORT_NAMES} a run"]
    return []


def screened_names():
    data = load(os.path.join(ROOT, ".whatsapp", "report-bench.json"), {}) or {}
    return {r["ticker"] for key in ("queue", "watchlist", "bench") for r in data.get(key, [])}


def check_trend(recs, bars):
    """OWN TREND: every BUY order's name closed above its 50-day average and has a
    rising 200-day. `bars` is {ticker: {iso date: close}}; a name with no bars, or
    too few for a 200-day slope, is not a pass. A young US listing of a foreign
    stock (UNDERLYING) takes the 200-day slope from the original share, whose
    bars are in `bars` under the original's symbol; its 50-day is its own."""
    bad = []
    for r in recs:
        m = ORDER.match(r.get("reasoning") or "")
        t = r["ticker"]
        if not m or m.group(1) != "BUY" or t in OUTSIDE_RULES:
            continue
        b = bars.get(t) or {}
        c = [b[d] for d in sorted(b)]
        long = c  # the series the 200-day slope is read from
        if len(c) < TREND_BARS and t in UNDERLYING and len(c) >= 50:
            u = bars.get(UNDERLYING[t]) or {}
            long = [u[d] for d in sorted(u)]
        if len(long) < TREND_BARS:
            bad.append(f"{t}: BUY with {len(long)} sessions of history, under the {TREND_BARS} a 200-day slope needs (OWN TREND)")
            continue
        m50, m200, was = sum(c[-50:]) / 50, sum(long[-200:]) / 200, sum(long[-220:-20]) / 200
        if "DIP-BUY TRACK" in (r.get("reasoning") or ""):
            # The dip-buy track: under the 50-day is the point; the 200-day must rise and hold the close.
            if m200 <= was:
                bad.append(f"{t}: DIP-BUY TRACK with a 200-day that is not rising ({100 * (m200 / was - 1):+.2f}% in 20 sessions)")
            if c[-1] < m200:
                bad.append(f"{t}: DIP-BUY TRACK with the close ${c[-1]:,.2f} under its 200-day ${m200:,.2f}: a broken trend, not a dip")
            continue
        if c[-1] <= m50:
            bad.append(f"{t}: BUY with the close ${c[-1]:,.2f} not above its 50-day ${m50:,.2f} (OWN TREND)")
        if m200 <= was:
            bad.append(f"{t}: BUY with a 200-day that is not rising ({100 * (m200 / was - 1):+.2f}% in 20 sessions) (OWN TREND)")
    return bad


def check_discipline(recs, positions, prices, orders=()):
    bad = []
    cost = {p["ticker"]: p.get("avg_cost") for p in positions}
    for o in orders:
        c = cost.get(o["ticker"])
        if o["side"] == "sell" and o.get("type") == "stop" and o.get("stopPrice") and c and o["ticker"] not in OUTSIDE_RULES \
                and o["stopPrice"] < c * (1 - MAX_LOSS) - 0.01 and (prices.get(o["ticker"]) or 0) > c * (1 - MAX_LOSS):
            bad.append(f"{o['ticker']}: the ${o['stopPrice']:,.2f} stop is under 90% of the ${c:,.2f} cost (${c * (1 - MAX_LOSS):,.2f})")
    rows = order_rows(recs)
    for r in recs:
        m = ORDER.match(r.get("reasoning") or "")
        if not m or m.group(1) != "BUY":
            continue
        if r["ticker"] in LEVERAGED_LONG:
            bad.append(f"{r['ticker']}: BUY of a leveraged long fund")
        entry, stop = first_money(r.get("entryPrice")), first_money(r.get("stopLoss"))
        if r["ticker"] not in OUTSIDE_RULES and entry and stop and stop < entry * (1 - MAX_LOSS) - 0.01:
            bad.append(f"{r['ticker']}: stop ${stop:,.2f} is {100 * (1 - stop / entry):.1f}% under the entry; the cap is 10%")
        if "DIP-BUY TRACK" in (r.get("reasoning") or "") and entry:
            # The dip-buy track's stop is the loss floor: 90% of the entry, not a tighter level stop.
            floor = (1 - MAX_LOSS) * entry
            checks = [("stop", stop)]
            # A buy that opens a position carries its stop (attachStop); an add to a held name does not.
            checks += [("attached stop", o.get("attachStop")) for o in orders
                       if o.get("ticker") == r["ticker"] and o.get("side") == "buy"
                       and (o.get("attachStop") is not None or r["ticker"] not in cost)]
            for what, level in checks:
                if not isinstance(level, (int, float)) or not (0.99 * floor <= level <= 1.01 * floor):
                    shown = "missing" if not isinstance(level, (int, float)) else f"${level:,.2f}"
                    bad.append(f"{r['ticker']}: DIP-BUY TRACK {what} {shown} is not the 90% floor "
                               f"(${floor:,.2f} on a ${entry:,.2f} entry)")
    sold = {t for t, side, _, _ in rows if side == "SELL"}
    reason = {r["ticker"]: r.get("reasoning") or "" for r in recs}
    for p in positions:
        t, cost = p["ticker"], p.get("avg_cost")
        px = prices.get(t) or p.get("current_price")
        if t in OUTSIDE_RULES or not cost or not px or px >= cost * (1 - MAX_LOSS) or t in sold:
            continue
        if re.search(r"\b(ACTIVE|AGING) ADD\b", reason.get(t, "")):
            continue
        bad.append(f"{t}: {100 * (px / cost - 1):.1f}% from its ${cost:,.2f} cost with no SELL row (LOSS DISCIPLINE)")
    return bad


def check_stop_exit(orders, positions, prices, resting=(), waived=()):
    """THE STOP IS THE EXIT: no discretionary SELL of a held long that is losing money, still above
    its resting stop and inside the 10% loss cap. Rule sales (stopTriggered or mustFill) go."""
    bad = []
    held = {p["ticker"]: p for p in positions}
    stops = {}
    for o in resting:
        if o.get("side") == "sell" and o.get("type") == "stop" and o.get("stopPrice"):
            stops[o["ticker"]] = max(stops.get(o["ticker"], 0), o["stopPrice"])
    for o in orders:
        t = o.get("ticker")
        if o.get("side") != "sell" or o.get("type") == "stop" or o.get("stopTriggered") or o.get("mustFill"):
            continue
        p = held.get(t)
        if not p or t in OUTSIDE_RULES or t in waived or not p.get("avg_cost"):
            continue
        cost = p["avg_cost"]
        px = prices.get(t) or p.get("current_price")
        if not px or px >= cost or px <= cost * (1 - MAX_LOSS) or px <= stops.get(t, 0):
            continue
        at = f", above its ${stops[t]:,.2f} stop" if t in stops else ""
        bad.append(f"{t}: discretionary SELL of a long {100 * (1 - px / cost):.1f}% under its cost{at} and inside the "
                   "10% cap; the stop is the exit (use --waive-sale only when the user asks for the sale)")
    return bad


def check_lock(recs, positions, bars, closed, waived=()):
    """PROFIT LOCK: `bars` is {ticker: [(date, high, low, close)]}."""
    bad = []
    rows = {r["ticker"]: r for r in recs}
    sold = {t for t, side, _, _ in order_rows(recs) if side == "SELL"}
    for p in positions:
        t = p["ticker"]
        if t in OUTSIDE_RULES or t in sold or t in waived or not p.get("shares"):
            continue
        if not bars.get(t):
            if p.get("avg_cost"):
                bad.append(f"{t}: no bars to check its PROFIT LOCK")
            continue
        lock = levels.lock_for(p, bars[t], closed)
        stop = first_money((rows.get(t) or {}).get("stopLoss"))
        if lock and (not stop or stop < lock - 0.01):
            shown = f"${stop:,.2f}" if stop else "missing"
            bad.append(f"{t}: stop {shown} is under its PROFIT LOCK ${lock:,.2f}")
    return bad


def check_adds(recs, held, signals):
    """ADD TO HELD: a BUY of a held name is one scripts/add-check.py allows, and
    a name it flags has a BUY or says "ADD blocked:" and why."""
    bad = []
    rows = {r["ticker"]: r for r in recs}
    bought = {t for t, side, _, _ in order_rows(recs) if side == "BUY"}
    for t, (n, text) in signals.items():
        if t in bought and not n:
            bad.append(f"{t}: BUY of a held name ADD TO HELD blocks ({text})")
        if n and t in held and t not in bought and "ADD blocked:" not in (rows.get(t) or {}).get("reasoning", ""):
            bad.append(f"{t}: ADD TO HELD signals {n} sh and the row has no BUY and no 'ADD blocked:'")
    return bad


def held_bars(positions):
    out = {}
    for p in positions:
        if p["ticker"] not in OUTSIDE_RULES:
            try:
                out[p["ticker"]] = chart_read.bars(p["ticker"], "1d")
            except Exception as e:
                print(f"  {p['ticker']}: no bars ({e})", file=sys.stderr)
    return out


def check_gate(recs, orders, gate, resting=()):
    """THE MARKET GATE: while SPY closes at or under its 200-day, nothing is
    bought but the core and hedges, and resting buys of other names go."""
    if not gate or not gate["on"]:
        return []
    why = f"SPY ${gate['close']:,.2f} is under its 200-day ${gate['sma200']:,.2f} (THE MARKET GATE)"
    bad = [f"{t}: BUY while {why}" for t, side, _, _ in order_rows(recs) if side == "BUY" and t not in OUTSIDE_RULES]
    bad += [f"{o['ticker']}: buy order while {why}" for o in orders
            if o.get("side") == "buy" and o.get("type") != "cancel" and o["ticker"] not in OUTSIDE_RULES
            and not any(b.startswith(o["ticker"] + ":") for b in bad)]
    cancelled = {o.get("orderId") for o in orders if o.get("type") == "cancel"}
    for o in resting:
        if o.get("side") == "buy" and o["ticker"] not in OUTSIDE_RULES and o.get("id") not in cancelled:
            bad.append(f"{o['ticker']}: resting BUY {o.get('qty') or 0:g} at ${o.get('limitPrice') or 0:,.2f} is not cancelled "
                       f"while {why}; add {{\"type\": \"cancel\", \"orderId\": \"{o.get('id')}\"}}")
    return bad


def check_reserve(recs, reserved, gate, held, total):
    """THE RESERVE: ($ set aside for pre-sized buys that only the gate blocks, failures)."""
    if not reserved:
        return 0.0, []
    if not gate or not gate.get("reserve"):
        return 0.0, ["cash is reserved while THE RESERVE is closed (scripts/core.py): it goes into the core"]
    rows = {r["ticker"]: r.get("reasoning") or "" for r in recs}
    cash, bad, seen = 0.0, [], set()
    for x in reserved:
        t, qty, price = x.get("ticker"), x.get("qty") or 0, x.get("price") or 0
        if t in seen:
            bad.append(f"{t}: reserved twice")
        elif t in held or t in OUTSIDE_RULES:
            bad.append(f"{t}: reserved, but only a new name can be")
        elif "MARKET GATE" not in rows.get(t, ""):
            bad.append(f"{t}: reserved, but its row does not say the MARKET GATE blocks it")
        elif qty <= 0 or price <= 0 or qty * price > RESERVE_NAME_MAX * total + price:
            bad.append(f"{t}: reserved {qty:g} sh at ${price:,.2f} is not a size over 0 and up to {100 * RESERVE_NAME_MAX:.0f}% of the book")
        else:
            cash += qty * price * (1 + COMMISSION)
        seen.add(t)
    return cash, bad


def check_core(recs, orders, power, total, price, resting=(), reserved=(), gate=None, held=()):
    """THE SPY CORE: what this report leaves idle goes into the core, less THE RESERVE."""
    if power is None or not total or not price:
        return []
    rows = order_rows(recs)
    sold = sum(s * (e or 0) for _, side, s, e in rows if side == "SELL")
    bought = sum(s * (e or 0) for _, side, s, e in rows if side == "BUY")
    # A resting buy the report cancels frees what the broker held back for it.
    freed = freed_by_cancels(orders, resting)
    aside, bad = check_reserve(recs, reserved, gate, held, total)
    if bad:
        return bad
    idle = power + sold + freed - bought - CORE_BUFFER * total - aside
    if aside and idle < -price and any(t == CORE and side == "BUY" for t, side, _, _ in rows):
        return [f"the {CORE} order spends ${-idle:,.0f} of the ${aside:,.0f} reserved: buy fewer shares (THE RESERVE)"]
    if idle > CORE_IDLE_MAX * total + price:
        return [f"${idle:,.0f} left idle ({100 * idle / total:.1f}% of the book): BUY {int(idle // price)} sh {CORE} "
                f"(THE SPY CORE; scripts/core.py)"]
    return []


def check_orders(recs, orders, held, prices):
    bad = []
    rows = {(t, side.lower()): s for t, side, s, _ in order_rows(recs)}
    listed = {(o["ticker"], o["side"]): o for o in orders if o.get("source") != "stop" and o.get("type") != "cancel"}
    for key, shares in rows.items():
        o = listed.get(key)
        if not o:
            bad.append(f"{key[1].upper()} {shares:g} {key[0]} is in the report but not in the orders file")
        elif abs(o["qty"] - shares) > 1e-6:
            bad.append(f"{key[0]}: the report says {shares:g} sh, the orders file {o['qty']:g}")
    for key in listed:
        if key not in rows:
            bad.append(f"{key[1].upper()} {key[0]} is in the orders file but is not an order row of the report")
    sells = {}
    for o in orders:
        if o.get("type") == "cancel":
            if not o.get("orderId"):
                bad.append(f"{o['ticker']}: a cancel with no orderId (the broker's id of the resting order)")
            continue
        # Every order goes to Zesty through the connector, which has no buy-stop
        # and no way to hold a condition watched at the open.
        if o["side"] == "buy" and o.get("type") != "limit":
            bad.append(f"{o['ticker']}: a {o.get('type')} buy cannot be placed through the connector; "
                       f"wait for a close above the level and issue a limit (the playbook's EVERY ORDER IS ONE THE AGENT CAN PLACE)")
        if o["side"] == "sell" and o.get("type") not in ("limit", "stop", "trailing_stop"):
            bad.append(f"{o['ticker']}: a {o.get('type')} sale cannot be placed through the connector")
        if re.search(r"by hand|in the Zesty app|\bopens? (under|over|above|below)|do not chase", o.get("condition") or "", re.I):
            bad.append(f"{o['ticker']}: the condition \"{o['condition']}\" needs someone to watch or place it; "
                       f"make it a standing conditional instead")
        if o["side"] == "sell":
            sells.setdefault(o["ticker"], []).append(o)
        px = prices.get(o["ticker"])
        if o.get("mustFill") and o["side"] == "sell" and o.get("limitPrice") and px and o["limitPrice"] > px * (1 - MUST_FILL_DISCOUNT / 2):
            bad.append(f"{o['ticker']}: a sale that must fill is priced at ${o['limitPrice']:,.2f}, not under the market's "
                       f"${px:,.2f}: it expires unfilled if the stock opens lower")
    for t, group in sells.items():
        if not any(o.get("waitsFor") for o in group) and t not in held:
            bad.append(f"{t}: the orders file sells a ticker that is not held")
    return bad


def reprice(date, data, orders):
    """Move every must-fill sale to 0.5% under the live price, in the orders file,
    the row's reasoning and the report, and save all three. Returns what moved."""
    sales = [o for o in orders if o.get("mustFill") and o["side"] == "sell" and o.get("limitPrice")]
    if not sales:
        return []
    prices = api("/api/prices?tickers=" + ",".join(sorted({o["ticker"] for o in sales}))).get("prices", {})
    md_path = os.path.join(REPORTS, f"{date}.md")
    md = open(md_path).read()
    moved = []
    for o in sales:
        px = prices.get(o["ticker"])
        if not px:
            continue
        new = int(px * (1 - MUST_FILL_DISCOUNT) * 100) / 100
        old = o["limitPrice"]
        if old <= px * (1 - MUST_FILL_DISCOUNT / 2):
            continue  # already under the market: leave it as written
        o["limitPrice"] = new
        before, after = f"limit ${old:,.2f}", f"limit ${new:,.2f}"
        for r in data["recommendations"]:
            if r["ticker"] == o["ticker"]:
                r["reasoning"] = r["reasoning"].replace(before, after)
        md = md.replace(before, after)
        moved.append(f"{o['ticker']}: must-fill limit ${old:,.2f} → ${new:,.2f} (live ${px:,.2f})")
    if moved:
        json.dump(data, open(os.path.join(REPORTS, f"{date}.json"), "w"), ensure_ascii=False, indent=1)
        orders_path = os.path.join(REPORTS, f"{date}.orders.json")
        json.dump({**(load(orders_path, {}) or {}), "orders": orders}, open(orders_path, "w"), ensure_ascii=False, indent=1)
        open(md_path, "w").write(md)
    return moved


def trend_bars(recs):
    """Two years of closes for each name a BUY order asks for."""
    want = sorted({r["ticker"] for r in recs if r["ticker"] not in OUTSIDE_RULES
                   and (ORDER.match(r.get("reasoning") or "") or [None, None])[1] == "BUY"})
    if not want:
        return {}
    closes = Closes("2y")
    out = {t: closes.of(t) for t in want}
    for t in want:  # the original share of a listing too young for a 200-day
        if t in UNDERLYING and len(out[t]) < TREND_BARS:
            out[UNDERLYING[t]] = closes.of(UNDERLYING[t])
    closes.save()
    return out


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    date = args[0] if args else dt.date.today().isoformat()
    path = lambda kind: os.path.join(REPORTS, f"{date}.{kind}")  # noqa: E731
    data = load(path("json"))
    if data is None or not os.path.exists(path("md")):
        sys.exit(f"FAIL: {path('json')} or its .md is missing or not JSON")
    recs = data.get("recommendations") or []
    orders_file = load(path("orders.json"), {}) or {}
    orders = orders_file.get("orders", [])

    book = api("/api/portfolio")
    held = {p["ticker"]: p["shares"] for p in book.get("positions", [])}
    power = book.get("buying_power") if book.get("buying_power") is not None else book.get("cash_balance")
    total = sum(p.get("market_value") or 0 for p in book.get("positions", [])) + (book.get("cash_balance") or 0)

    if "--reprice" in sys.argv:
        for line in reprice(date, data, orders):
            print(f"     {line}")

    shape = check_shape(recs, held)
    results = [("shape", shape)]
    if not shape:
        tickers = sorted({r["ticker"] for r in recs if r["action"] != "HOLD"} | set(held))
        prices = api("/api/prices?tickers=" + ",".join(tickers)).get("prices", {}) if tickers else {}
        buys = [r["ticker"] for r in recs if r["action"] == "BUY" and r["ticker"] not in ETFS | HEDGES
                and ORDER.match(r.get("reasoning") or "")]
        dated = sorted(set(buys) | {t for t in discretionary_sales(orders) if t not in ETFS | HEDGES})
        calendar = {}
        if dated:
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                from events import earnings
                calendar = earnings(dated)
            except Exception:
                calendar = None
        earn, notes = check_earnings([r for r in recs if r["ticker"] not in ETFS | HEDGES], held, calendar,
                                     dt.date.today(), orders)
        resting = (book.get("orders") or {}).get("open", [])
        try:
            gate = core.gate()
        except Exception as e:
            gate = None
            notes.append(f"market gate not read ({e}): judge it from scripts/core.py")
        try:
            bars = Closes().of(CORE)
            core_price = bars[max(bars)] if bars else None
        except Exception:
            core_price = None
        waived = {t.strip().upper() for a in sys.argv if a.startswith("--waive=") for t in a[8:].split(",") if t.strip()}
        notes += [f"WAIVED by the user: {b}" for b in earn if b.split(":")[0] in waived]
        earn = [b for b in earn if b.split(":")[0] not in waived]
        # The user chose to buy these at a limit priced off the pre-market print, so the
        # checks that measure from the last close become notes for them.
        repriced = {t.strip().upper() for a in sys.argv if a.startswith("--waive-price=") for t in a[14:].split(",") if t.strip()}

        def waive_price(bad):
            notes.extend(f"WAIVED by the user (pre-market limit): {b}" for b in bad if b.split(":")[0] in repriced)
            return [b for b in bad if b.split(":")[0] not in repriced]

        results += [
            ("prices", waive_price(check_prices(recs, held, prices))),
            ("amounts", waive_price(check_amounts(recs))),
            ("book", check_book(recs, held, power, orders, resting)),
            ("earnings", earn),
            ("risk", check_risk(recs, total)),
            ("trend", check_trend(recs, trend_bars(recs))),
            ("discipline", waive_price(check_discipline(recs, book.get("positions", []), prices, orders))),
            ("orders", check_orders(recs, orders, held, prices)),
            ("stop-exit", check_stop_exit(orders, book.get("positions", []), prices, (book.get("orders") or {}).get("open", []),
                                          {t.strip().upper() for a in sys.argv if a.startswith("--waive-sale=")
                                           for t in a[13:].split(",") if t.strip()})),
            ("lock", check_lock(recs, book.get("positions", []), held_bars(book.get("positions", [])),
                                (book.get("orders") or {}).get("closed", []),
                                {t.strip().upper() for a in sys.argv if a.startswith("--waive-lock=")
                                 for t in a[13:].split(",") if t.strip()})),
            ("adds", check_adds(recs, held, add_check.signals(book))),
            ("ideas", check_report_names(recs, held, screened_names())),
            ("banned", check_banned(recs, orders, load(os.path.join(ROOT, "lib", "market", "banned.json"), {}))),
            ("gate", check_gate(recs, orders, gate, resting)),
            ("core", check_core(recs, orders, power, total, prices.get(CORE) or core_price, resting,
                                orders_file.get("reserved") or [], gate, held)),
        ]
    else:
        notes = []

    failed = False
    for name, bad in results:
        print(f"{'FAIL' if bad else 'ok  '} {name}" + ("" if not bad else ": " + "; ".join(bad)))
        failed = failed or bool(bad)
    for n in notes:
        print(f"     {n}")
    if failed:
        print("\nNot published. Fix the report or ask the user.")
        return 1
    if "--publish" not in sys.argv:
        print(f"\nAll checks passed for {date}: {len(recs)} rows, {len(orders)} orders. Not published (no --publish).")
        return 0

    before = api("/api/recommendations")
    backups = os.path.join(ROOT, ".whatsapp", "recs-backups")
    os.makedirs(backups, exist_ok=True)
    backup = os.path.join(backups, dt.datetime.now().strftime("%Y%m%d-%H%M%S") + ".json")
    json.dump(before, open(backup, "w"))
    posted = api("/api/recommendations", {"recommendations": recs, "narrative": open(path("md")).read(), "date": date}, timeout=120)
    after = api("/api/recommendations")
    live = after.get("recommendations", after if isinstance(after, list) else [])
    problems = []
    if len(live) != len(recs):
        problems.append(f"the dashboard holds {len(live)} rows, the report has {len(recs)}")
    if posted.get("wikiUpdated") not in (None, len(recs)):
        problems.append(f"wikiUpdated is {posted.get('wikiUpdated')}, expected {len(recs)}")
    for key in ("generatedAt", "narrativeAt"):
        if isinstance(before, dict) and before.get(key) is not None and before.get(key) == after.get(key):
            problems.append(f"{key} did not change")
    json.dump(api("/api/portfolio"), open(path("portfolio.json"), "w"))
    print(f"\nPublished {len(recs)} rows for {date}. Backup: {backup}. Snapshot: {path('portfolio.json')}.")
    if problems:
        print("FAIL after publishing: " + "; ".join(problems))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
