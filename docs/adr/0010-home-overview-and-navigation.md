# ADR-0010: Home overview and navigation

Status: accepted (2026-12-03, requested by the product owner)

## Context
Spec §13 lists six screens and opens on the live purchase. In use, the owner wants a main screen with
the overall picture first, and the purchase detail one click away.

## Decision
- `/` is **Home**: the trust diagram for the latest purchase, a "new task" composer (the primary action),
  "needs your attention" (pending approvals), this month's numbers and recent purchases.
- `GET /overview` is a read model for Home (one round trip, Operator session, no writes, whitelisted fields).
- `/purchase` is the **purchase history**; `/purchase/:id` the live detail (steps, comparison, checks,
  approval). The spec's six screens all stay reachable.
- Navigation: Home, Purchases, Rules, Receipts, Delivery & refunds, Security · Attack Lab, then
  Notifications. Phone tabs: Home, Purchases, Rules, Receipts, Security (Delivery is linked from Home
  and from each held purchase).
- The monthly budget sits in the top bar on every screen.

## Consequences
Telegram (planned) becomes ADR-0011.
