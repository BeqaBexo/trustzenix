# ADR-0016 · Solana Devnet rail: implementation decisions

**Status:** accepted (2026-12-04) · **Spec:** `spec-solana.en.md` §2, §4, §5, §6 · builds on ADR-0008 (stack
mapping) and ADR-0015 (accounts). Every rule of the spec is kept: fail closed, rail chosen by code, keys only in
the vault, the fee payer co-signs only bytes we built, status only from on-chain balance deltas, devnet guard,
`delivered + refund == held` or nothing is sent.

**Decisions where the spec leaves room or where a better option exists**

1. **No solana-py.** Transactions are built with `solders` only; the five instructions we need
   (ATA `CreateIdempotent`, SPL `TransferChecked`, `ApproveChecked`, `Revoke`, Memo) are packed by hand in
   `rails/solana/tx.py` (tested against the real programs). JSON-RPC goes through `httpx` like every other
   external call (timeouts, 3 retries 0.5/1/2 s). One small, auditable surface; the co-sign check compares exact
   message bytes we produced.
2. **Two clusters, one code path.** `SOLANA_CLUSTER=devnet` talks to the public RPC (genesis hash checked at
   start, URL must not contain `mainnet`, mint decimals must be 6). `SOLANA_CLUSTER=localnet` runs the **real**
   SPL Token / ATA / Memo programs in-process (LiteSVM, shipped inside `solders`): allowances, balances and
   failures are enforced by the same on-chain code as on Devnet. It exists for tests and the offline demo only
   (refused unless `DEMO_MODE=true`), its touched accounts are persisted in the keys volume, and the UI labels
   it "Local SVM · simulated" with no Explorer link. Any other value refuses to start (E16).
3. **One budget, two settlement assets.** A Solana-capable merchant signs a quote with both prices
   (`price_gel`, `price_usdc`). The cart keeps its GEL total (the owner's budget, approvals and alerts stay in
   one currency) and gains a signed `settlement` block — `rail=solana, asset=USDC, amount, to=<registry
   wallet>, unit prices` — inside `cart_hash`. No money is converted: the merchant set both prices. The USDC
   ceiling is the mandate's signed `rails.budget_usdc`, enforced twice: by the Policy Engine (R2) and, in
   delegate mode, by the SPL allowance on-chain.
4. **Mandate:** `terms.rails = {allowed: ["tbc","solana"], budget_usdc}` is optional and dropped from the
   signed payload when absent, so every existing mandate keeps its hash. Adding a rail or raising
   `budget_usdc` counts as widening the mandate → step-up.
5. **RailRouter** (`rails/router.py`, pure): candidates = mandate rails ∩ merchant `accepted_rails` ∩ active
   methods (card = a bound card; solana = an active payment method and the rail not halted); the card is
   removed when the GEL total exceeds the bank per-transaction or remaining daily cap; then `preferred_rail`,
   then mandate order. Empty → the cart is blocked `no_rail`. The choice is signed into the cart, so the token
   inherits it. Switching rails on the approval card is P2 (a new cart = a new quote).
6. **Policy:** one new check `rail` (R1 method ready, R2 USDC budget, R3 payee = registry `solana_wallet` and the
   merchant accepts the rail). Bank caps do not apply to a Solana settlement. The quote's signed USDC total is
   re-checked in `chain_integrity`. An address found in merchant text never reaches a transaction.
7. **Provider:** `SolanaProvider` speaks the same status words as TPay (`WaitingConfirm` = held, `Succeeded` /
   `PartialReturned` after settle, `Returned` after refund, `Failed`), so the Hold-to-Verify service, kill switch
   and reconciler stay one flow; `payments.provider` selects the adapter, `payments.currency` says the unit
   (USDC rows hold 6-decimal base units and never count toward the bank card caps). The detailed per-transaction
   state machine lives in `solana_txs`. A refund *after* settle is refused (the custodial escrow has already paid
   the merchant) — the receipt says so.
8. **Escrow is custodial** (our server wallet, not an on-chain program) — stated in the README and on the
   receipt. Invariant `escrow balance ≥ open holds` is checked every 60 s; a violation halts the rail
   (`rail_state`), which also blocks new holds. Holds older than `SOLANA_HOLD_TTL_MIN` are refunded
   automatically.
9. **Vault:** AES-256-GCM envelope per key (own DEK, 96-bit nonces), AAD = `kind|user|pubkey`, master key
   `WALLET_MASTER_KEY` (base64, 32 bytes). In demo mode a dev master key is generated once in the keys volume,
   like the Fernet data key.
10. **Wallet linking** uses the Wallet Standard protocol implemented in a small Angular service (no SDK, no CDN):
    ownership by `signMessage` over a SIWS-style text with a single-use 5-minute nonce, then a server-built
    `ApproveChecked` that the wallet signs and we co-sign only if the message bytes hash to what we issued.

**Consequences.** `control_plane/rails/` (router, solana/{amounts,tx,vault,client,localnet,verify,guard,
methods,provider,reconciler}); migration `0010`; third merchant `merchants/mshenebeli/`; attack A-SOL-1; tests
`tests/test_solana_*.py` run on localnet, `pytest -m devnet` runs the same flows on Devnet when funded.
