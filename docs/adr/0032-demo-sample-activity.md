# ADR-0032 · Sample activity in a visitor's demo company

**Status:** accepted (2026-12-06) · builds on ADR-0021 §3 (per-visitor demo), ADR-0024 (Guard).

## Context
A fresh demo company was empty: no requests, payments, notifications or activity. A visitor or a jury saw
blank panels. The user asked for sample data in the Auto Import company, at most 5–6 records per area.

## Decision
1. **Data per industry.** The sample activity is a file, `control_plane/demo_data/<PROFILE>.json`. An industry
   without a file stays empty. Only AUTO_AUCTION_AI has one so far. The file holds:
   - the mandate (rules and the card);
   - six requests;
   - which lot to buy for each, and what happens next (refund or reject);
   - four notification recipients;
   - the limits.
2. **Through the real services, never around them.** For each request:
   - the journal creates and submits it;
   - the agent searches the auction feeds;
   - the Guard buys through the mock bank;
   - refund and reject use the Guard's own calls.

   Statuses, ledger, limit meters, the audit chain, notices and the activity log therefore agree.
3. **Limits do not depend on the rate.** The limits are written in USD. At fill time they are converted with
   the same NBG rate the Guard uses, so the result is the same at any USD/GEL rate:
   - 0 paid;
   - 0 refunded;
   - 110 held, waiting for approval;
   - 313 rejected, hold released;
   - 120 waiting for the overall limit;
   - one request still watching the market.
4. **When.** The fill runs right after `POST /auth/demo`, in the background; the visitor does not wait. It
   runs only for demo companies on test payments (`PAYMENT_PROVIDER=mock`), and only when
   `DEMO_SAMPLE_ACTIVITY=true` (the default; off in tests). A failure is logged and the demo stays usable.
5. **Approval window.** The demo sets `approval_timeout_min` to its maximum (60). The 110 then stays visible
   for an hour; after that the workers move it on as in real use (313, then the waiting 120 is re-checked).

## Consequences
- Tests: `tests/test_demo_fill.py` checks every state and the recipients, and that a real company or an
  industry without a file is never filled.
- More industries: add `<PROFILE>.json`; no code changes.
- The file may also carry a `mandate`: the company's signed rules in the industry's own terms, with the card
  bound on the mock bank's page (the normal binding flow). The Auto mandate allows 300 000 GEL a month and
  80 000 GEL per car, with approval above 40 000 GEL. "Limits & mandate" and the card on Settings → Payments
  are therefore filled too.
- "Purchases" (`/purchase`) belongs to the older cart flow with the café merchants, so it stays empty for
  Auto.
