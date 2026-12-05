# ADR-0004 · TPay has no lookup by merchantPaymentId

**Status:** accepted · **Spec:** §8.2 and E6 say "GET by merchantPaymentId" after a timeout.

## Finding
The official TBC E-Commerce reference (developers.tbcbank.ge, OpenAPI for `/v1/tpay/payments*`) has
no endpoint to find a payment by `merchantPaymentId`; `GET /v1/tpay/payments/{payId}` needs the `payId`,
which a timed-out create call never returned. Per TBC's own rule — "don't guess endpoints" — we do not
invent one, and MockTBC does not offer one either.

## Decision
- On a timeout the payment becomes `pending_bank`; **no second payment is ever created**.
- We send `extra2 = "cart:<16 hex of cart_hash>"`. When TBC's callback arrives with the `PaymentId`,
  the status is re-read via GET and matched back through `extra2` (test: `test_timeout_never_creates_a_second_payment`).
- The reconciler re-reads every unsettled payment that has a `payId` every 15 s.

## Also noted
The spec's skill URL (`raw.githubusercontent.com/TBCBank/ai/main/tbc-api/SKILL.md`) returned 404; the same
SKILL.md text was taken from TBC's "Start with AI" page into `.claude/skills/tbc-api/SKILL.md`.
