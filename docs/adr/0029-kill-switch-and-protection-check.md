# ADR-0029: The kill switch stops all agent work · the "security check" tab becomes a protection check

Status: accepted (2026-12-06)

## Context
The owner asked for two things:
1. The "agent active" icon next to the language switcher must be a panic button: one press stops all of the
   agent's work.
2. The "security check" tab: keep it, or replace it with something better.

**Before this ADR, the kill switch** (US-11) stopped the old cart flow: it revoked payment tokens, released
cart holds and deleted the saved card. It did not stop the newer parts:
- the journal agent's search, watch and re-check workers;
- source collection;
- the analyst;
- the Guard's automatic purchases.

**Before this ADR, the security tab** was the Attack Lab (spec §12, US-09). It ran attacks A1–A5 on the old
coffee-merchant cart flow, which is no longer how the product buys (journal → analyst → Guard → rail), and it
ran only in DEMO_MODE.

## Decision

### 1. The kill switch covers every agent path (`control_plane/halt.py`)
- `halt.stopped(session)` is the single question, and every agent entry point asks it first:
  - journal: process_outbox, process_watching, process_changes, queue_auto_buy;
  - sources: collect;
  - analyst: process_outbox;
  - Guard: the auto-buy worker. Claimed rows are marked done and audited as `guard.auto_buy_cancelled`, reason
    `kill_switch`.
  - `guard.start(by="agent")` refuses with `kill_switch_engaged`.
- **Fail closed:** if the switch cannot be read, the agent counts as stopped.
- **Engaging the switch** also ends every purchase *the agent* started that has not reached the bank:
  - 110 and 120 become 313 with reason `kill_switch`, and the limit is freed;
  - an amount held on the card is released at the bank after the transaction commits.
- Left untouched: purchases a person started (the person is still deciding), and payments already at the bank,
  which are asked for their status, never assumed.
- The notification `kill_switch` (a DB template) lists what stopped.
- Releasing the switch only lets the workers run again. Nothing that was stopped restarts by itself.

### 2. The security tab stays and becomes a "Protection check" (`control_plane/attacks/checks.py`)
- It sends attacks on today's flow, each at the exact layer that must stop it:

  | Attack | Layer that stops it |
  | --- | --- |
  | An order hidden in a product title | quarantine |
  | The model saying BUY against the rules | analyst veto |
  | A price rise before payment | revalidation (313) |
  | Spending above the limit | limits (110) |
  | A company source pointing into our network | SSRF guard |
  | A path escaping the catalogue | source guard |
  | A fake link in an SMS template | template rules |
  | An unreadable kill switch | fail closed |

- The checks are real code paths, not mocks of them. Nothing is bought, so the check is safe in production and
  is no longer DEMO_MODE only.
- Which probes run, and their order, is data (`security.checks`). Every word on the screen is in `content_texts`
  (screen `security`).
- A probe that raises counts as **not stopped**: a check that cannot prove protection fails.
- Each run is audited (`security.checked`, with what failed). The tab keeps the audit-log view next to it.
- The old Attack Lab API (`/attacks`) and its tests stay for the old cart flow; its screen is replaced.

## Consequences
- Pressing the panic button stops searching, analysing, auto-buying and paying, and gives held money back.
- The protection check shows the owner, in one click, that each line of defence of the flow they actually use
  is working.
