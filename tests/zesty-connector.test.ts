import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";

// The legs file is found from the working directory: keep the real one out of it.
const dir = fs.mkdtempSync(path.join(os.tmpdir(), "zesty-"));
fs.mkdirSync(path.join(dir, ".whatsapp"));
process.chdir(dir);

const leg = (orderId: string, status: string, price = "90") => ({
  orderId, type: "stop", side: "sell", status, qty: "5", stopPrice: "90", filledAvgPrice: price,
});
const buy = (orderId: string, status: string, legs: object[]) => ({
  orderId, symbol: "MU", side: "buy", type: "limit", status, qty: "5", filledQty: "5", filledAvgPrice: "100",
  createdAt: "2026-12-01T15:00:00Z", legs,
});

test("connector: a resting leg is an open order, a held, filled or ended one is not", async () => {
  const { connectorData, recordLegs } = await import("@/lib/zesty/connector");
  const { parseOrders, isWorking } = await import("@/lib/zesty/orders");
  const { readKnownLegs } = await import("@/lib/zesty/legs");
  const data = connectorData({
    positions: [{ symbol: "MU", quantity: 5 }],
    balance: { cash: 10, buyingPower: 8 },
    openOrders: [buy("p1", "Completada", [leg("l1", "new")]), buy("p2", "Pendiente", [leg("l2", "held")])],
    closedOrders: [buy("p3", "Completada", [leg("l3", "filled", "89.5")]), buy("p4", "Completada", [leg("l4", "canceled")])],
  });
  assert.equal(data.cashBalance, 10);
  assert.equal(data.buyingPower, 8);
  assert.deepEqual(parseOrders(data.openOrders).filter(isWorking).map((o) => o.id), ["l1", "p2"]);
  assert.deepEqual(parseOrders(data.closedOrders).map((o) => o.id), ["p3", "p4"]);

  recordLegs(data.raw, "2026-12-02T00:00:00Z");
  recordLegs(data.raw, "2026-12-09T00:00:00Z"); // a second read keeps the first date
  const known = readKnownLegs();
  assert.equal(known.p1[0].done, undefined);
  assert.deepEqual([known.p3[0].filledQty, known.p3[0].filledAvgPrice, known.p3[0].filledAt], [5, 89.5, "2026-12-02T00:00:00Z"]);
  assert.equal(known.p4, undefined);
});

test("connector: an incomplete answer is refused", async () => {
  const { connectorData } = await import("@/lib/zesty/connector");
  assert.throws(() => connectorData({ positions: [], balance: { cash: 1 }, openOrders: [], closedOrders: [] }));
  assert.throws(() => connectorData({ positions: [{ symbol: "MU" }], balance: {}, openOrders: [], closedOrders: [] }));
});
