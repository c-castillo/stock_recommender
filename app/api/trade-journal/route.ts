import { getBrokerOrders, getTradeOrigins, listPortfolio, setTradeOrigin } from "@/lib/whatsapp/db";
import { buildJournal, loadReportAsks } from "@/lib/market/trade-journal";
import { legFillOrders } from "@/lib/zesty/legs";
import { loadSplits } from "@/lib/market/splits";

export const dynamic = "force-dynamic";

/** Every trade from the broker's filled orders, newest first. */
export async function GET() {
  const orders = getBrokerOrders();
  const prices: Record<string, number> = {};
  const book = listPortfolio();
  for (const p of book) if (p.current_price != null) prices[p.ticker] = p.current_price;
  const closed = orders?.closed ?? [];
  // A filled oto stop closes its trade but is listed only as the parent's leg.
  const fills = [...closed, ...legFillOrders(closed)];
  const splits = await loadSplits(fills.filter((o) => o.filledQty > 0), book.map((p) => p.ticker));
  const journal = buildJournal(fills, loadReportAsks(), getTradeOrigins(), prices, undefined, splits);
  return Response.json({ ...journal, syncedAt: orders?.at ?? null });
}

/** Set a trade's origin by hand ({id, origin: "agent" | "user" | null}); null
 *  goes back to the match against the reports. */
export async function PATCH(request: Request) {
  const body = await request.json().catch(() => null);
  if (!body?.id || !["agent", "user", null].includes(body.origin)) {
    return Response.json({ error: "id y origin (agent | user | null) requeridos" }, { status: 400 });
  }
  setTradeOrigin(String(body.id), body.origin);
  return Response.json({ ok: true });
}
