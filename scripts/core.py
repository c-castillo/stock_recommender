#!/usr/bin/env python3
"""THE SPY CORE and THE MARKET GATE, for today's book.

  python3 scripts/core.py

Prints whether the market gate is on (SPY's last close at or under its
200-day average: no BUY of anything but the core and hedges), what the core
holds, and the SPYM order that puts the idle money to work: buying power
above a 1% buffer, in whole shares. A BUY that buying power cannot pay for
is funded by selling SPYM first; this prints the price to size it with.

Evidence (five years, 73 names, 10 slots, today's exit rules): idle money in
cash 11.7% a year; in SPY 12.4%; in SPY with the gate 15.7%; SPY itself 8.4%.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from marketdata import CORE, CORE_BUFFER, GATE_INDEX, RESERVE_BAND, RESERVE_SESSIONS, Closes, api  # noqa: E402


def gate(closes=None):
    """{'on', 'close', 'sma200', 'date', 'near', 'reserve'} from two years of SPY closes, or None.

    `near` counts the sessions in a row, up to the last, with SPY at or under its
    200-day by no more than RESERVE_BAND; `reserve` is whether THE RESERVE is open."""
    closes = closes or Closes("2y")
    bars = closes.of(GATE_INDEX)
    days = sorted(bars)
    if len(days) < 200:
        return None
    c = [bars[d] for d in days]
    m200 = sum(c[-200:]) / 200
    near = 0
    for end in range(len(c), 199, -1):
        avg = sum(c[end - 200:end]) / 200
        if not avg * (1 - RESERVE_BAND) <= c[end - 1] <= avg:
            break
        near += 1
    return {"on": c[-1] <= m200, "close": c[-1], "sma200": m200, "date": days[-1],
            "near": near, "reserve": 0 < near <= RESERVE_SESSIONS}


def plan(book, price):
    """(idle $, shares of the core to buy) for this book at `price`."""
    total = sum(p.get("market_value") or 0 for p in book.get("positions", [])) + (book.get("cash_balance") or 0)
    power = book.get("buying_power") if book.get("buying_power") is not None else book.get("cash_balance") or 0
    idle = power - CORE_BUFFER * total
    return idle, max(int(idle // price), 0) if price else 0


def main():
    closes = Closes("2y")
    g = gate(closes)
    book = api("/api/portfolio")
    bars = closes.of(CORE)
    price = bars[max(bars)] if bars else None
    closes.save()
    held = next((p for p in book.get("positions", []) if p["ticker"] == CORE), None)
    total = sum(p.get("market_value") or 0 for p in book.get("positions", [])) + (book.get("cash_balance") or 0)
    print("## The SPY core and the market gate")
    if g is None:
        print("MARKET GATE: unknown (no SPY closes). Treat it as ON: no BUY but the core and hedges.")
    else:
        state = "ON" if g["on"] else "OFF"
        print(f"MARKET GATE: {state} — {GATE_INDEX} closed ${g['close']:,.2f} on {g['date']}, "
              f"{'at or under' if g['on'] else 'over'} its 200-day ${g['sma200']:,.2f} "
              f"({100 * (g['close'] / g['sma200'] - 1):+.1f}%).")
        if g["on"]:
            print("No BUY of a new name, an add, a re-entry or a sector ETF while it is on: "
                  f"only {CORE} and hedges. Resting BUY limits of other names are cancelled. "
                  f"Held positions keep their stops and exits. It turns off on a close over ${g['sma200']:,.2f}.")
            if g["reserve"]:
                print(f"RESERVE: OPEN, session {g['near']} of {RESERVE_SESSIONS} (SPY within {100 * RESERVE_BAND:.0f}% under its "
                      "200-day). Cash for the new names whose single blocker is the gate stays out of the core: list each "
                      "in the orders file's \"reserved\" (ticker, qty, price, why). Adds to held names are not reserved.")
            else:
                why = (f"{g['near']} sessions in a row, over the {RESERVE_SESSIONS} allowed" if g["near"]
                       else f"SPY is more than {100 * RESERVE_BAND:.0f}% under its 200-day")
                print(f"RESERVE: CLOSED ({why}). All idle money goes into the core.")
    if held:
        print(f"CORE: {held['shares']:g} sh {CORE} = ${held.get('market_value') or 0:,.2f} "
              f"({100 * (held.get('market_value') or 0) / total:.1f}% of the book).")
    else:
        print(f"CORE: no {CORE} held.")
    if not price:
        print(f"No {CORE} price: size the core order from the live quote.")
        return 0
    idle, n = plan(book, price)
    print(f"{CORE} last ${price:,.2f}. Buying power ${book.get('buying_power') or 0:,.2f}; "
          f"buffer {100 * CORE_BUFFER:.0f}% of the book (${CORE_BUFFER * total:,.0f}); idle ${max(idle, 0):,.0f}.")
    if n:
        print(f"CORE ORDER: BUY {n} sh {CORE} — limit ${price * 1.005:,.2f} (0.5% over the last close), day; "
              f"after this report's other orders, with what they leave idle.")
        if g and g["reserve"]:
            print(f"With a reserve: n = (${idle:,.0f} − the sum of reserved qty × price × 1.003) ÷ ${price * 1.005 * 1.003:,.2f}, rounded down.")
    else:
        print("CORE ORDER: none (idle money under one share).")
    print(f"Funding a BUY that buying power does not cover: SELL ceil(shortfall ÷ ${price:,.2f}) sh {CORE} first, "
          f"must fill, and the BUY waitsFor it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
