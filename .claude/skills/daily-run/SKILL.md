---
name: daily-run
description: The full daily pipeline in one command — sync the Zesty portfolio, download the WhatsApp groups, mark noise and digest new charts/PDFs, run the stock analysis at high effort, publish the report and recommendations to the web dashboard, put the report on a private page for the phone, and offer to place the report's orders and stops at Zesty once the user approves each one.
disable-model-invocation: true
---

# Daily run: preflight → noise + digest → analysis → publish → phone → orders

The mechanical steps are two scripts, so they are the same every day:
`scripts/preflight.py` (the syncs, the diff, the last report's orders, the
scorecard, the events) and `scripts/publish-check.py` (the checks and the
publish). You run them, read what they print, and do what needs judgement: the
two agents of step 4, the phone page, and the orders with the user's approval.
Everything goes through the running dashboard at `http://localhost:3000` (the
WhatsApp client and the Zesty login both live inside the Next.js process). Stop
and report if a step fails; never publish recommendations from an analysis
that ran on a failed sync or a stale corpus. Keep the user posted with one
line per step.

**No API credits.** Every model call in this flow runs on the Claude plan,
through the two agents in step 4. Don't call `/api/analyze` or
`scripts/sweep-relevance.ts` from here — those bill the Anthropic API key.

**When it runs.** Once a day **before the US open** (09:30 New York), scheduled
at 10:45 Chile time from Monday to Saturday by
`scripts/schedule/com.stock-recommender.daily-run.plist`. The report is written
on the closes of the session that ended the evening before, with the night's
news and the pre-market prints beside them, and its orders are for the open
that follows. Saturday's run is the weekly review on Friday's closes. `TODAY`
is the local date (`date +%F`); the session the prices belong to is in
`TODAY.run.json`, which the preflight writes. A second run on the same day
replaces that day's report, snapshot and wiki entries. During market hours use
`/stop-check` instead: a full run while the market is open cannot decide a
stop that waits for a close.

**Unattended.** `/daily-run unattended` (what the schedule sends) does steps 0
to 6 and stops: it asks nothing, places nothing and skips step 7. The Zesty
trading tools are denied to that session by its own command line
(`scripts/scheduled-run.sh`), so this is a fact and not a promise. It ends
with a PushNotification of one line: the number of orders waiting for
approval and the first thing that needs attention, or the step that failed.
The user then approves the orders from the phone page (step 6) or by running
`/daily-run orders` here, which does step 7 alone on today's report.

**Depth.** `DEPTH` is `WEEKLY` or `DAILY`; the preflight decides it and prints
it, and it goes in the analyst's prompt:

- `WEEKLY` (the full review of every ticker in the window, with the rule
  review) on the first run after a week has closed (Saturday, or Sunday or
  Monday when Saturday's did not happen); when the newest report is more than
  seven days old; or when the user asks for it (`/daily-run weekly`, which is
  `preflight.py weekly`).
- `DAILY` otherwise: orders, stops and what changed.

## 0 to 3. Preflight

`curl -sf localhost:3000/api/whatsapp/status`. If it doesn't answer, start
`pnpm dev` with `run_in_background: true` and wait (Monitor with an until-loop
on that curl) until it does.

**Read Zesty through the connector first.** Load and call, in one turn,
`mcp__claude_ai_Zesty__get_positions` and `get_balance` (`market: us`), and
`get_orders` twice (`market: us`, `status: pending`, then `status: all`).
The preflight takes those answers from this session's transcript, so don't copy
them anywhere; they count for 15 minutes. If the connector is missing or a call
fails, go on: the preflight falls back to the web login and says so (report
which source was used). When it notes that the order history reaches no order on
record, call `get_orders` `status: all` again with the `nextToken`, then
`python3 scripts/zesty_sync.py`. Then:

```
python3 scripts/preflight.py            # add `weekly` to force the weekly review
```

It takes a few minutes (the Zesty login and the WhatsApp sync), so run it in
the foreground with a 10-minute timeout. In order it does:

0. The MCP smoke test: the server is started from the code on disk and the
   tools the run depends on are called.
1. The Zesty sync, and the diff against the book of the last report (the newest
   `*.portfolio.json`, never the stored book: a second sync in a day would hide
   the day's trades). The sync also reads the broker's orders: what rests there
   and what filled, expired or was cancelled.
2. The WhatsApp sync of the selected groups, judged group by group. A group in
   error gets one disconnect and connect and one retry; a group with
   `gap: true` gets a 14-day backfill.
3. What became of the last report's orders (`TODAY.orders-status.md`), the
   scorecard (`TODAY.scorecard.md`, with the rule review on a WEEKLY run),
   the earnings and headlines (`TODAY.events.md`) for the held longs, the ADDs
   not held, every ticker with an open order and every name the last report
   wanted to buy. On every run also `TODAY.bench-archive.md`: the archived
   bench names (`.whatsapp/bench-archive.json`, deactivated from the ADD ledger
   because they were far from an entry) re-read with the chart reads.

   On every run also `TODAY.adds.md` (`scripts/add-check.py`): for every held
   long, the shares ADD TO HELD allows or the one thing blocking it.

   On every run also `TODAY.core.md` (`scripts/core.py`): THE MARKET GATE (SPY's
   close against its 200-day: ON means no BUY but SPYM and hedges, and resting
   buys of other names are cancelled), what the SPY core (SPYM) holds, and the
   SPYM order for the money left idle. Preflight prints the gate's line.

   On every run also `TODAY.ideas.md` (`scripts/report-ideas.py`): every
   ticker with a bullish report or PDF idea, not held and not on the ADD
   ledger, screened into WATCHLIST (passes the mechanical gates) and BENCH
   (one gate short); the bench is kept in `.whatsapp/report-bench.json`. Its
   READY block is the queue of at most six names the analyst must answer.

It writes `TODAY.run.json` and ends with the lines for the analyst's prompt:
TODAY, DEPTH, PREV, `fullDetailDays`, the session and what the prices are.

**Exit code 2 is a stop.** Read the `STOP:` line and act on it:

- The dashboard does not answer: start it and run the preflight again.
- The MCP smoke test failed: the analysis cannot be built. Stop.
- WhatsApp is `qr` or `disconnected`: the user has to scan the QR at
  http://localhost:3000. Stop (unattended: notify).
- The reconnect failed with "The browser is already running for
  …/.stock-recommender-wa/session": an orphaned headless Chrome holds the
  session lock. It is the app's own automation browser, not the user's Chrome:
  kill only processes whose command line has
  `--user-data-dir=<home>/.stock-recommender-wa/session`, then run the
  preflight again. The session is on disk, so no QR is needed.
- The sync failed twice: stop and show the error.

**Not a stop:** a Zesty login that failed (the preflight says so and goes on
with the stored book: tell the analyst the book is the last successful sync),
or a script of step 3 that failed (tell the analyst which block is missing).
If the smoke test passes but this session has no `mcp__stock-recommender__*`
tools, tell both agents to use the shell bridge, `python3 scripts/mcp-call.py`,
and say so in the report.

Then, what the script cannot judge:

- **Average cost.** Zesty's average cost is the cost of the shares still held,
  so it moves on a partial sell. That is expected and reliable: report it,
  don't flag it. `cash_balance` is all the cash and counts in the book's value;
  `buying_power` is what a new order can spend, lower while a buy is open.
- **A stop that filled.** When the orders status shows a filled stop that
  closed a position which is an ACTIVE or AGING ADD, write it on the ledger row:
  `record_main_analyst_add` with the ticker, the row's own `addedOn` (so the
  date does not move) and its note plus "STOPPED OUT <date> at <price> (<qty>
  sh bought at <price>, stop <stop>)". The note is the record the analyst
  learns from; it sets no condition. The name comes back on its own merits
  (the playbook's THE WHIPSAW, then a TECHNICAL BUY), never on a message from
  the main analyst. Do not deactivate the row: only a SELL from the main
  analyst or an exited EXPIRED/INVALIDATED row is deactivated.
- **Cash that moved with no trade**, with the claude.ai Zesty connector,
  read-only tools only (load them with ToolSearch; if the connector is missing,
  skip this and say so): `get_dividends`, then `get_movements`. And always
  `get_movements` with `type: "deposits"` and again with `"withdrawals"`: a
  movement newer than the preflight's "last deposit or withdrawal on record"
  means the performance numbers are off until
  `scripts/set-performance-anchor.ts` is refreshed. Say so, and tell the
  analyst.
- No `preview_*`, `confirm_*` or `cancel_order` call belongs in steps 0 to 6:
  orders are only ever prepared in step 7, and only placed after the user
  approves them there.
- `newMessages` and `newMedia` are what this sync added. The live listener
  stores messages as they arrive, so a small number does not mean a quiet day.

## 4. Prepare the corpus, then analyse

Three kinds of agent, in order: the digester, a reader for each long report,
then the analyst. The digester marks off-topic chatter and reads the images,
so the analyst's context holds neither.

**If an agent dies on a usage limit, do not resume it.** A resumed agent
re-sends its whole context uncached and usually dies again on the next turn.
When the limit resets, start a NEW agent with the same prompt: saved digests
persist, so little is lost.

### 4a. `media-digester` (Sonnet at medium effort)

> Prepare the corpus for TODAY's analysis: run the noise pass, then digest the
> pending media, at most 30 files, and report what is still pending.

Run it again while its report says messages or files are still pending. Keep
its report: messages classified and marked as noise, files digested, chart
skills loaded, newspapers discarded, unreadable files. The noise pass only marks
(nothing is deleted, and 👽 USA Trading is exempt); if it could not run,
unclassified messages are treated as relevant, so the cost is a noisier bundle,
not a wrong one.

### 4a-bis. `report-reader` for each long report (Sonnet at medium effort)

A PDF of more than 25 pages does not fit beside 29 other files: its chart and
table pages are read as images, and a 100-page note is a whole run. The
digester leaves those pending. Reports and ideas PDFs are one of the four
reads the playbook decides on, so they are read in full here:

```
python3 scripts/mcp-call.py long_reports '{"days": N}'    # N = fullDetailDays
```

(or the `long_reports` MCP tool when this session has it). For each report it
prints the runs it needs: one, or one per 60 pages plus a run that assembles
them. Start a `report-reader` agent per bullet, with the bullet as the whole
prompt and the model its bracketed note names (`haiku` reads the parts,
`sonnet` assembles and finishes: the assembly opens a sample of exhibit pages
to check the cheaper model's notes, and a part it finds misread is re-read
with Sonnet). Different reports, and the parts of one report, run in parallel (at
most four agents at a time); an `Assemble` run starts only when every part of
its report has finished. If this session has no `report-reader` agent type
(it was added after the session started), use a `general-purpose` agent whose
prompt is "Follow `.claude/agents/report-reader.md` exactly. Your job: <the
bullet>".

Call `long_reports` again when they finish: a report still listed was not
read in full. Start a NEW run for it once (never resume one that died on a
usage limit); if it is still listed after that, go on and tell the analyst
which report and which pages are unread. Keep each reader's report: pages
read, ideas saved, pages left.

A run costs about as much as the whole batch pass, so a day with three long
reports adds several runs. That is the price of reading them; do not skip
this step to save time. Unattended, it runs the same way.

### 4b. `stock-analyst` (Opus at high effort)

Fill the prompt from the preflight's last lines and from `TODAY.run.json`:
TODAY, DEPTH, PREV and `N` (`fullDetailDays`).

**The user's notes for this run.** When `.whatsapp/next-run.md` exists, it
holds one-off instructions the user gave between runs, such as stops to
re-issue. Add its contents to the end of the prompt under "The user's
instructions for this run (binding, one time):". Once the report is published,
move the file to `.whatsapp/reports/TODAY.next-run.md`, so it applies once and
the record stays. Unattended runs follow it too: it changes what the report
asks for, not who places the orders.

> Run the analysis for TODAY at depth DEPTH (the playbook's REPORT DEPTH). The
> Zesty portfolio and WhatsApp corpus were just synced, the noise pass ran, and
> the media was digested.
> When this is written: <the preflight's "Session" line: the session whose
> closes the prices are, and whether the market has opened>. The orders are
> for the next open. Title the report with the session and "before the open".
> Zesty change since the last report: <the preflight's diff; any
> performance-anchor warning; or "the Zesty login failed: the book is the last
> successful sync">. Open orders at Zesty: <the preflight's resting stops and
> open buys and sells; or "none">. Buying power: <buying_power>.
> Media notes from the digester and the report readers: <unreadable files;
> long reports read in full today, with their idea counts; any report or
> pages NOT read>.
> The previous report is PREV. Read these three before you write <or: which
> one is missing>: `.whatsapp/reports/TODAY.orders-status.md` (what became of
> PREV's orders, from the broker), `.whatsapp/reports/TODAY.scorecard.md` and
> `.whatsapp/reports/TODAY.events.md`. Also read
> `.whatsapp/reports/TODAY.adds.md` and apply ADD TO HELD: a name with a share
> count gets a BUY row, or its HOLD row says "ADD blocked:" and why; every
> other held row names its blocker in a few words. Also read
> `.whatsapp/reports/TODAY.core.md` and apply THE SPY CORE AND THE MARKET GATE:
> state the gate in the market summary; while it is ON nothing is bought but
> SPYM and hedges, and every resting BUY of another name gets a cancel entry in
> the orders file; a BUY that cash cannot pay is funded by a must-fill SELL of
> SPYM that it waits for; the last order is "BUY n sh SPYM — CORE:" for what
> the other orders leave idle, less THE RESERVE when core.md says it is OPEN
> (the pre-sized buys of new names that only the gate blocks, listed in the
> orders file as `"reserved": [{"ticker", "qty", "price", "why"}]` beside
> `"orders"`); the SPYM row is "HOLD n sh = $X — CORE: …" with
> no stop. Also read
> `.whatsapp/reports/TODAY.ideas.md` and follow your REPORT-IDEA QUEUE section:
> every READY name gets a full read and a verdict (BUY, WAIT with a trigger, or
> REJECT), recorded with `report-ideas.py verdict`; at most 2 new names from
> report ideas are BUYs in one run. Also read
> `.whatsapp/reports/TODAY.bench-archive.md`: a name it flags as PASSES OWN TREND
> or DIP-BUY BASE (a rising 200-day, the close back above it) is a candidate to
> bring back to the bench with `record_main_analyst_add`, and the report's
> 💡 section says so in one line with its trigger; archived names that still fail
> stay archived and are not mentioned.
> 1. Call `corpus_status`; if the newest message is over a day old, stop and say
>    so. If it shows undigested media, digest it per your step 0.
> 2. Call `analysis_bundle` with `fullDetailDays: N`.
> 3. Write the report per the playbook and your instructions, at depth DEPTH.
>    Line 2 of the file is `Depth: DEPTH`.
> 4. Open the report with a **🩺 Portfolio health** section, before the market
>    summary, computed from the bundle's Portfolio, Performance, RRG and ADD
>    ledger blocks at live prices:
>    - Performance: 3M / 6M / YTD vs SPY, QQQ and the main sector ETF, the
>      drawdown from peak, and which way the windows disagree.
>    - Composition: % by sub-sector and theme (longs only), with the 35% / 60%
>      flags; cash %, and how much of it open orders have reserved.
>    - Hedges, from the bundle's "Hedges held" table: capital tied up, short
>      exposure, coverage (short exposure ÷ covered exposure), P&L since entry
>      and trading days held; which goes first when the theme is over its cap,
>      the trim or the hedge.
>    - Stops: one row per held long with the report's stop, what rests at Zesty
>      (from the bundle's "Orders at the broker" block) and the exact order to
>      place when nothing rests or it no longer matches. A trailing level comes
>      from the bundle's "Highest close since entry" table. Give each resting
>      stop's distance in ATRs from the scorecard's "Volatility and stops"
>      table, and resolve every row of its "WHIPSAW watch" (re-enter per the
>      playbook's THE WHIPSAW, or why not).
>    - ADDs not held: one line each, a sized BUY or its single blocker, with the
>      swap when the blocker is a cap.
>    - The benchmark row (SMH) while the book trails it on 6M and YTD.
>    - Costs, from the bundle's "Costs" section: the commission of each order
>      in $ and of the session's orders together, what the cash earns per week,
>      what the hedges' capital gives up per week, and each window's return
>      against the Performance table's Cash column.
>    - Last report's orders, from the orders status: one line per order that
>      did not fill, saying re-issued, replaced or dropped and why; fills at
>      their fill price.
>    - Risk: for every BUY, the $ lost at its stop and that as a % of the book,
>      against the 0.75% budget; held names over twice the budget.
>    - Scorecard: two lines on what it shows, and what you changed because of
>      it. One more line from its trade journal: payoff and profit factor for
>      the report's trades and the user's (not the win rate), with "small
>      sample" under 30 closed trades. On a WEEKLY run, the rule review in three lines and at most one
>      "Proposed rule change:".
>    - Winners vs losers: the share of the book in positions losing money vs
>      making it, and whether the largest weights are the best or worst trends
>      (Chartizard rule 2).
>    - Rule breaches: holdings below a falling MA200 (rule 7), ledger ADDs that
>      are EXPIRED, INVALIDATED or flagged ⚠, sectors above their cap
>      without a trim, and every row of the scorecard's "Open positions
>      against LOSS DISCIPLINE" table (past the 10% loss cap or the 20-session
>      time stop) with the order that cures it.
>    - Change since the last report (the 🩺 and 💡 sections of PREV, and the
>      Zesty diff above): what was traded, and whether the last session's
>      recommendations were followed.
>    - The top three fixes, each with shares and $ at live prices.
>    Keep it to the health table, the stops table and at most ten lines of
>    prose.
> 5. **Order size.** An order worth less than 1% of the book's total value is
>    not a fix: report the breach it would cure as "within tolerance" with the
>    $ amount, and don't list the order. Exceptions: an order that closes a
>    position, or one triggered by a stop, an invalidation level, a main-analyst
>    SELL, the 10% loss cap or the time stop (the playbook's LOSS DISCIPLINE). Placing or moving a resting stop is not an order row at all: it goes
>    in the Stops table.
> 6. Save the report to `.whatsapp/reports/TODAY.md`, before any optional check.
> 7. Save the recommendations to `.whatsapp/reports/TODAY.json` as
>    `{"recommendations": [...]}`, one object per ticker in the report's 💡 section
>    plus one per hedge instrument (on a DAILY run that is the short list the
>    playbook allows, and every held ticker is always in it), each with exactly: `ticker`, `company`,
>    `action` (BUY|SELL|HOLD), `confidence` (0-100 number), `entryPrice`,
>    `priceTarget`, `stopLoss` (strings or null, live-priced), `reasoning` (the
>    rationale with its dated evidence), `mentions` (corpus mentions this
>    session), `sources` (short dated source labels). Rows that are orders come
>    first and their `reasoning` starts with the order itself ("BUY 67 sh ≈
>    $701 — …"); a row for a held ticker that is not an order starts "HOLD 16
>    sh = $6,814.88 — "; any other row for a ticker that is not held starts
>    with "Not held — ".
>    `entryPrice` starts with the live price as a plain `$` number.
> 8. Save the orders this report asks for to `.whatsapp/reports/TODAY.orders.json`
>    as `{"orders": [...]}`: every order row of the 💡 section and every
>    "To place" cell of the Stops table, in the order they should be sent, each
>    with `ticker`, `side` (buy|sell), `type` (limit|stop|trailing_stop; a buy
>    is always a limit: there is no buy-stop), `qty`
>    (whole shares), `limitPrice` or `stopPrice` or `trailPercent` (numbers),
>    `timeInForce` (day|gtc), `source` ("order" or "stop"), `stopTriggered`
>    (true when a fired stop or an invalidation is the reason for the sale),
>    `mustFill` (true for a sale a rule requires; its `limitPrice` is then 0.5%
>    under the last regular-session price, per the playbook's HOW ORDERS ARE
>    PRICED), `attachStop` (for a BUY that opens a new position: the stop
>    level, a number, sent with the buy, and that position then has no
>    separate stop entry; null otherwise),
>    A resting order the report takes back (THE MARKET GATE cancels resting
>    buys) is `{"ticker", "side", "type": "cancel", "orderId": <the broker's
>    id from TODAY.broker-orders.json>, "source": "order", "why"}`, listed
>    before the orders it frees money for.
>    `condition` (what a later run does from a close, such as "cancel if
>    unfilled by the 29-10 close", or null; never something to watch at the
>    open or to do by hand: per the playbook's EVERY ORDER IS ONE THE AGENT CAN
>    PLACE, such a name is a standing conditional, not an order), `waitsFor` (the order that must fill first,
>    such as "BUY 10 EBAY", or null) and `why` (one line). An empty list when
>    the report asks for nothing.
> 9. Return: the depth, the chart skills you loaded (or "none"), both paths,
>    the 🩺 Portfolio health section verbatim (with its Stops table), and a
>    table of ticker / action / confidence / entry / stop plus the hedge line.

## 5. Publish to the web

```
python3 scripts/publish-check.py TODAY            # the checks alone
python3 scripts/publish-check.py TODAY --publish  # checks, backup, publish, verify, snapshot
```

The checks, the same every day: the shape of every row; each BUY's and held
SELL's entry price within 2% of the market; shares × price against the stated
$; no sale for more shares than are held and buys that fit in buying power;
every held ticker has a row; no discretionary SELL within three sessions of
its own results (fired stops and must-fill rule sales still go; a BUY is not
blocked by a results date); no BUY that loses more than the risk budget at its stop; no
BUY (an ADD included) of a name that is not above its 50-day average with a
rising 200-day (OWN TREND; `chart-read.py` prints the reading; a row marked DIP-BUY TRACK is judged on the 200-day alone); no
BUY of a leveraged long fund, no new stop more than 10% under its entry, and
no discretionary SELL of a held long that is losing money, still above its resting stop and inside the 10% cap (THE STOP IS THE EXIT; `--waive-sale=NOK` only when the user asks for the sale); every held long more than 10% under its cost sold (or, for an ACTIVE or AGING
ADD, trimmed); the orders file agrees with the order rows, and a must-fill sale is priced under
the market; while THE MARKET GATE is on, no BUY but SPYM and hedges and every
resting buy of another name cancelled; and no more than 5% of the book left
idle (THE SPY CORE: it goes into SPYM; what THE RESERVE sets aside does not count
as idle, and the SPYM order may not spend it). The core itself is outside the stop,
lock, trend, add and loss-cap checks.

Two options, for what is the user's call or a moving market rather than a
slip: `--waive=NOK` when the user has chosen to sell a name into its results
(its earnings failure becomes a "WAIVED by the user" note; say so at the top of
the report), and `--reprice` on a run written while the market is open, which
moves every must-fill sale to 0.5% under the live price in the orders file, the
rows and the report before checking.

Run it without `--publish` first. On `FAIL`, fix what is a slip of shape or
arithmetic in the JSON yourself and run it again; anything else (a price that
is off, a discretionary sale into results, a size over the risk budget) goes back to the user:
stop and ask instead of publishing. Unattended, do not publish: notify with the
failed check and end the run.

With `--publish` it backs up the live set to `.whatsapp/recs-backups/`, POSTs
`{"recommendations", "narrative", "date"}` to `/api/recommendations` (which
REPLACES the whole table, stores the report for the dashboard and appends each
verdict to the per-ticker wiki), confirms the dashboard took it, and saves the
book this report was written against to `TODAY.portfolio.json` for tomorrow's
diff.

The digests from step 4 are already in the database, so the web sees them
without this step.

## 6. Phone page

The computer stays home, so the report also goes to a private Claude artifact
the user opens from the Claude app on the phone. It is one page with one fixed
link, replaced on every run:
https://claude.ai/artifact/QemrZbre8TisFcb3VT9zXx

1. `pnpm exec tsx scripts/report-page.ts TODAY` writes
   `.whatsapp/reports/TODAY.html` from the files of step 4: the orders
   first, then the same orders as one block of text to paste into the Claude
   app (where the Zesty connector previews them and places what the user
   approves there), the standing conditionals, the book, then the full report. It is a
   plain renderer — no model call, no API credits. Its banner says what the
   prices are (closes, pre-market, intraday or a weekend) from the report date
   and the New York clock, so render right after the analysis.
2. Load the Artifact tool with ToolSearch, `read` the link above (a publish to
   an artifact this conversation has not read is refused), then publish
   `.whatsapp/reports/TODAY.html` with `url` set to that link and no `icon`.
   Never publish without `url`: that would create a second page and leave the
   phone on yesterday's report.
   **No Artifact tool in this session?** Use the `mcp__claude-artifacts__*`
   tools: `read_artifact` the link, `list_files` with its slug, then
   `publish_files` with that `slug`, its `version` as `base_version`, and
   `.whatsapp/reports/TODAY.document.html` as `index.html`. Never publish
   without `slug`.
3. The page stays private. Don't share it or change who can open it.

Only publish a report that passed the checks of step 5. If both sets of
tools are missing or the publish fails, say so and finish the run: the dashboard already
has the report.

## 7. Orders at Zesty, with the user's approval

The report's orders and the stops it asks for can be sent to the broker from
here, but never on the run's own authority: the user approves each one first.
Skip this step, and say so, when the run is unattended (`/daily-run
unattended`, a scheduled or `/loop` run, or no answer to the question below),
when `TODAY.orders.json` is empty, or when the Zesty connector is missing. The
phone page already carries the orders either way, as text the user can paste
into the Claude app. `/daily-run orders` runs this step alone on today's
report: sync Zesty first (`python3 scripts/preflight.py --no-sync` is not
enough: make the four connector reads of steps 0 to 3, then
`python3 scripts/zesty_sync.py`) so the open orders are current.

1. Read `.whatsapp/reports/TODAY.orders.json`. Check each order against the
   book and the open orders of step 1 (re-read both if the run took long):
   - drop a stop that already rests at the same level and quantity;
   - a resting order that the new one replaces is listed as "cancel, then
     place", and is cancelled only with its own approval;
   - for each ticker, the open sell quantities plus the new ones cannot exceed
     the shares held;
   - an order with `waitsFor` is listed but not sent until that order has
     filled, and comes back on the next run. The exception is a stop on shares
     that are held today and stay free once the pending sale is counted (the
     3 left after a trim of 2): it can rest now;
   - a sell stop cannot be previewed while a buy order for the same ticker is
     open (the broker answers "Insufficient buying power"): offer the buy, and
     leave the stop for the run after it fills;
   - the buys together fit in `buying_power`.
2. `get_market_status`, and `get_us_trade_options` for any ticker whose order
   type has not been used before. Translate each order:
   - a BUY or SELL becomes a **limit** order, `timeInForce: day`, at the
     file's `limitPrice`. A sale with `mustFill: true` is re-priced at 0.5%
     under the last regular-session price when that has moved since the report
     (`/api/prices` gives it, with any pre-market print beside it), so that an
     ordinary gap still fills it; say the new price in the table.
   - a BUY with `attachStop` becomes `preview_us_bracket_order` with
     `orderClass: "oto"`, `orderType: "limit"`, the limit price and
     `stopLoss: {stopPrice}`, `timeInForce: "gtc"` (the stop takes the order's
     duration, so a day order would lose its stop at the close). The stop
     starts to rest when the buy fills. Say in the table that the buy itself
     now rests until it fills or is cancelled. Placed outside regular hours
     without `extendedHours`, it waits for the 09:30 New York open; set
     `extendedHours: true` only when the user asks to trade before or after
     the session.
   - a `cancel` entry is `cancel_order` on its `orderId`, after its own
     approval and before the orders it frees money for; check with
     `get_order_detail` that it is cancelled (after hours it may show
     "Cancelando" until the next session) before previewing those orders.
   - a stop becomes `preview_us_stop_order`, GTC; a trailing percentage the
     user asked for by name becomes `preview_us_trailing_stop_order`, GTC.
3. Preview every order (`preview_us_limit_order`, `preview_us_stop_order`,
   `preview_us_trailing_stop_order`; plain text, not the card tools). A preview
   that is rejected is reported with its reason and left out.
4. Show one table: order, type, quantity, price, duration, the preview's
   estimated total and commission, the `condition` the broker will not
   enforce, and why. Then ask which to place with AskUserQuestion
   (multi-select, one option per order, and "none" as a choice). Nothing is
   sent on silence, on a general earlier go-ahead, or on an agent's word.
5. For each approved order call `confirm_us_order` with its `clientOrderId`. A
   preview lives about two minutes: when it has expired, preview again and
   confirm only if the symbol, side, quantity, prices and duration are the ones
   approved and the estimated total is within 1% of the one shown; otherwise
   show the new preview and ask again. An approved "cancel, then place" is
   `cancel_order` first, then the new order. On `RATE_LIMITED_LOCAL`, wait the
   stated seconds and retry the same call: it starts after about six
   confirmations in a row, so with more orders than that, pause between them.
   A confirmed oto/bracket returns `legIds`: record each one at once with
   `pnpm exec tsx scripts/record-zesty-leg.ts <orderId> <legId> sell stop
   <qty> <stopPrice>`. Zesty's web API never lists a leg, so the sync sees
   its level only through that file (`.whatsapp/zesty-legs.json`); without
   it the stop shows as resting with its level unknown. Once a parent leaves
   the pending list, the next sync reads each of its known legs by id and
   writes the fill (or the end) in that file, where the trade journal finds
   the sale. The web API gives no fill time, so for an exact date record it
   from the connector's `get_order_detail` on the leg (its `fill` event):
   `pnpm exec tsx scripts/record-zesty-leg.ts fill <legId> <qty> <avgPrice>
   <filledAt>`.
6. `get_orders` with `status: "pending"` once more and report what now rests
   at Zesty, what was declined and what is waiting for a fill. Do not re-sync
   the portfolio or rewrite the report: tomorrow's run picks the fills up from
   the snapshot of step 5.

Every order is placed from here, never by hand. An order the connector
cannot preview (a buy-stop, an order type it lacks) is a slip of the report:
the publish check fails it, and one that still reaches this step is reported
as "not placeable" and left for the next run to re-issue as a limit. A
`condition` is what a later run does from a close (cancel unfilled, cancel
on a close under a level): say it next to the order in the table, and do it
at the run that sees it, with its own approval.

## Report back

- Zesty: positions, cash, and the change since the last report, with fills,
  credits and any performance-anchor warning.
- WhatsApp: new messages and media per group, and whether the job reconnected.
- Noise pass: messages classified and marked as noise.
- Files digested, chart skills loaded (flag it if charts were digested without
  `technical-analysis`), newspapers discarded, and anything left undigested.
- Long reports: each one read in full (pages, ideas saved), and any report or
  pages left unread.
- The depth of the report, and the scorecard's two lines.
- The 🩺 Portfolio health section, with the stops that are not resting at Zesty
  and the order to place for each.
- The agent's actions table and hedge line.
- The report path, the portfolio snapshot path and the backup path.
- Which publish checks ran and passed.
- The phone page link, and whether tonight's report is on it.
- The last report's orders: which filled and at what price, which expired,
  and what the new report did with each.
- The orders offered in step 7: which were approved and now rest at Zesty,
  which were declined, rejected or left waiting for a fill.
