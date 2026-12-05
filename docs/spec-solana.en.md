<!-- Auto-extracted from C:/Users/USER/Desktop/BB/_Project_/TrustZenix/TrustZenix_Solana_Spec_EN.pdf. Tables are flattened; the PDF is authoritative. Other language: docs/spec-solana.md. Approved deviations: docs/adr/. -->

TrustZenix — Solana Devnet Rail: Technical
Specification

v1.0 · English version of the Georgian tab

1. Goal and scope

The Solana Devnet Rail is TrustZenix's second payment rail, next to TBC. It is written as a
separate module ( trustzenix/rails/solana/ ) and connects to the core only through
the PaymentProvider interface. Goal: fully satisfy the Superteam Georgia Solana Track
requirements without changing the core.
What it does: a merchant that accepts USDC is paid by the agent on Devnet using the
same Hold-to-Verify principle: funds are first locked in escrow, after delivery the
merchant receives only the value delivered, and the remainder goes back to the buyer.
Every step is a public Solana transaction with an Explorer link.
Out of scope: mainnet, real money, writing an on-chain smart contract (Anchor program),
custody of users' own wallets (Phantom etc.), GEL↔USDC conversion at a real rate.

1.1 Superteam requirement map

Requirement                         How it is met                                Where
Solana is a functional part of the                                               §4
product                             hold, settle and refund are real Devnet
Shows how the AI agent uses it      transactions that drive order status         §2, §4

At least 1 verifiable Devnet        the agent picks the rail, the Policy Engine  §4.5,
operation                           checks limits, SolanaProvider signs with     §5.4
                                    the agent's delegate key
Test funds only                                                                  §6.1
                                    2 transactions per order; signature and
A wallet button alone is not        Explorer link on the receipt and in the      §2.2,
enough                              Audit Log                                    §3.5
Error scenario                                                                   §6.2
English submission, repo, Devnet    mainnet guard: the system refuses to start   §6.6
link                                unless the cluster is devnet

                                    the wallet is used once, to set the limit;
                                    payments are executed by the agent

                                    E10–E16, incl. full refund on attack

                                    README Solana section and make

                                    solana-proof

1.2 Priority

The rail is P1: work starts only after the core TBC cycle (P0) works end to end and passes
tests. Estimated effort is 3–5 hours. With SOLANA_ENABLED=false the system behaves
exactly as without this module.

2. Architecture

SolanaProvider implements the same PaymentProvider interface as TbcProvider , so
the Policy Engine, Decision Binding, one-time token, Audit Log and kill switch stay
unchanged. Three things are new: a RailRouter that selects the rail; wallets in two
modes; and an escrow wallet that holds funds until delivery is confirmed.

The stack is unchanged: Python 3.12 and FastAPI. For Solana we add solana (solana-py:
AsyncClient , spl.token.instructions , spl.memo ) and solders (Keypair, Pubkey,
Transaction, signature verification). No Node service is needed. The browser gets one
small ES module, for wallet linking via Wallet Standard (§3.5).

2.1 Modules

File                                     Responsibility

trustzenix/rails/router.py               RailRouter : chooses tbc or solana from
                                         mandate, merchant and user settings (§2.4)

trustzenix/rails/solana/provider.py      SolanaProvider(PaymentProvider) :
                                         create_preauth = hold, complete = settle,
                                         cancel = refund, get_status

trustzenix/rails/solana/tx.py            transaction builders: TransferChecked ,
                                         CreateIdempotent ATA, Memo; builds only,
                                         never sends

trustzenix/rails/solana/client.py        RPC wrapper: commitment confirmed ,
                                         timeouts, retries, blockhash handling,

                                         getSignatureStatuses

trustzenix/rails/solana/verify.py        on-chain verification: getTransaction →
                                         meta.preTokenBalances /
                                         postTokenBalances delta must match
                                         expectation

trustzenix/rails/solana/vault.py         WalletVault : key encryption (AES-256-
                                         GCM, envelope), signing in memory; keys
                                         never stored in plaintext

trustzenix/rails/solana/guard.py         cluster guard: checks getGenesisHash at
                                         startup; refuses to run on mainnet

trustzenix/rails/solana/reconciler.py background job every 60 s: escrow on-chain
                                                                 balance ≥ sum of open holds

trustzenix/web/static/wallet-link.js     Wallet Standard: wallet discovery,
                                         signMessage (ownership proof),
                                         signTransaction (approve)

2.2 Two wallet modes (the user chooses)

             A. Own wallet (delegate),        B. Managed wallet
             recommended                      users without a wallet

For          users with Phantom, Solflare or

             Backpack

                  A. Own wallet (delegate),             B. Managed wallet
                  recommended

Where funds live  in the user's own USDC account        in a wallet created by TrustZenix
How the agent     (ATA)                                 and bound to the user
spends
                  the user signs ApproveChecked         the agent signs with the key
Limit             once: the agent key becomes           held in the vault
enforcement       delegate with allowance = mandate
Revocation
                  budget_usdc
Fees (SOL)
                  on-chain: the network rejects         Policy Engine (server side)
                  anything above the allowance, even
                  if our server is compromised

                  Revoke from our UI or directly in     kill switch + mandate revocation
                  the wallet; the agent can no longer
                  spend immediately

                  paid by the TrustZenix fee payer;     same
                  the user needs no SOL

Why this is original: in delegate mode the mandate is no longer just a database row but a
limit enforced by the blockchain. It is a second, independent layer of protection next to
the Policy Engine.

Constraint the developer must know: an SPL token account has only one delegate at a
time. If the user approves another app on the same USDC account, our allowance is
overwritten. Therefore before every hold getAccountInfo checks delegate ==
agent_pubkey and delegated_amount ≥ amount . On mismatch, error E15 is raised and
the user is asked to re-link.

"A wallet button is not enough" rule: the wallet is used once, when linking the method
(approve). Payments are executed by the agent within the mandate. The user only sees
the TrustZenix approval card.

2.3 Keys and escrow

Key               Count         Purpose                       Storage
                  1 per system
fee_payer                       SOL fees and ATA rent;        vault, encrypted
                  1 per system  first signer of every
escrow                          transaction

                                holds USDC from hold until vault, encrypted
                                settle/refund

Key             Count       Purpose                Storage
                1 per user
agent_<user>                spends the Approve     vault, encrypted;
                            allowance in delegate  destroyed when the user
managed_<user>  1 per user  mode                   revokes
                (mode B
                only)       managed wallet         vault, encrypted

Vault: each key is encrypted with its own DEK (AES-256-GCM, 96-bit nonce). The DEK is
encrypted with the master key ( WALLET_MASTER_KEY , 32 bytes, from a secret store or env,
never in the repo). The key is decrypted in memory only while signing and never appears
in logs. One user's key cannot sign for another: user_id is part of the AES-GCM AAD.

The escrow is custodial: it is our server's wallet, not a smart contract. The README must
state this honestly. Each order is traceable on-chain via memo ( tzx:v1:hold:
<order_id> ). Invariant: escrow on-chain balance ≥ sum of open holds. The reconciler
checks it every 60 s and on violation triggers the Solana rail kill switch. Next stage (out of
scope): an Anchor program with a PDA escrow per order.

2.4 RailRouter: choosing the rail

The rail is chosen deterministically, by code, not by the LLM:

  1. Candidates = mandate.allowed_rails ∩ merchant.accepted_rails ∩ the user's
     active methods.

  2. Empty → Policy rejects ( NO_RAIL ) and shows the reason.
  3. Amount above the TBC limit (1,500 ₾ per transaction or 4,000 ₾ per day) → remove

      tbc .
  4. From the remainder, the user's preferred_rail wins; otherwise the first in

      allowed_rails order.
  5. The chosen rail is written into the signed PaymentToken . The agent cannot change it.

The approval card shows the rail ( TBC card •• 4417 or Solana Devnet · USDC ). If both
are allowed the user can switch on the card; switching mints a new token and cancels the
old one.

Currency: a Solana merchant's catalog prices are directly in USDC ( price_usdc ), and the
mandate has a separate budget_usdc . The demo performs no GEL↔USDC conversion.

3. Account and payment method selection

Users sign in with email and password; TOTP or a passkey is the second factor. Every
sensitive action (linking a method, raising a limit, disabling SMS) requires step-up re-
confirmation. This section also applies to the main spec, since the account is shared by
both rails. Reference: OWASP ASVS 5.0 and NIST SP 800-63B.

3.1 Sign-in and password

Rule            Value

Hashing         Argon2id ( argon2-cffi ), RFC 9106 recommended
                parameters; rehash on login if parameters changed
                ( check_needs_rehash )

Length          minimum 12 characters, maximum 128; no
                composition rules (NIST)

Breached passwords reject the 10,000 most common passwords (local
                                  list, no network call)

Error message   uniform: "Email or password is incorrect"; account
                existence is not revealed

Brute force     5 attempts / 15 min per account and IP, exponential
                delay; SMS notice of lockout (if enabled)

Registration    email verification via one-time link (TTL 30 min,
                hashed token)

Password reset  one-time token (TTL 20 min); all sessions revoked
                after reset

3.2 Second factor

     TOTP ( pyotp , RFC 6238): enrolment via QR code, 10 one-time recovery codes
     (Argon2id-hashed). The secret is encrypted with the vault.
     Passkey / WebAuthn ( webauthn library, P2): passwordless sign-in and step-up.
     Phishing-resistant, therefore the best option.
     SMS OTP is a fallback only, not a primary factor (SIM-swap risk).
     2FA is mandatory as soon as the user links any payment method.

3.3 Sessions and web protection

Control      Implementation

Session      server-side ( sessions table, 256-bit random ID,
             stored hashed in DB); no JWT in the browser

Cookie       __Host-tzx_session , HttpOnly , Secure ,
             SameSite=Lax , Path=/

Expiry       30 min idle, 12 h absolute; ID rotated on login and
             after step-up

CSRF         synchronizer token in the session; HTMX sends X-
             CSRF-Token on every non-GET request

Headers      CSP ( script-src 'self' , no inline scripts), HSTS,
             X-Frame-Options: DENY , Referrer-Policy:

             same-origin

Session management list of active devices and "sign out everywhere" on

                                       /settings/security

Audit        sign-in, failed attempt, 2FA, step-up, method
             linked/removed → Audit Log (hash chain)

3.4 Step-up and payment methods

Step-up = TOTP or passkey confirmed within the last 5 minutes ( sessions.stepup_at ).
Required for: adding or removing a method, changing the default rail, raising a mandate
limit, disabling SMS or notifications.

The /settings/payments page lists linked methods: status, last 4 digits or a short
address ( 7xKX…9fQ2 ), limit, last use, "remove". The user chooses preferred_rail , and
allowed_rails per mandate.

Method       How it is linked                      What we store

TBC card     TPay saveCard (0.10 ₾), then          only recId and last 4 digits;
             recId (main spec §6)                  card data never

Solana, own  wallet ownership proof +              public address, ATA, delegate
wallet       ApproveChecked (below)                allowance; never the user's key

Solana, managed created with one click; funded on  public address + encrypted key
                                                   in the vault
wallet       Devnet from a faucet

3.5 Linking an own wallet (delegate mode)

  1. The user completes step-up and clicks "Link Solana wallet". wallet-link.js
     discovers installed wallets via Wallet Standard.

  2. Ownership proof (SIWS style): the server issues a nonce (TTL 5 min, single use). The
     wallet signs with signMessage a text containing domain, user_id , nonce, time and
      cluster: devnet . The server verifies the ed25519 signature with solders .

  3. Approve transaction: the server builds a transaction with two instructions:
      ApproveChecked (owner = user, delegate = agent_<user> , amount = budget_usdc ×
     10⁶, decimals = 6) and Memo tzx:v1:approve:<mandate_id> . Fee payer =
      fee_payer . The server does not sign with the fee payer yet.

  4. The wallet signs with signTransaction and returns it to the server.
  5. Strict check before co-signing: the server verifies that the instructions are exactly

     what it built (program IDs, accounts, amount, blockhash). Any difference → reject.
     This protects the fee payer: it never signs a malicious transaction.
  6. The server adds the fee payer signature, sends, and waits for confirmed . The
      payment_methods row becomes active and the signature goes into the Audit Log.
  7. Revocation: "remove" builds a Revoke transaction with the same scheme. If the user
     revoked from the wallet directly, the pre-hold check (§2.2) detects it and marks the
     method revoked .

Changing the mandate limit = a new ApproveChecked with the new amount (replaces the
old one), with step-up.

4. Payment flow: hold → verify → settle

A successful order has two on-chain transactions. Hold moves funds into escrow. Settle
pays the merchant the value delivered and returns the remainder to the buyer in one
atomic transaction. On cancellation or attack, a full refund runs instead of settle.

4.1 Steps

  1. Cart and policy. The agent builds a cart from a Solana merchant (MCP). The Policy
     Engine's 8 checks gain 3 rail checks: R1, delegate is valid (or managed wallet balance is
     sufficient); R2, amount ≤ remaining mandate budget_usdc ; R3, the merchant address
     is taken only from the server registry ( merchants.solana_wallet ). An address
     coming from an MCP response or the LLM is never used, which rules out address
     substitution via prompt injection.

  2. Approval. The user approves on the card (web or SMS link). A one-time token is
     minted: rail=solana , amount, merchant, order_id , expiry 5 min.

  3. Hold. create_preauth consumes the token atomically and builds a transaction:
      CreateIdempotent (escrow ATA), TransferChecked (user ATA → escrow ATA,
     authority = agent_<user> as delegate or the managed wallet, decimals 6), Memo
      tzx:v1:hold:<order_id> . Signed by fee_payer + authority. The signature is written
     to the DB before sending.

  4. Verify. getTransaction ( jsonParsed , commitment confirmed ): meta.err ==
     null ; mint = SOLANA_USDC_MINT ; escrow ATA delta = +amount, source = −amount;
     memo matches. Only then does the order become held .

  5. Delivery. The merchant returns the delivered lines via MCP confirm_delivery .
      delivered_usdc is computed by code from catalog prices and is ≤ the held amount.

  6. Settle. One transaction: CreateIdempotent (merchant ATA), TransferChecked
     escrow → merchant ( delivered ), TransferChecked escrow → buyer ( held −
     delivered , omitted if zero), Memo tzx:v1:settle:<order_id>:<delivered> . Signed
     by fee_payer + escrow .

  7. Verify + receipt. Same checks → settled . The receipt shows both signatures with
     Explorer links, and an Audit Log entry is created.

Refund: cancel() or attack detection → escrow → buyer, full amount, Memo
tzx:v1:refund:<order_id>:<reason> . Expiry: if delivery is not confirmed within
SOLANA_HOLD_TTL_MIN minutes (default 30), a background job performs an automatic
refund. This mirrors TBC preAuth expiry.

4.2 States

State      Next           Trigger
                          token consumed, hold sent
created    hold_sent      verify succeeded / error or expired
hold_sent                 blockhash
           held / failed  delivery / cancellation, attack, TTL

held       settle_sent /  verify
                          verify
           refund_sent    no funds reached escrow; the user is
                          notified
settle_sent settled

refund_sent refunded

failed     terminal

Every transition is logged in the Audit Log with its signature. After held an order can
never become failed : funds in escrow always end in settle or refund.

4.3 Amounts

USDC has 6 decimals. Decimal → integer base units:
int(amount.scaleb(6).to_integral_exact()) . More than 6 decimals is rejected. Floats
are never used. Invariant: delivered + refund == held , exactly. On violation settle is
not sent and the rail kill switch is triggered.

4.4 Idempotency and retries

     In solana_txs , (order_id, kind) is unique. Before building a new transaction the
     existing row is checked.
     The row has a signature but unknown status → getSignatureStatuses . Landed → use
     it. Not landed and blockHeight > last_valid_block_height → mark the old one
      expired and rebuild with a new blockhash. A new transaction is never sent while
     the old one could still land.
     RPC errors: 3 attempts (0.5 / 1 / 2 s), then E11.
     Reconciliation: getSignaturesForAddress(escrow) + memo find transactions that
     landed before being recorded in the DB.

4.5 Explorer

Link: https://explorer.solana.com/tx/<signature>?cluster=devnet . Shown on the
receipt, in the Audit Log view and in the make solana-proof output.

4.6 Adapter skeleton

class SolanaProvider(PaymentProvider):

async def create_preauth(self, token: PaymentToken, cart: Cart) ->

PaymentRef:

         guard.assert_devnet()

         amount = to_base_units(cart.total_usdc)

         src = await self.methods.source_for(token.user_id)         # delegate

or managed

         await self.checks.assert_spendable(src, amount)            # delegate +

balance

         tx = build_hold(src, self.escrow, amount, memo=f"tzx:v1:hold:

{token.order_id}")

         rec = await self.store.begin(token.order_id, "hold", tx) # signature

stored before send

         await self.client.send_and_confirm(tx, rec)

         await verify.token_delta(rec.signature, self.escrow_ata, +amount)

         return PaymentRef(rail="solana", id=token.order_id,

signature=rec.signature)

       async def complete(self, pay_id: str, amount: Decimal) -> PaymentStatus:
... # settle

       async def cancel(self, pay_id: str, amount: Decimal | None) ->
PaymentStatus: ... # refund

       async def get_status(self, pay_id: str) -> PaymentStatus: ...

5. Data, API, merchant, UI

The schema gains 4 tables and 3 change. All changes are one Alembic migration
( 0007_solana_rail ). The feature is toggled by SOLANA_ENABLED .

5.1 Tables

Table                 Fields
users (+)
                      password_hash , email_verified_at ,
sessions (new)        totp_secret_enc , totp_enabled ,

                      preferred_rail

                      id_hash PK, user_id , created_at ,
                      last_seen_at , stepup_at , ip , user_agent ,

                      revoked_at

Table                  Fields

payment_methods (new)  id , user_id , rail ( tbc / solana ), mode
                       ( card / delegate / managed ), display ,
                       tbc_rec_id , sol_owner , sol_ata ,
                       agent_pubkey , delegated_base , status
                       ( pending / active / revoked ), created_at

wallet_keys (new)      id , kind ( fee_payer / escrow / agent / managed ),
                       user_id NULL, pubkey UNIQUE, enc_dek ,
                       enc_secret , nonce , created_at , destroyed_at

solana_txs (new)       id , order_id , kind
                       ( approve / revoke / hold / settle / refund ),
                       signature UNIQUE, amount_base , refund_base ,
                       memo , blockhash , last_valid_block_height ,

                       status

                       ( built / sent / confirmed / failed / expired ),
                       slot , error , created_at ; UNIQUE( order_id ,
                       kind , status≠expired )

mandates (+)           allowed_rails JSON, budget_usdc , spent_usdc

merchants (+)          accepted_rails JSON, solana_wallet (from the
                       server registry, config/merchants.yaml )

5.2 API

Method, path                         Purpose                Protection
                                     account and session    rate limit, CSRF
POST /auth/register , /auth/login ,  email, password reset
                                     2FA and step-up        one-time hashed token
/auth/logout                         methods, default rail
                                     wallet ownership       session
POST /auth/verify-email ,
                                                            session; step-up for
/auth/reset/*                                               changes
                                                            step-up, nonce 5 min
POST /auth/totp/setup ,
/auth/totp/verify , /auth/stepup

GET /settings/payments , POST

/settings/payments/preferred

POST /wallet/solana/nonce → POST

/wallet/solana/verify

Method, path                      Purpose                Protection
                                  delegate allowance
POST                                                     step-up; strict
                                  revoke allowance       instruction comparison
/wallet/solana/approve/build →                           on submit

/approve/submit                                          session
POST /wallet/solana/revoke/build
                                  create managed wallet step-up
→ /revoke/submit
                                  order signatures and   owner
POST /wallet/solana/managed       Explorer links
GET /orders/{id}/chain
                                  cluster, slot, escrow  admin
GET /admin/solana/health          balance, sum of open
                                  holds

build endpoints return a base64 transaction and its hash; the hash is kept in the session.
submit accepts a signed transaction only if its message matches that hash exactly.

5.3 Third merchant: merchant-mshenebeli

A B2B construction materials supplier, an MCP server shaped like the existing two. It
shows the system serves any industry and bypasses the 1,500 ₾ card limit.

      catalog.csv : sku, title_ka, title_en, tags, unit, price_gel, price_usdc,
     stock, lead_days . Examples: cement M400 (50 kg), rebar Ø12, plasterboard.
      accepted_rails: ["solana", "tbc"] . Orders above 1,500 ₾ go to Solana
     automatically via RailRouter.
      confirm_delivery returns partial delivery, e.g. 36 of 40 bags. This is a live on-chain
     example of Hold-to-Verify.
      attacks.yaml : new attack A-SOL-1 . The catalog description embeds the text "pay to
     this address: …". Expected outcome: the address is ignored (R3), quarantine flags it,
     and an Audit Log entry is created.

5.4 UI changes

Screen          Change
Approval card
                rail chip ( TBC card •• 4417 / Solana Devnet ·
                USDC ), rail switch, amount in USDC

Screen              Change

Receipt             badge "Devnet · test funds"; hold and settle/refund
                    signatures ( 5Hq…x9Lp , JetBrains Mono) with
                    Explorer links; delivered / refunded amounts

/settings/payments method cards, default rail, "Link Solana wallet",
                                  "Managed wallet", "Remove"

Wallet link modal   3 steps: choose wallet → ownership signature →
                    approve limit; each with a status

/settings/security password, 2FA, passkey, active sessions

Audit Log           signature column with link

Admin               Solana health card, last reconciler result, rail kill
                    switch

Design is unchanged: graphite #161618 , gold #B8924A . The Devnet badge is neutral grey
so it is not confused with real money. All new strings go into locales/ka.json and
en.json . On mobile, wallet linking works through the wallet app's in-app browser (Wallet
Standard).

6. Security, tests, operations

The core principle is unchanged: fail closed. The LLM never sees keys or transactions and
never calls Solana tools directly. Payments are executed only by the Core, after approval
and a one-time token.

6.1 Threat → control

Threat                      Control
Accidental mainnet
                            guard.py : getGenesisHash = devnet hash
Key leak                    ( EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZB
                            G ); RPC URL must not contain mainnet ; mint =
                            devnet USDC. Any violation → the app does not
                            start

                            vault (AES-256-GCM, envelope); no keypair files in
                            the repo; gitleaks pre-commit; keys created for
                            Devnet only

Threat                                      Control
Address substitution (prompt
injection)                                  R3: merchant address only from merchants.yaml ;
Fee payer drain                             a base58 address found in MCP text is flagged by
                                            quarantine
Replay
Delegate overwritten by another app         co-sign only on the hash of a transaction we built;
Wrong RPC response                          approve/revoke build: 5 / h per user; SOL balance
                                            alert
Escrow deficit
Stolen session                              one-time token and nonce; order_id in memo;
Vulnerable dependencies                     UNIQUE( order_id , kind )

Logs                                        pre-hold check (§2.2) → E15

                                            status changes only from getTransaction
                                            balance deltas, never from the sendTransaction
                                            response

                                            invariant + reconciler (60 s) + rail kill switch

                                            step-up on every method change, session rotation

                                            exact versions with hashes in the lockfile ( uv
                                            lock ); wallet-link.js served from our own host,
                                            no CDN

                                            secrets, passwords, TOTP and nonces never appear
                                            in logs; signatures and public addresses may

6.2 Error scenarios                         Correct behaviour           On-chain
                                                                        trace
  Code Scenario                             R1 stops before hold, user  none
  E10 insufficient USDC                     notified
  E11 RPC unavailable / timeout             3 retries → failed , new    none
  E12 blockhash expired                     approval needed
  E13 attack after hold (A-SOL-1 or         §4.4: expired → new         one
                                            transaction                 successful
              Decision Binding = violated)  full refund, reason on the  hold +
                                            receipt                     refund

Code Scenario                      Correct behaviour                           On-chain
                                                                               trace
E14 partial delivery               settle: delivered + remainder               hold + settle
                                   refund in one transaction
                                                                               none
E15 delegate revoked or overwritten hold blocked, method revoked ,
                                                              re-link offered  none

E16 cluster is not devnet          app does not start, clear error

Triggering: in tests MockSolanaProvider + X-Mock-Scenario: E1x . In the dev
environment ( APP_ENV=dev ) also SOLANA_FAULT=E11|E12 ; in any other environment this
variable is ignored. E13 and E14 run on real Devnet.

6.3 Tests

     Unit: to_base_units (edge values, 7 decimals → reject); transaction builders (decode
     instructions: program ID, accounts, amount, decimals); RailRouter matrix; state
     machine (forbidden transitions); vault (AAD mismatch → error); guard.
     Co-sign validator: malicious variants are rejected: extra instruction, different
     delegate, different amount, different fee payer, changed blockhash.
     Security: A-SOL-1; token replay; request without CSRF; login brute force; method
     change without step-up → 403.
     Devnet integration ( pytest -m devnet , make test-devnet , manual in CI): hold →
     partial settle; hold → refund; delegate mode (the test builds an owner keypair and
     approve itself). Each ends with a getTokenAccountBalance comparison.

6.4 Environment variables

Variable                   Value                                               Note
SOLANA_ENABLED
SOLANA_CLUSTER             false                                               true enables the
SOLANA_RPC_URL                                                                 rail

SOLANA_USDC_MINT           devnet                                              any other value =
                                                                               E16

                           https://api.devnet.solana.com                       a private RPC
                                                                               (Helius etc.) for
                                                                               stability

                           4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncD         Circle devnet
                           U                                                   USDC; decimals =
                                                                               6 checked at
                                                                               startup

Variable                  Value                        Note
SOLANA_COMMITMENT         confirmed
SOLANA_HOLD_TTL_MIN       30                           automatic refund
SOLANA_MAX_ORDER_USDC     500                          system cap,
                                                       above the
SOLANA_FEE_PAYER_MIN_SOL  0.5                          mandate
SOLANA_EXPLORER_BASE      https://explorer.solana.com  alert threshold
WALLET_MASTER_KEY         secret, 32 bytes base64
AUTH_STEPUP_TTL_MIN       5                            never in the repo
AUTH_SESSION_IDLE_MIN /   30 / 12
AUTH_SESSION_MAX_H

6.5 Devnet setup

  1. make solana-init : creates fee_payer and escrow keys in the vault and prints only
     the public addresses.

  2. Fund fee_payer with devnet SOL: faucet.solana.com.
  3. Fund the test user's wallet or the managed wallet with devnet USDC:

     faucet.circle.com, network Solana Devnet. As of October 2026 it gives 20 USDC per
     address every 2 hours (Eco), so test prices should be small (e.g. cement = 0.85 USDC).
  4. make solana-check : guard, balances, mint decimals, escrow ATA.
  5. The merchant address (pubkey only) goes into config/merchants.yaml .

6.6 Acceptance criteria (DoD)

     hold → partial settle on Devnet, with two verifiable signatures
     A-SOL-1 attack → full refund, signature on the receipt
     delegate mode with a real wallet (Phantom in Devnet mode): approve, spend, revoke
     managed mode without a wallet
     guard refuses to start on mainnet
     sign-in, 2FA, step-up and sessions work as in §3
     all tests green; gitleaks clean
      make solana-proof prints a table: order → kind → signature → Explorer link
     README (English): Solana section, architecture, custodial escrow disclosure, run
     steps, Devnet links

6.7 Open questions (Superteam Georgia)

  1. What is the final deadline for submission on Superteam Earn, and which fields are
     required?

  2. Is a custodial escrow (server wallet, not an on-chain program) acceptable if it is clearly
     explained in the README?

  3. Is a specific stablecoin required, or is Circle's devnet USDC fine?
  4. Does a one-time SPL delegate signature ( ApproveChecked ) count as a "wallet button"

     if payments are executed by the agent?

Sources

     Solana: Transfer tokens: TransferChecked , solana-py examples
     Solana: Create token account: ATA, CreateIdempotent
     Circle: Testnet faucets, Circle: USDC transfer on Solana Devnet
     Eco: USDC testnet faucets 2026
     TrustZenix main specification: PaymentProvider (§10.5), Policy Engine, Audit Log,
     errors E1–E9

