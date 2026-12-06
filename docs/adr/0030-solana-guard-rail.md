# ADR-0030 · Solana as a Guard rail

**Status:** accepted (2026-12-06) · builds on ADR-0016 (Solana rail, custodial escrow), ADR-0024 (Guard),
ADR-0028 §D (rails).

## Context
The Guard paid only with cards (TBC, Flitt). Solana served only the old cart flow (ADR-0016). ADR-0028 §D said
Solana would join the Guard once it had hold/capture/refund semantics there. The user asked for it and asked
that the payee wallet be created by us.

## Decision
1. **Same contract.** `rails/solana/guard_rail.py` (`SolanaGuardRail`) implements the Guard's
   `PaymentProvider`. It reuses the same on-chain code as the cart flow: `SolanaProvider.send_hold` /
   `send_settle`, the idempotent ledger, and verification by balance deltas.
   - The 110 amount block = a USDC hold, buyer → escrow.
   - Approve = settle, escrow → payee.
   - Reject or timeout = release, escrow → buyer.
   - Paid within limits = hold, then settle at once.
2. **Amounts.** The Guard's limits stay in the company's base currency (GEL), as before. The chain is paid the
   offer's own USD amount **1:1 in USDC**: no rate is guessed, and an offer in any other currency is refused
   (`currency_not_supported`). `SOLANA_MAX_ORDER_USDC` caps each order (`above_rail_cap`).
3. **Payee wallet.** The payee is `platform_settings` `payments.solana_payee` (a public address the platform
   operator may set). Otherwise it is the platform's own demo payee wallet, a new system key `payee`. That key
   is created at start-up and sealed in the vault like the escrow key. An address found in merchant or
   catalogue text never becomes a payee. An invalid setting refuses the payment (`payee_invalid`), so nothing
   moves.
4. **The company's wallet.** It is the company's active Solana payment method, linked in Settings → Payments
   (managed or delegate). With no wallet, the rail cannot pay and nothing starts (`no_payment_card`, as for a
   card).
5. **Refund after settle is refused.** The escrow has already paid the payee (ADR-0016 §7). The transaction is
   marked `refundable: false`, so the UI shows no button. A forced call gets `refund_refused`.
6. **Choice is data.** The agent setting `payment_rail` gains `SOLANA`. The rail is used only when
   `SOLANA_ENABLED=true`; otherwise the Guard falls back to the card rail, as for an unconfigured Flitt.
7. **State only from the chain.** `get_status` reads confirmed `solana_txs` rows. A row still built or sent
   = unknown, and the Guard asks again; it never assumes. What the later steps need (order, buyer, payee, USDC
   amount) is stored in `payment_transactions.rail_json` before the hold is sent.
8. **Escrow invariant covers both flows.** `platform_open_holds_base()` now counts every confirmed hold that
   has no confirmed settle or refund, whichever flow made it (migration 0040).

## Consequences
- To demo: set `SOLANA_ENABLED=true` and `SOLANA_CLUSTER=localnet` in `.env`. Localnet runs the real SPL
  programs in-process and needs no keys or secrets. Then link a managed wallet (localnet tops it up with test
  USDC) and pick "Solana (USDC)" as the payment rail.
- Devnet works the same way with Circle's devnet USDC; it needs a funded fee payer.
- Tests: `tests/guard/test_solana_guard.py` on localnet covers:
  - 0 = settled to the payee;
  - 110 = held, then rejected → USDC back;
  - 120 = waits, then pays;
  - refund refused;
  - no wallet → nothing starts;
  - a bad payee setting → nothing moves.
