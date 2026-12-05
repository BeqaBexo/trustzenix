# ADR-0024: Guard Service: paying for a journal candidate (0 / 110 / 120 / 313)

Status: accepted, 2026-12-05. Source: the user's `TrustZenixLimitPay.txt` (Guard separate from the agent, rolling
24 h limits, statuses 0/110/120/313, re-validation, idempotency, agent lock, audit), ADR-0022 (no card hold) and
ADR-0023 item 9. Decisions taken with the user on 2026-12-05:

1. **Who starts a purchase.** A person presses "Buy" on a candidate. When the company turns on the agent's
   "Automatic purchase" rule (`auto_buy_enabled`, `auto_buy_max_amount`, `require_all_must`), the agent may start
   the same purchase itself. Both paths go through the same Guard. The agent never pays: it only writes an outbox
   row that the Guard worker picks up.
2. **Rail.** For the demo, MockTBC through the existing TPay client (`execute`, saved card, `preAuth=false`).
   The card is the company's active mandate card. A demo company with mock payments uses MockTBC's built-in
   test card (`payments.test_rec_id`, like a card sandbox's test token). Flitt and Solana come later behind the
   same port.
3. **List industries.** Each line is its own transaction with its own limit check. A refused line never stops
   the others.

## Model (migration 0030)
- `payment_transactions`: `id` = transaction_id (UUID, kept unchanged through 110 → 0 and 120 → retry).
  - Request / line / candidate; qty.
  - Amount in the company's base currency (tetri) plus the offer's own amount, currency and the FX rate used.
  - Status `-1` (checking / paying, internal), `0`, `110`, `120`, `313`, and a reason code.
  - `expires_at` (110), `settled_at`.
  - Bank `pay_id` and status.
  - Who started it (`user` | `agent`).
  - Idempotency key.
  - Each check with its numbers.
  - Unique: one live transaction per candidate (status ≠ 313).
- `ledger_entries`: append-only RESERVE / RELEASE / SETTLE, read by the pure Limit Engine
  (`guard/domain`). Used amount = settled in the window + open reservations. A transaction being paid also holds
  a reservation, so two concurrent checks cannot both fit under the limit.
- `transaction_audit_logs`: append-only, one row per status move (from → to, event, actor, data). The audit chain
  gets the same fact in the same transaction.
- Limits are data:
  - Industry: the industry parameter `industry_24h_limit` (rolling 24 h, APPROVAL → 110).
  - Global: the agent setting `global_24h_limit` (rolling 24 h, WAIT → 120).
  - Product: the request's budget (per transaction, APPROVAL → 110).
  - Timings come from `platform_settings` (`guard.*`) and the agent setting `approval_timeout_min`.
- Fix: `request_events`' append-only trigger now lets the demo purge delete rows, like `audit_log`.

## Flow (never a DB transaction open during a bank call)
1. **Check.** Lock the company's guard row (`pg_advisory_xact_lock` on the company).
   - Re-read the offer (still active, price not up by more than `max_price_drift_pct`).
   - Convert to the base currency (NBG rate; no rate = refuse).
   - Run the Limit Engine:
     - DENY: 313.
     - WAIT: 120.
     - APPROVAL: 110 with RESERVE and `expires_at` = now + `approval_timeout_min`; an e-mail goes to the
       starter and the `approval_needed` recipients with a link into the app.
     - Within limits: status `-1` with RESERVE. Commit.
2. **Pay.** Call the bank with `merchantPaymentId` = transaction_id.
   - `Succeeded`: SETTLE, 0, `settled_at`.
   - Definite refusal: RELEASE, 313 `payment_declined`.
   - Unknown (timeout, 5xx): stays `-1` with its reservation. The worker asks the bank (GET) before anything
     else. An unknown state is never "paid".
3. **110.** Confirm (signed in, a company member, Idempotency-Key) → re-validate the offer and the limits
   (minus its own reservation) → pay with the same transaction_id. Reject or timeout → RELEASE, 313.
4. **120.** The worker re-checks every `guard.release_interval_s`. When the global window has room →
   re-validate → pay, or 110 if the industry limit now asks. Past `guard.max_wait_h` → 313.
5. **Journal.**
   - Starting a purchase moves the request to PURCHASING.
   - 0 adds qty to the line (line DONE when complete) and marks the candidate BOUGHT.
   - When nothing is open any more, the request becomes FULFILLED, PARTIALLY_FULFILLED or back to
     CANDIDATES_READY.
   - Every step goes on the request's timeline and to the company's notification recipients.

## Deviations
- The approval link opens the app (sign-in + membership), not a one-click public token. This is the same rule as
  the SMS links (ADR-0006): a forwarded e-mail cannot approve a payment.
- No card hold (ADR-0022): status `-1` + a ledger reservation plays the "hold" role inside our system.

## As built (2026-12-05)
- Code:
  - `control_plane/guard/`: `service`, `limits_data`, `offers`, `journal_link`, `notices`, `worker`, `models`.
  - Endpoints under `/guard`, so they do not collide with the older `/payments/{id}`:
    - `POST /guard/evaluate` (Idempotency-Key).
    - `GET /guard/transactions[?status=…&request_id=…]`.
    - `GET /guard/transactions/{id}`.
    - `POST /guard/transactions/{id}/confirm|reject` (Idempotency-Key).
    - `GET /guard/limits`.
- Journal:
  - A candidate shows "Buy", with a short explanation sheet.
  - A request gets a "Payments" tab.
  - Candidates move NEW → BUYING → BOUGHT, or back to NEW after a retryable 313, or to GONE.
  - The request status table allows PURCHASE from PURCHASING and PARTIALLY_FULFILLED (lists).
  - The Guard's status table allows REVALIDATION_FAILED from the first check.
- UI: "Payments" in the menu (`/c/{slug}/transactions`). Each payment page shows the limit checks with their
  numbers and its history, and for a 110 a countdown with Approve / Reject. The 110 e-mail links here.
- MockTBC: built-in test card `rec_test_4417`, like a sandbox test token. The data key is
  `payments.test_rec_id`.
- Tests: `tests/guard/test_guard_service.py`. It covers 0, 110 (confirm, reject, expiry, lot gone), 120 → room →
  0, price raised, lot closed, bank declined, bank unknown, auto-buy, and company isolation.
