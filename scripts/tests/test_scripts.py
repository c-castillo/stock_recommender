"""The report scripts' own logic: matching orders to the broker, the publish
checks, the calendar rules. Run with `pnpm test`. No network."""
import datetime as dt
import importlib.util
import os
import sys
import tempfile
import unittest
import zoneinfo

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, SCRIPTS)

import levels  # noqa: E402
import marketdata  # noqa: E402
import orders  # noqa: E402
import preflight  # noqa: E402


def load(name):
    """Import a script whose file name has a hyphen."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), os.path.join(SCRIPTS, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


publish = load("publish-check")
adds = load("add-check")
scorecard = load("scorecard")
volatility = load("volatility")
stop_check = load("stop-check")
ideas = load("report-ideas")
NY = zoneinfo.ZoneInfo("America/New_York")


def broker(**o):
    base = {"id": "x", "ticker": "MU", "side": "sell", "type": "limit", "qty": 2, "limitPrice": 953.19, "stopPrice": None,
            "trailPercent": None, "filledQty": 0, "filledAvgPrice": None, "state": "open", "status": "Pendiente",
            "createdAt": "2026-10-13T20:43:23Z"}
    return {**base, **o}


def asked(**o):
    base = {"ticker": "MU", "side": "sell", "type": "limit", "qty": 2, "limitPrice": 953.19, "source": "order",
            "stopTriggered": False, "waitsFor": None}
    return {**base, **o}


class ReportIdeas(unittest.TestCase):
    ROW = ["JPM 24-11 Overweight"]

    def test_a_list_only_name_scores_under_a_target(self):
        self.assertEqual(ideas.support_score(self.ROW), 0)
        self.assertEqual(ideas.support_score(["MS 02-12 Overweight $180"]), 2)

    def test_a_verdict_holds_until_something_changes(self):
        today = dt.date.today().isoformat()
        wait = {"verdict": "WAIT", "date": today, "support": self.ROW, "above": 150}
        self.assertIsNone(ideas.due(wait, self.ROW, 140))
        self.assertEqual(ideas.due(wait, self.ROW, 151), "trigger fired")
        self.assertEqual(ideas.due(wait, self.ROW + ["MS 02-12 Overweight $9"], 140), "new report support")
        self.assertEqual(ideas.due(None, self.ROW, 140), "new")

    def test_a_reject_out_of_the_window_is_archived(self):
        v = {"A": {"verdict": "REJECT", "date": "2026-11-01"}, "B": {"verdict": "REJECT", "date": "2026-12-01"},
             "C": {"verdict": "WAIT", "date": "2026-11-01"}}
        kept, gone = ideas.retire(v, {"B": []}, "2026-12-19")
        self.assertEqual(sorted(kept), ["B", "C"])  # a WAIT is never archived
        self.assertEqual(gone, {"A": {"verdict": "REJECT", "date": "2026-11-01", "archivedOn": "2026-12-19"}})

    def test_two_new_report_names_a_run(self):
        recs = [{"ticker": t, "reasoning": "BUY 1 sh ≈ $100 — x"} for t in ("AAA", "BBB", "CCC")]
        self.assertEqual(publish.check_report_names(recs[:2], {}, {"AAA", "BBB", "CCC"}), [])
        self.assertEqual(len(publish.check_report_names(recs, {}, {"AAA", "BBB", "CCC"})), 1)


class Adds(unittest.TestCase):
    # 300 sessions rising a dime a day with a one-dollar range: in trend, ATR 1.
    ROWS = [(dt.date(2025, 1, 1) + dt.timedelta(days=i), 100 + i / 10 + .5, 100 + i / 10 - .5, 100 + i / 10)
            for i in range(300)]

    def judge(self, cost, stop):
        # The DeMark gate is replaced: a straight line always ends on a sell setup.
        was, levels.exhausted = levels.exhausted, lambda rows: False
        try:
            return adds.judge({"ticker": "AAA", "shares": 10, "avg_cost": cost}, self.ROWS, stop, [], 100000)
        finally:
            levels.exhausted = was

    def test_average_down_needs_two_atrs_of_room(self):
        self.assertIn("AVERAGE-DOWN", self.judge(135, 127)[1])
        self.assertEqual(self.judge(135, 128.5)[0], 0)

    def test_a_winner_adds_on_a_new_high(self):
        n, text = self.judge(110, 125)
        self.assertTrue(n and "WINNER" in text)

    def test_the_name_cap(self):
        self.assertEqual(adds.judge({"ticker": "AAA", "shares": 10, "avg_cost": 110}, self.ROWS, 125, [], 8000)[0], 0)

    def test_publish_wants_a_row_for_a_signal(self):
        signals = {"AAA": (3, "x"), "BBB": (0, "trend")}
        held = {"AAA": 1, "BBB": 1}
        buy = [{"ticker": "BBB", "reasoning": "BUY 1 sh ≈ $100 — x"}]
        self.assertEqual(len(publish.check_adds(buy, held, signals)), 2)
        said = [{"ticker": "AAA", "reasoning": "HOLD 1 sh = $100 — ADD blocked: theme cap"}]
        self.assertEqual(publish.check_adds(said, held, signals), [])


class Clock(unittest.TestCase):
    def test_phase(self):
        at = lambda d, h, m: dt.datetime(2026, 10, d, h, m, tzinfo=NY)  # noqa: E731
        self.assertEqual(marketdata.phase(at(13, 7, 30)), "pre-market")
        self.assertEqual(marketdata.phase(at(13, 9, 30)), "open")
        self.assertEqual(marketdata.phase(at(13, 15, 59)), "open")
        self.assertEqual(marketdata.phase(at(13, 16, 0)), "after the close")
        self.assertEqual(marketdata.phase(at(17, 12, 0)), "weekend")

    def test_last_session_ignores_a_bar_still_moving(self):
        bars = {"2026-10-12": 1, "2026-10-13": 2}
        at = lambda d, h: dt.datetime(2026, 10, d, h, 0, tzinfo=NY)  # noqa: E731
        self.assertEqual(marketdata.last_session(bars, at(13, 11)), "2026-10-12")
        self.assertEqual(marketdata.last_session(bars, at(13, 17)), "2026-10-13")
        self.assertEqual(marketdata.last_session(bars, at(14, 7)), "2026-10-13")
        self.assertIsNone(marketdata.last_session({}, at(14, 7)))

    def test_close_on_takes_the_last_close_before_a_weekend(self):
        bars = {"2026-10-08": 1.0, "2026-10-09": 2.0, "2026-10-12": 3.0}
        self.assertEqual(marketdata.close_on(bars, "2026-10-11"), 2.0)
        self.assertIsNone(marketdata.close_on(bars, "2026-10-01"))


class Splits(unittest.TestCase):
    def closes(self):
        c = marketdata.Closes()
        c.splits = {"QID": {"2026-11-19": 0.25}, "SNDK": {"2026-11-20": 8.0}}
        return c

    def test_factor_counts_only_later_splits(self):
        c = self.closes()
        self.assertEqual(c.factor("QID", "2026-11-18"), 0.25)
        self.assertEqual(c.factor("QID", "2026-11-19"), 1)
        self.assertEqual(c.factor("SNDK", "2026-10-15"), 8)

    def test_old_fills_are_restated_in_todays_shares(self):
        old = broker(ticker="QID", filledQty=90, filledAvgPrice=14.0, createdAt="2026-10-15T02:04:12Z")
        new = broker(ticker="QID", filledQty=6, filledAvgPrice=73.6, createdAt="2026-11-25T15:27:11Z")
        # Sent after the close on the eve of the split: it fills in new shares.
        eve = broker(ticker="QID", filledQty=4, filledAvgPrice=60.0, createdAt="2026-11-18T22:00:00Z")
        a, b, e = scorecard.adjusted([old, new, eve], self.closes())
        self.assertEqual((a["filledQty"], a["filledAvgPrice"]), (22.5, 56.0))
        self.assertEqual(b, new)
        self.assertEqual(e, eve)

    def test_a_stop_filled_before_a_split_is_compared_in_todays_shares(self):
        fills = [("QID", "2026-11-05", 15.0, 14.0), ("QID", "2026-11-25", 60.0, None)]
        self.assertEqual(volatility.restated(fills, self.closes().factor),
                         [("QID", "2026-11-05", 60.0, 56.0), ("QID", "2026-11-25", 60.0, None)])


class Depth(unittest.TestCase):
    def reports(self, *specs):
        d = tempfile.mkdtemp()
        out = []
        for date, level in specs:
            f = os.path.join(d, f"{date}.md")
            with open(f, "w") as out_file:
                out_file.write(f"# report\nDepth: {level}\n")
            out.append(f)
        return out

    def test_weekly_on_the_first_run_after_the_week_closes(self):
        friday = self.reports(("2026-10-15", "DAILY"), ("2026-10-16", "DAILY"))
        self.assertEqual(preflight.depth(False, friday, dt.date(2026, 10, 16)), "DAILY")  # Friday, before its session
        self.assertEqual(preflight.depth(False, friday, dt.date(2026, 10, 17)), "WEEKLY")  # Saturday
        self.assertEqual(preflight.depth(False, friday, dt.date(2026, 10, 19)), "WEEKLY")  # Monday, Saturday missed

    def test_one_weekly_per_week(self):
        done = self.reports(("2026-10-16", "DAILY"), ("2026-10-17", "WEEKLY"))
        self.assertEqual(preflight.depth(False, done, dt.date(2026, 10, 19)), "DAILY")
        self.assertEqual(preflight.depth(False, done, dt.date(2026, 10, 20)), "DAILY")

    def test_forced_stale_and_empty(self):
        old = self.reports(("2026-10-01", "WEEKLY"))
        self.assertEqual(preflight.depth(True, old, dt.date(2026, 10, 2)), "WEEKLY")
        self.assertEqual(preflight.depth(False, old, dt.date(2026, 10, 14)), "WEEKLY")
        self.assertEqual(preflight.depth(False, [], dt.date(2026, 10, 14)), "WEEKLY")


class BookDiff(unittest.TestCase):
    def test_diff(self):
        before = {"positions": [{"ticker": "MU", "shares": 5, "avg_cost": 931.72}, {"ticker": "WYFI", "shares": 50, "avg_cost": 16.0}],
                  "cash_balance": 5000.0}
        after = {"positions": [{"ticker": "MU", "shares": 3, "avg_cost": 940.0}, {"ticker": "EBAY", "shares": 5, "avg_cost": 114.5}],
                 "cash_balance": 6906.38}
        lines = preflight.diff_book(before, after)
        self.assertEqual(len(lines), 4)
        self.assertIn("EBAY: new position, 5 sh at $114.50", lines)
        self.assertIn("WYFI: closed (50 sh gone)", lines)
        self.assertTrue(any(line.startswith("MU: 5 → 3 sh") for line in lines))
        self.assertIn("cash $5,000.00 → $6,906.38 (+1,906.38)", lines)
        self.assertEqual(preflight.diff_book(before, before), [])


class OrderMatching(unittest.TestCase):
    def test_states(self):
        day = "2026-10-13"
        self.assertEqual(orders.status(asked(), [broker()], day)[0], "working")
        self.assertEqual(orders.status(asked(), [broker(state="filled", filledQty=2, filledAvgPrice=951.0)], day),
                         ("filled", "filled 2 at $951.00"))
        self.assertEqual(orders.status(asked(), [broker(state="expired")], day)[0], "expired")
        self.assertEqual(orders.status(asked(), [], day)[0], "not sent")
        # An order of another day, side or ticker is not this order.
        self.assertEqual(orders.status(asked(), [broker(createdAt="2026-10-09T15:00:00Z")], day)[0], "not sent")
        self.assertEqual(orders.status(asked(), [broker(side="buy")], day)[0], "not sent")
        self.assertEqual(orders.status(asked(), [broker(ticker="LRCX")], day)[0], "not sent")

    def test_a_stop_is_not_an_entry_and_an_older_identical_stop_counts(self):
        stop = asked(type="stop", qty=1, limitPrice=None, stopPrice=924.78, source="stop")
        self.assertEqual(orders.status(stop, [broker()], "2026-10-13")[0], "not sent")
        resting = broker(type="stop", qty=1, limitPrice=None, stopPrice=924.78, createdAt="2026-10-10T15:00:00Z")
        self.assertEqual(orders.status(stop, [resting], "2026-10-13"), ("resting", "resting at $924.78"))
        other = broker(type="stop", qty=1, limitPrice=None, stopPrice=900.0, createdAt="2026-10-10T15:00:00Z")
        self.assertEqual(orders.status(stop, [other], "2026-10-13")[0], "not sent")

    def test_the_order_that_got_furthest_tells_what_happened(self):
        sent = [broker(state="expired"), broker(state="filled", filledQty=2, filledAvgPrice=950.0, createdAt="2026-10-14T13:31:00Z")]
        self.assertEqual(orders.status(asked(), sent, "2026-10-13")[0], "filled")

    def test_waiting_and_next_step(self):
        book = [asked(ticker="LRCX", qty=6), asked(ticker="MRVL", side="buy", qty=6, waitsFor="SELL 6 LRCX")]
        self.assertEqual(orders.waits_on(book[1], book, ["working", "not sent"]), "working")
        self.assertIsNone(orders.waits_on(book[0], book, ["working", "not sent"]))
        self.assertEqual(orders.next_step(book[1], "not sent", "working", 270), "waits for SELL 6 LRCX (working)")
        self.assertEqual(orders.next_step(book[1], "not sent", "filled", 270), "free to send: re-price it")
        self.assertEqual(orders.next_step(asked(stopTriggered=True), "expired", None, 940), "still owed: the stop fired")
        self.assertEqual(orders.next_step(asked(source="stop"), "not sent", None, 940), "place it")
        self.assertEqual(orders.next_step(asked(), "filled", None, 940), "—")

    def test_cost_of_waiting(self):
        # A sale not made while the price fell $13.19 on 2 shares.
        self.assertAlmostEqual(orders.missed(asked(), "expired", 940.0), 26.38)
        self.assertAlmostEqual(orders.missed(asked(side="buy"), "expired", 960.0), 13.62)
        self.assertIsNone(orders.missed(asked(), "filled", 940.0))
        self.assertIsNone(orders.missed(asked(source="stop"), "not sent", 940.0))

    def test_open_orders_against_the_book(self):
        positions = [{"ticker": "MU", "shares": 3}, {"ticker": "GLW", "shares": 10}, {"ticker": "SSG", "shares": 260}]
        open_orders = [broker(qty=2), broker(type="stop", qty=3, stopPrice=924.78), broker(ticker="WYFI", type="stop", qty=50)]
        notes = orders.broker_checks(open_orders, positions)
        self.assertTrue(any(n.startswith("MU: open sells total 5 sh against 3 held") for n in notes))
        self.assertTrue(any(n.startswith("WYFI: a sell order rests for 50 sh but none are held") for n in notes))
        self.assertIn("no stop resting: GLW", notes)  # the hedge needs none


class PublishChecks(unittest.TestCase):
    def rec(self, **o):
        base = {"ticker": "MRVL", "action": "BUY", "confidence": 60, "entryPrice": "$268.73 (close 13-10)",
                "stopLoss": "$248 daily close", "reasoning": "BUY 6 sh ≈ $1,612 — a new position"}
        return {**base, **o}

    def test_shape(self):
        self.assertEqual(publish.check_shape([self.rec()]), [])
        self.assertEqual(publish.check_shape([]), ["no recommendations"])
        bad = publish.check_shape([self.rec(action="WATCH", confidence="high", reasoning="")])
        self.assertEqual(len(bad), 3)

    def test_prices_and_amounts(self):
        self.assertEqual(publish.check_prices([self.rec()], {}, {"MRVL": 270.1}), [])
        self.assertEqual(len(publish.check_prices([self.rec()], {}, {"MRVL": 290.0})), 1)
        # A SELL of something not held is an opinion, not an order: no price check.
        self.assertEqual(publish.check_prices([self.rec(action="SELL")], {}, {"MRVL": 290.0}), [])
        self.assertEqual(publish.check_amounts([self.rec()]), [])
        self.assertEqual(len(publish.check_amounts([self.rec(reasoning="BUY 6 sh ≈ $2,612 — wrong")])), 1)

    def test_book(self):
        sell = self.rec(ticker="LRCX", action="SELL", entryPrice="$301.11", reasoning="SELL 6 sh ≈ $1,807 — funding leg")
        held = {"LRCX": 14}
        self.assertEqual(publish.check_book([sell, self.rec()], held, 100.0), [])  # the sale funds the buy
        self.assertEqual(len(publish.check_book([self.rec(), self.rec(ticker="LRCX", action="HOLD", reasoning="HOLD")], held, 100.0)), 1)
        over = self.rec(ticker="LRCX", action="SELL", entryPrice="$301.11", reasoning="SELL 20 sh ≈ $6,022 — too many")
        self.assertTrue(any("SELL 20 sh but 14 are held" in b for b in publish.check_book([over], held, 0)))
        self.assertTrue(any(b.startswith("held with no row: LRCX") for b in publish.check_book([self.rec()], held, 5000)))

    def test_earnings(self):
        today = dt.date(2026, 10, 14)  # a Wednesday
        self.assertEqual(publish.sessions_until(dt.date(2026, 10, 19), today), 3)  # Thu, Fri, Mon
        bad, notes = publish.check_earnings([self.rec()], {}, {"MRVL": (dt.date(2026, 10, 19), "after the close", None)}, today)
        self.assertEqual(bad, [])  # a BUY is not blocked by its results date
        self.assertIn("3 sessions away", notes[0])
        bad, notes = publish.check_earnings([self.rec()], {}, {"MRVL": (dt.date(2026, 10, 27), "after the close", None)}, today)
        self.assertEqual(bad, [])
        self.assertIn("9 sessions away", notes[0])
        bad, notes = publish.check_earnings([self.rec()], {"MRVL": 6}, {"MRVL": (dt.date(2026, 10, 15), "after the close", None)}, today)
        self.assertEqual(bad, [])
        bad, notes = publish.check_earnings([self.rec()], {}, None, today)
        self.assertEqual(bad, [])  # an unread calendar does not block a BUY; it is noted
        self.assertEqual(len(notes), 1)
        sale = [{"ticker": "MRVL", "side": "sell", "type": "limit"}]
        bad, _ = publish.check_earnings([], {"MRVL": 6}, {"MRVL": (dt.date(2026, 10, 19), "after the close", None)}, today, sale)
        self.assertEqual(len(bad), 1)  # a discretionary sale 3 sessions before the print still fails
        bad, _ = publish.check_earnings([], {"MRVL": 6}, None, today, sale)
        self.assertEqual(len(bad), 1)  # and cannot pass on a calendar that could not be read
        self.assertEqual(publish.check_earnings([self.rec(action="HOLD", reasoning="HOLD")], {}, None, today), ([], []))

    def test_risk(self):
        book = 34769.24  # budget $260.77
        self.assertEqual(publish.check_risk([self.rec()], book), [])  # 6 × $20.73 = $124
        big = self.rec(reasoning="BUY 20 sh ≈ $5,375 — too large")  # 20 × $20.73 = $415
        self.assertTrue(any("12 sh" in b for b in publish.check_risk([big], book)))
        self.assertEqual(len(publish.check_risk([self.rec(stopLoss=None)], book)), 1)
        self.assertEqual(publish.check_risk([self.rec(ticker="SSG")], book), [])

    def test_trend(self):
        days = [(dt.date(2025, 1, 1) + dt.timedelta(days=i)).isoformat() for i in range(260)]
        rising = dict(zip(days, [100 + i * 0.5 for i in range(260)]))
        self.assertEqual(publish.check_trend([self.rec()], {"MRVL": rising}), [])
        dipped = {**rising, days[-1]: 150.0}  # the 200-day still rises, the close is under the 50-day
        bad = publish.check_trend([self.rec()], {"MRVL": dipped})
        self.assertEqual(len(bad), 1)
        self.assertIn("not above its 50-day", bad[0])
        falling = dict(zip(days, [300 - i * 0.5 for i in range(260)]))
        self.assertEqual(len(publish.check_trend([self.rec()], {"MRVL": falling})), 2)
        young = dict(zip(days[:100], range(100, 200)))
        self.assertIn("under the 220", publish.check_trend([self.rec()], {"MRVL": young})[0])
        # The dip-buy track: under the 50-day is allowed while the 200-day rises and the close holds above it.
        dip = self.rec(reasoning="BUY 6 sh ≈ $1,000 — DIP-BUY TRACK: Fibonacci 0.5 support")
        shallow = {**rising, days[-1]: 205.0}  # under the 50-day (about 217), over the 200-day (about 195)
        self.assertEqual(publish.check_trend([dip], {"MRVL": shallow}), [])
        self.assertIn("under its 200-day", publish.check_trend([dip], {"MRVL": dipped})[0])
        broke = {**rising, days[-1]: 90.0}  # under the 200-day as well
        self.assertIn("under its 200-day", publish.check_trend([dip], {"MRVL": broke})[0])
        self.assertEqual(len(publish.check_trend([dip], {"MRVL": falling})), 2)
        self.assertEqual(len(publish.check_trend([self.rec()], {})), 1)  # no bars is not a pass
        # A hedge is judged by its underlying, and a HOLD or a SELL is not a buy.
        self.assertEqual(publish.check_trend([self.rec(ticker="SSG")], {}), [])
        self.assertEqual(publish.check_trend([self.rec(action="HOLD", reasoning="HOLD")], {}), [])

    def test_no_leveraged_longs(self):
        for t in ("KORU", "SNDU", "UXRP"):
            self.assertTrue(any("leveraged long fund" in b for b in publish.check_discipline([self.rec(ticker=t)], [], {})))
        self.assertEqual(publish.check_discipline([self.rec()], [], {}), [])

    def test_dip_buy_stop_is_the_floor(self):
        dip = lambda stop: self.rec(entryPrice="$100.00 (close)", stopLoss=stop,  # noqa: E731
                                    reasoning="BUY 5 sh ≈ $500 — DIP-BUY TRACK: Fibonacci 0.5 support")
        order = lambda stop: [{"ticker": "MRVL", "side": "buy", "attachStop": stop}]  # noqa: E731
        self.assertEqual(publish.check_discipline([dip("$90.00 (the 90% floor)")], [], {}, order(90.0)), [])
        tight = publish.check_discipline([dip("$94.00 (Fibonacci 0.5 − 1 ATR)")], [], {}, order(94.0))
        self.assertEqual(len(tight), 2)  # the row's stop and the order's attached stop
        self.assertIn("not the 90% floor", tight[0])
        self.assertEqual(len(publish.check_discipline([dip("$90.00")], [], {}, order(None))), 1)  # no attached stop

    def test_stop_is_the_exit(self):
        pos = [{"ticker": "CRWD", "avg_cost": 245.47, "current_price": 236.1},
               {"ticker": "WIN", "avg_cost": 100.0, "current_price": 120.0},
               {"ticker": "DEEP", "avg_cost": 100.0, "current_price": 85.0}]
        rest = [{"ticker": "CRWD", "side": "sell", "type": "stop", "stopPrice": 220.92}]
        sale = lambda t, **kw: {"ticker": t, "side": "sell", "type": "limit", **kw}  # noqa: E731
        bad = publish.check_stop_exit([sale("CRWD")], pos, {"CRWD": 236.1}, rest)
        self.assertEqual(len(bad), 1)
        self.assertIn("the stop is the exit", bad[0])
        # Rule sales, a waiver, a winner, a name past the loss cap and a stop order itself all pass.
        self.assertEqual(publish.check_stop_exit([sale("CRWD", stopTriggered=True)], pos, {}, rest), [])
        self.assertEqual(publish.check_stop_exit([sale("CRWD", mustFill=True)], pos, {}, rest), [])
        self.assertEqual(publish.check_stop_exit([sale("CRWD")], pos, {}, rest, {"CRWD"}), [])
        self.assertEqual(publish.check_stop_exit([sale("WIN")], pos, {}, []), [])
        self.assertEqual(publish.check_stop_exit([sale("DEEP")], pos, {}, []), [])
        self.assertEqual(publish.check_stop_exit([{"ticker": "CRWD", "side": "sell", "type": "stop"}], pos, {}, rest), [])

    def test_orders_file(self):
        recs = [self.rec(ticker="LRCX", action="SELL", entryPrice="$301.11", reasoning="SELL 6 sh ≈ $1,807 — funding leg")]
        ok = [{"ticker": "LRCX", "side": "sell", "type": "limit", "qty": 6, "limitPrice": 299.6, "source": "order", "mustFill": True},
              {"ticker": "LRCX", "side": "sell", "type": "stop", "qty": 8, "stopPrice": 295.37, "source": "stop"}]
        self.assertEqual(publish.check_orders(recs, ok, {"LRCX": 14}, {"LRCX": 301.11}), [])
        at_market = [{**ok[0], "limitPrice": 301.11}]
        self.assertTrue(any("must fill" in b for b in publish.check_orders(recs, at_market, {"LRCX": 14}, {"LRCX": 301.11})))
        self.assertTrue(any("not in the orders file" in b for b in publish.check_orders(recs, [], {"LRCX": 14}, {})))
        wrong = [{**ok[0], "qty": 5}]
        self.assertTrue(any("6 sh, the orders file 5" in b for b in publish.check_orders(recs, wrong, {"LRCX": 14}, {})))
        extra = ok + [{"ticker": "MU", "side": "sell", "type": "limit", "qty": 1, "limitPrice": 950, "source": "order"}]
        self.assertTrue(any("MU is in the orders file" in b for b in publish.check_orders(recs, extra, {"LRCX": 14, "MU": 3}, {})))


class ProfitLock(unittest.TestCase):
    def test_winner(self):
        lock = levels.profit_lock
        self.assertIsNone(lock(100, 101.9, 101.9, 2))       # under one ATR over cost
        self.assertAlmostEqual(lock(100, 102, 102, 2), 100)    # one ATR of room first
        self.assertAlmostEqual(lock(100, 110, 110, 2), 104)   # best − 3 ATR
        self.assertAlmostEqual(lock(100, 130, 130, 4), 118)
        self.assertAlmostEqual(lock(100, 106, 101, 3), 98)    # never inside 1 ATR of the close

    def test_opened_on(self):
        o = lambda side, qty, day: {"ticker": "A", "side": side, "filledQty": qty, "createdAt": day}  # noqa: E731
        fills = [o("buy", 5, "2026-01-02"), o("sell", 5, "2026-02-02"), o("buy", 3, "2026-03-02")]
        self.assertEqual(levels.opened_on("A", 3, fills), "2026-03-02")
        self.assertIsNone(levels.opened_on("A", 9, fills))

    def test_best_close_counts_from_the_last_buy(self):
        o = lambda side, qty, day: {"ticker": "A", "side": side, "filledQty": qty, "createdAt": day}  # noqa: E731
        fills = [o("buy", 1, "2026-12-03"), o("buy", 1, "2026-12-13")]
        self.assertEqual(levels.last_bought_on("A", 2, fills), "2026-12-13")
        # An average-down add: the first lot's high (130) is not counted against the new cost.
        day = dt.date(2026, 11, 2)
        rows = [(day + dt.timedelta(days=i), 131, 129, 130) for i in range(20)]
        rows += [(dt.date(2026, 12, 13), 101, 99, 100), (dt.date(2026, 12, 14), 102, 100, 101)]
        self.assertIsNone(levels.lock_for({"ticker": "A", "shares": 2, "avg_cost": 115}, rows, fills))


class StopParser(unittest.TestCase):
    def test_the_first_dollar_figure_is_the_level(self):
        level = lambda s: float(stop_check.LEVEL.search(s).group(1).replace(",", ""))  # noqa: E731
        self.assertEqual(level("$310 weekly close (the main analyst's invalidation); disaster stop $300.70"), 310.0)
        self.assertEqual(level("$1,087.98 close of 07-10"), 1087.98)
        self.assertIsNone(stop_check.LEVEL.search("Exit: two consecutive SMH closes above 600"))



def _bars(path, start=dt.date(2025, 1, 6)):
    """Weekday bars through the given (days, end price) legs, with a 2% daily range."""
    out, price, day = [], path[0][1], start
    for days, end in path:
        step = (end - price) / days
        for _ in range(days):
            price += step
            while day.weekday() > 4:
                day += dt.timedelta(days=1)
            out.append((day, price * 1.01, price * 0.99, price))
            day += dt.timedelta(days=1)
    return out


class LevelsTests(unittest.TestCase):
    def rows(self):  # a rise to 200, a pullback to 160, a recovery to 190
        return _bars([(1, 100), (20, 90), (20, 100), (130, 200), (50, 160), (50, 190)])

    def test_supports_are_under_the_close_and_nearest_first(self):
        rows = self.rows()
        sup = levels.supports(rows)
        self.assertTrue(sup)
        self.assertTrue(all(s["price"] < rows[-1][3] for s in sup))
        self.assertEqual([s["price"] for s in sup], sorted((s["price"] for s in sup), reverse=True))
        self.assertTrue(any(s["kind"] == "fib" for s in sup))

    def test_stop_hierarchy(self):
        rows = self.rows()
        r = levels.stop_for(rows)
        self.assertAlmostEqual(r["structural"], r["zone_lo"] - levels.BUFFER_ATR * r["atr"])
        self.assertAlmostEqual(r["floor"], 0.9 * rows[-1][3])
        self.assertAlmostEqual(r["loose"], min(r["structural"], rows[-1][3] - levels.LOOSE_ATR * r["atr"]))
        self.assertEqual(r["stop"], max(r["loose"], r["floor"]))
        self.assertEqual(r["cap_bound"], r["loose"] < r["floor"])
        self.assertLess(r["stop"], rows[-1][3])

    def test_a_wide_atr_is_cap_bound(self):
        rows = [(d, h * 1.0, l - (h - l) * 5, c) for d, h, l, c in self.rows()]  # a much wider daily range
        r = levels.stop_for(rows)
        self.assertTrue(r["cap_bound"])
        self.assertEqual(r["stop"], r["floor"])

    def test_td_setup_nine(self):
        down = _bars([(1, 100), (30, 70)])  # thirty straight lower closes
        _, setups, _ = levels.td_sequential(down)
        self.assertTrue(setups and setups[0]["side"] == "buy")
        self.assertLess(setups[0]["risk"], min(r[2] for r in down[: setups[0]["at"] + 1]))


class CoreAndGate(unittest.TestCase):
    rec = PublishChecks.rec
    on = {"on": True, "close": 727.39, "sma200": 735.88, "date": "2026-12-18"}
    resting = [{"id": "w1", "ticker": "WDC", "side": "buy", "type": "limit", "qty": 4, "limitPrice": 347.8},
               {"id": "s1", "ticker": "SNOW", "side": "sell", "type": "stop", "qty": 5, "stopPrice": 261.36}]

    def test_the_gate_blocks_buys_but_the_core_and_hedges(self):
        buy = self.rec()
        core = self.rec(ticker=marketdata.CORE, reasoning="BUY 40 sh ≈ $3,422 — CORE: idle money")
        hedge = self.rec(ticker="SH", reasoning="BUY 10 sh ≈ $400 — hedge")
        cancel = [{"ticker": "WDC", "side": "buy", "type": "cancel", "orderId": "w1"}]
        self.assertEqual(publish.check_gate([core, hedge], cancel, self.on, self.resting), [])
        self.assertTrue(any(b.startswith("MRVL: BUY while") for b in publish.check_gate([buy], cancel, self.on, self.resting)))
        self.assertTrue(any(b.startswith("WDC: resting BUY") for b in publish.check_gate([core], [], self.on, self.resting)))
        self.assertEqual(publish.check_gate([buy], [], {**self.on, "on": False}, self.resting), [])

    def test_idle_money_goes_into_the_core(self):
        total, price = 29000.0, 85.55
        self.assertEqual(len(publish.check_core([], [], 3900.0, total, price)), 1)  # 13% idle
        core = self.rec(ticker=marketdata.CORE, entryPrice="$85.55", reasoning="BUY 42 sh ≈ $3,593 — CORE")
        self.assertEqual(publish.check_core([core], [], 3900.0, total, price), [])
        # A cancelled resting buy frees its money: it has to go into the core too.
        cancel = [{"ticker": "WDC", "side": "buy", "type": "cancel", "orderId": "w1"}]
        self.assertEqual(len(publish.check_core([core], cancel, 3900.0, total, price, self.resting)), 0)
        self.assertEqual(len(publish.check_core([], cancel, 1000.0, total, price, self.resting)), 1)

    def test_a_cancel_frees_buying_power_and_needs_an_id(self):
        core = self.rec(ticker=marketdata.CORE, entryPrice="$85.55", reasoning="BUY 20 sh ≈ $1,711 — CORE")
        cancel = [{"ticker": "WDC", "side": "buy", "type": "cancel", "orderId": "w1"}]
        self.assertEqual(publish.check_book([core], {}, 500.0, cancel, self.resting), [])
        self.assertEqual(len(publish.check_book([core], {}, 500.0)), 1)
        orders_ = [{"ticker": marketdata.CORE, "side": "buy", "type": "limit", "qty": 20, "limitPrice": 85.98}]
        self.assertEqual(publish.check_orders([core], orders_ + cancel, {}, {}), [])
        self.assertEqual(len(publish.check_orders([core], orders_ + [{**cancel[0], "orderId": None}], {}, {})), 1)

    def test_the_reserve_keeps_cash_for_names_the_gate_blocks(self):
        total, price, gate = 29275.0, 86.06, {**self.on, "reserve": True}
        keys = self.rec(ticker="KEYS", action="HOLD", reasoning="Not held — MARKET GATE; reserved $1,321")
        ge = self.rec(ticker="GE", action="HOLD", reasoning="Not held — MARKET GATE; reserved $1,401")
        held_aside = [{"ticker": "KEYS", "qty": 4, "price": 329.13}, {"ticker": "GE", "qty": 4, "price": 349.22}]
        core = lambda n: self.rec(ticker=marketdata.CORE, entryPrice="$86.06", reasoning=f"BUY {n} sh ≈ ${n * 86.06:,.0f} — CORE")  # noqa: E731
        run = lambda recs, res=held_aside, g=gate, h=(): publish.check_core(recs, [], 7780.0, total, price, (), res, g, h)  # noqa: E731
        self.assertEqual(run([keys, ge, core(54)]), [])
        self.assertIn("left idle", run([keys, ge])[0])  # the rest still goes into the core
        self.assertIn("spends", run([keys, ge, core(86)])[0])
        self.assertIn("closed", run([keys, ge, core(54)], g={**gate, "reserve": False})[0])
        self.assertIn("only a new name", run([keys, ge, core(54)], h={"GE": 1})[0])
        self.assertIn("does not say", run([keys, core(54)])[0])
        self.assertIn("not a size", run([keys, ge, core(54)], res=[{"ticker": "GE", "qty": 40, "price": 349.22}])[0])

    def test_the_reserve_window(self):
        core = load("core")

        class Fake:
            def __init__(self, tail):
                self.c = [100.0] * 260 + tail

            def of(self, _):
                return {f"{i:04d}": v for i, v in enumerate(self.c)}
        self.assertEqual((core.gate(Fake([90.0, 99.0, 99.0]))["near"], core.gate(Fake([90.0, 99.0, 99.0]))["reserve"]), (2, True))
        self.assertFalse(core.gate(Fake([99.0, 95.0]))["reserve"])   # too far under
        self.assertFalse(core.gate(Fake([105.0]))["reserve"])        # the gate is off
        self.assertTrue(core.gate(Fake([105.0] + [99.0] * 20))["reserve"])
        self.assertFalse(core.gate(Fake([105.0] + [99.0] * 21))["reserve"])

    def test_the_core_is_outside_the_position_rules(self):
        pos = [{"ticker": marketdata.CORE, "shares": 40, "avg_cost": 100.0, "current_price": 85.0}]
        self.assertEqual(publish.check_discipline([], pos, {marketdata.CORE: 85.0}), [])  # 15% down, no sale needed
        sale = [{"ticker": marketdata.CORE, "side": "sell", "type": "limit", "qty": 5, "limitPrice": 95.0}]
        pos[0]["current_price"] = 95.0
        self.assertEqual(publish.check_stop_exit(sale, pos, {marketdata.CORE: 95.0}), [])

    def test_the_gate_blocks_an_add(self):
        adds = load("add-check")
        book = {"positions": [{"ticker": "MU", "shares": 5, "avg_cost": 100.0}], "orders": {"open": [], "closed": []},
                "cash_balance": 1000.0}
        orig = adds.judge
        adds.judge = lambda *a, **k: (3, "WINNER: 3 sh")
        adds.closed_bars = lambda t, now=None: []
        try:
            n, text = adds.signals(book, self.on)["MU"]
            self.assertEqual(n, 0)
            self.assertTrue(text.startswith("MARKET GATE"))
            self.assertEqual(adds.signals(book, {**self.on, "on": False})["MU"][0], 3)
        finally:
            adds.judge = orig

    def test_core_plan(self):
        core = load("core")
        book = {"positions": [{"ticker": "MU", "market_value": 20000.0}], "cash_balance": 10000.0, "buying_power": 6000.0}
        idle, n = core.plan(book, 85.55)
        self.assertAlmostEqual(idle, 5700.0)
        self.assertEqual(n, 66)


if __name__ == "__main__":
    unittest.main()
