import datetime as dt
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import zesty_sync as z  # noqa: E402

NOW = dt.datetime(2026, 12, 22, 14, 0, tzinfo=dt.timezone.utc)
ANSWERS = {
    "get_positions": ({"market": "us"}, {"items": [{"symbol": "MU", "quantity": 1}]}),
    "get_balance": ({"market": "us"}, {"cash": 10.5, "buyingPower": 9}),
    "pending": ({"market": "us", "status": "pending"}, {"items": []}),
    "all": ({"market": "us", "status": "all"}, {"data": [{"orderId": "a"}]}),
}


def call(name, given, result, minutes=1, error=False, uid=[0]):
    uid[0] += 1
    at = (NOW - dt.timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")
    use = {"timestamp": at, "message": {"content": [{"type": "tool_use", "id": f"t{uid[0]}", "name": z.TOOL + name, "input": given}]}}
    res = {"timestamp": at, "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{uid[0]}", "is_error": error,
                                                    "content": [{"type": "text", "text": json.dumps(result)}]}]}}
    return [json.dumps(use), json.dumps(res)]


def reads(minutes=1, skip=()):
    out = []
    for k, (given, result) in ANSWERS.items():
        if k not in skip:
            out += call("get_orders" if k in ("pending", "all") else k, given, result, minutes)
    return out


class Payload(unittest.TestCase):
    def test_the_four_answers_make_the_body(self):
        body, missing = z.payload(reads(), NOW)
        self.assertIsNone(missing)
        self.assertEqual(body["balance"]["cash"], 10.5)
        self.assertEqual(body["openOrders"], [])
        self.assertEqual(body["closedOrders"], [{"orderId": "a"}])

    def test_untimed_copies_of_the_messages_are_skipped(self):
        blobs = []
        for line in reads():
            row = json.loads(line)
            row.pop("timestamp")
            blobs.append(json.dumps({**row, "type": "api-request-blob"}))
        self.assertEqual(z.payload(reads() + blobs, NOW)[1], None)
        self.assertIsNotNone(z.payload(blobs, NOW)[1])

    def test_a_missing_old_or_failed_answer_is_not_used(self):
        self.assertEqual(z.payload(reads(skip=("all",)), NOW), (None, "orders_all"))
        self.assertIsNone(z.payload(reads(minutes=16), NOW)[0])
        failed = reads(skip=("get_balance",)) + call("get_balance", {"market": "us"}, {"cash": 1}, error=True)
        self.assertEqual(z.payload(failed, NOW)[1], "get_balance")

    def test_an_order_change_makes_earlier_answers_stale(self):
        cancel = call("cancel_order", {"market": "us"}, {"canceled": True}, minutes=2)
        self.assertIsNone(z.payload(reads(minutes=3) + cancel, NOW)[0])
        self.assertIsNotNone(z.payload(reads(minutes=3) + cancel + reads(minutes=1), NOW)[0])

    def test_the_chilean_market_and_one_symbol_are_not_the_book(self):
        other = call("get_positions", {"market": "cl"}, {"items": []}) + call("get_positions", {"market": "us", "symbol": "MU"}, {"items": []})
        self.assertEqual(z.payload(reads(skip=("get_positions",)) + other, NOW)[1], "get_positions")

    def test_pages_of_the_history_are_joined(self):
        page = call("get_orders", {"market": "us", "status": "all", "nextToken": "x"}, {"data": [{"orderId": "b"}]})
        self.assertEqual({o["orderId"] for o in z.payload(reads() + page, NOW)[0]["closedOrders"]}, {"a", "b"})


if __name__ == "__main__":
    unittest.main()
