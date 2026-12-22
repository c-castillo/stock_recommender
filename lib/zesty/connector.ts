/**
 * What the claude.ai Zesty connector answered, as the sync takes it.
 *
 * The dashboard cannot log in to Zesty's MCP server itself (its OAuth only
 * accepts claude.ai's callback), so a Claude session reads the connector and
 * `scripts/zesty_sync.py` posts those answers here. The web login of
 * `lib/zesty/portfolio.ts` is the fallback.
 */
import type { ZestyData } from "@/lib/zesty/portfolio";
import { parseOrders } from "@/lib/zesty/orders";
import { readKnownLegs, recordKnownLeg, recordLegOutcome } from "@/lib/zesty/legs";

type Row = Record<string, unknown>;

const rows = (v: unknown): Row[] | null =>
  Array.isArray(v) ? v.filter((x): x is Row => typeof x === "object" && x !== null) : null;
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const legsOf = (o: Row): Row[] => rows(o.legs) ?? [];
const isFilled = (status: unknown) => /complet|ejecutad|filled/i.test(String(status ?? ""));
const isEnded = (status: unknown) => /cancel|expir|vencid|rechaz|reject/i.test(String(status ?? ""));

/**
 * Drop the legs that are not orders of their own yet or any more: one still
 * held behind an unfilled parent, and one that ended. A filled leg goes too:
 * it carries its parent's date, so its sale is kept in the legs file instead,
 * where the trade journal finds it dated.
 */
function withRestingLegs(orders: Row[]): Row[] {
  return orders.map((o) => ({
    ...o,
    legs: isFilled(o.status) ? legsOf(o).filter((l) => !isFilled(l.status) && !isEnded(l.status)) : [],
  }));
}

/** Keep every leg the connector shows in the legs file, with how it ended. */
export function recordLegs(orders: Row[], now = new Date().toISOString()): void {
  for (const parent of orders) {
    for (const leg of legsOf(parent)) {
      const [row] = parseOrders([{ ...leg, symbol: parent.symbol, createdAt: parent.createdAt }]);
      if (!row?.id) continue;
      const parentId = String(parent.orderId ?? "");
      const known = Object.values(readKnownLegs()).flat().find((l) => l.legId === row.id);
      if (known?.done) continue;
      if (!known) {
        if (isEnded(leg.status)) continue;
        recordKnownLeg(parentId, {
          legId: row.id, side: row.side, type: row.type, qty: row.qty ?? 0,
          stopPrice: row.stopPrice, limitPrice: row.limitPrice,
        });
      }
      if (isFilled(leg.status)) {
        recordLegOutcome(row.id, { filledQty: row.filledQty, filledAvgPrice: row.filledAvgPrice, filledAt: now });
      } else if (isEnded(leg.status)) recordLegOutcome(row.id, { ended: true });
    }
  }
}

/** The posted answers as ZestyData. Throws when the book is not all there. */
export function connectorData(body: Row): ZestyData & { raw: Row[] } {
  const positions = rows(body.positions);
  const balance = (typeof body.balance === "object" && body.balance !== null ? body.balance : {}) as Row;
  const cash = num(balance.cash);
  const openOrders = rows(body.openOrders);
  const closedOrders = rows(body.closedOrders);
  if (!positions?.length || cash === null || !openOrders || !closedOrders) {
    throw new Error("The connector's answer lacks positions, cash or orders");
  }
  return {
    positions,
    cashBalance: cash,
    buyingPower: num(balance.buyingPower),
    openOrders: withRestingLegs(openOrders),
    closedOrders: withRestingLegs(closedOrders),
    raw: [...openOrders, ...closedOrders],
  };
}
