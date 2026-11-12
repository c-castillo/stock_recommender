---
name: bench-archive
description: Re-read the archived US bench names (far from an entry, deactivated from the ADD ledger) and say which are back near a technical entry or a dip-buy base. Read-only, no agents, nothing published.
disable-model-invocation: true
---

# Bench archive: re-read the names parked far from an entry

The US bench holds only names near a TECHNICAL BUY or a DIP-BUY TRACK entry.
The rest sit in `.whatsapp/bench-archive.json` (ledger rows deactivated, notes
kept). The weekly run re-reads them on its own; this does it on demand, for
instance when a sector starts to trend. No API credits, no agents, no orders.

1. `python3 scripts/bench-archive.py` (it runs `chart-read.py` on every
   archived name that has a revive condition).
2. Show the table as printed. For each name flagged **PASSES OWN TREND** or
   **DIP-BUY BASE** (a rising 200-day with the close back above it), run
   `python3 scripts/chart-read.py <TICKER>` and say what it still needs:
   the close over its 50-day, the Fibonacci support within 1.5 ATR, no DeMark
   exhaustion, the trigger close. Names that still fail get one line, no more.
3. Ask before bringing any back. On a yes, `record_main_analyst_add` with the
   ticker (the old note stays) and tell the user the next daily run will put it
   on the bench with its trigger. Archiving another name is the reverse:
   `deactivate_main_analyst_add` plus a row in `.whatsapp/bench-archive.json`
   with `why_archived` and `revive_when`.
