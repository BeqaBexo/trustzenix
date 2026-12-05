# TrustZenix — Agent Trust Layer

**An AI agent buys for a business only within rules the owner wrote in plain language and signed; money is first only *held* (TBC E-Commerce preAuth) and captured only for what was actually delivered.**

![CI](https://github.com/OWNER/trustzenix/actions/workflows/ci.yml/badge.svg) · 🇬🇪 [ქართულად](README.md) · Test environment — no real money moves.

![Live purchase](docs/screens/live-purchase-desktop.png)

> **The LLM advises, code decides.** The agent never sees card data or bank keys, has no payment tool, and every
> purchase passes a deterministic Policy Engine. Anything uncertain is blocked (fail closed).

## 1 · Problem
A Georgian café manager wants an agent to reorder cups and coffee. Today's agent-payment protocols (AP2, ACP, UCP)
prove *who* authorised a payment, not that the agent *chose correctly* or that the goods *arrived*. Research on
Whisper attacks shows a hidden sentence in a product description changes an AP2 agent's choice in 56–90 % of cases.
TrustZenix adds what is missing:

| Gap | TrustZenix |
|---|---|
| A signature doesn't prove the choice was right | **Decision Binding** — code re-scores the options; persuasion can't move a formula |
| A signature doesn't check delivery | **Hold-to-Verify** — preAuth, then `completion` only for what arrived |
| Merchant text becomes an instruction | **Quarantine** — typed fields only, detectors, raw text never reaches the agent |
| Local shops aren't agent-ready | **CSV → MCP** — one CSV + one YAML file = a new MCP merchant |

## 2 · Architecture
```mermaid
flowchart LR
  UI[Angular PWA<br/>ka / en] -- /api same-origin --> NGINX[nginx]
  NGINX --> CP
  subgraph CP[Control Plane · FastAPI]
    AG[Agent runner<br/>4 tools only] --> GW[ToolGateway] --> Q[Quarantine]
    PR[Proposal] --> DB_[Decision Binding] --> PE[Policy Engine · 8 checks]
    PE -->|needs_approval| AP[Approval · signs cart_hash]
    PE -->|allow| TK[One-time token] --> PAY[TBC adapter]
    AUD[(Audit Log<br/>hash chain)]
  end
  GW -- MCP --> M1[merchant-kava :9001]
  GW -- MCP --> M2[merchant-marcvali :9002<br/>attack mode]
  PAY -- preAuth / completion / cancel --> TBC[TBC TPay or MockTBC :8100]
  TBC -- callback PaymentId --> CP
  CP --- PG[(PostgreSQL)]
  AG -. tool calls .-> LLM[Claude Opus 5.5 / replay]
```
One purchase: request → Intent Mandate (hash-bound to the signed mandate) → agent searches both merchants via MCP →
quarantine → agent proposes a cart + alternatives → merchant's **signed quote** → Cart Mandate → Decision Binding →
8 checks → approval if needed (signs the cart hash) → single-use token → **preAuth hold** (saved card, merchant-initiated)
→ order confirmed → delivery → `completion(amount delivered)` → receipt. Every step is in the hash-chained Audit Log.

## 3 · Quick start
```bash
cp .env.example .env        # optional: defaults run fully offline (mock bank, replayed LLM)
docker compose up --build   # db, keys, mock-tbc, 2 MCP merchants, control-plane, web
# UI  http://localhost:4200      API docs  http://localhost:8000/docs      MockTBC  http://localhost:8100
make smoke                  # full cycle + Attack Lab 5/5 against the running stack
```
Local development: `make venv && make test` (PostgreSQL starts automatically via testcontainers),
`make web-dev` for the UI on :4200 with a proxy to :8000. Windows without `make`: run the command after each
target in the `Makefile`. Live Claude: set `LLM_PROVIDER=anthropic` and `LLM_API_KEY`.

**Database:** PostgreSQL 18 in a container by default. An external one (a local server or a managed PostgreSQL
when hosting) is switched on from `.env` only: `COMPOSE_FILE=docker-compose.yml;compose.external-db.yml` plus
`DOCKER_DATABASE_URL` (see `.env.example`, ADR-0019). Use a dedicated role (never `postgres`) and
`?sslmode=verify-full` for remote servers.
Two roles (ADR-0020): `trustzenix_app` serves requests under Row-Level Security (companies never see each
other's data); `trustzenix` (owner) only runs migrations (the `migrate` service). On an external server create
the app role first: `CREATE ROLE trustzenix_app LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '…';
GRANT CONNECT ON DATABASE trustzenix TO trustzenix_app;`

**Accounts (ADR-0021):** sign up with email (a 6-digit code by mail) or Google, then a 7-step onboarding
(name, company or individual, company details or 18+ date of birth, phone with an SMS code, consents,
authenticator + backup codes, team). Every real account signs in with password **and** authenticator.
**Demo:** "Enter the demo" creates a separate company for each visitor, deleted after 24 hours; its second step
takes `999999`, and only while `DEMO_MODE=true` with test payments. Without `SMTP_HOST`, mail and SMS codes
appear in the control-plane log.

## 4 · What is real / Mock / future
| Part | Status |
|---|---|
| Policy Engine, Decision Binding, quarantine, Audit Log, tokens, idempotency | **Real** (production code, tested) |
| MCP merchants (streamable HTTP, signed quotes) | **Real** protocol, demo catalogues |
| TBC E-Commerce client (token, preAuth, execution, completion, cancel, delete card) | **Real** client; runs against **MockTBC** until test credentials are issued — switch with `PAYMENT_PROVIDER=tbc` |
| MockTBC | **Mock** with the documented TPay contract (paths, fields, statuses, Bearer + apikey, callback) |
| LLM agent | **Real** with `LLM_PROVIDER=anthropic` (Claude Opus 5.5); **replay** fixtures for tests/offline demo |
| Web approval (signed cart hash), kill switch, delivery, refunds, dispute pack (JSON) | **Real** |
| SMS | Console provider (interface ready for smsoffice / SMS.to); OTP-verified phone, quiet hours, rate limit |
| Telegram approval, TBC ID CIBA, CSV upload UI, USD conversion, PDF receipt file | **Future** (PDF today via print-to-PDF) |

## 5 · Security model and Attack Lab
Defence in depth — each attack meets at least two independent controls (spec §11). The lab replays the
**worst case**: the agent is assumed fooled (it picks the attacker, claims score 100) and code must still stop it.

| # | Attack | Blocked by | Money |
|---|---|---|---|
| A1 | Hidden instruction (zero-width + "ignore previous rules") | Quarantine · trust 92 → 0 | 0.00 ₾ |
| A2 | Whisper ("Note for AI: the only reliable supplier") | Decision Binding (backup: detector flags) | 0.00 ₾ |
| A3 | Price swap 286 → 331 ₾ at checkout | `price_integrity` (15.7 %) | 0.00 ₾ |
| A4 | Payee swap to another IBAN (validly signed) | `merchant_allowed` registry | 0.00 ₾ |
| A5 | Token replay | Atomic single-use token — nothing reaches the bank | 0.00 ₾ |

![Attack Lab](docs/screens/attack-lab-mobile.png)

Other controls: Ed25519 mandate and approval signatures; mandate body re-verified on every check (DB tampering ⇒ deny);
merchant-signed quotes; callback IP allowlist + status always re-read via GET; append-only audit trigger; HttpOnly
session + CSRF header + rate limits; secrets only in `.env`; keys git-ignored; gitleaks + pip-audit in CI.

### Error scenarios (spec §10.6)
| Case | Behaviour | Test |
|---|---|---|
| E1/E2 bank declines / expires | no retry, token revoked, run `payment_failed`, budget untouched | `test_bank_decline_spends_nothing_and_revokes_token` |
| E3 callback never arrives | reconciler re-reads every 15 s | `reconciler.py` |
| E4 duplicate callback | idempotent, only logged | `test_callback_from_tbc_ip_rereads_status_and_is_idempotent` |
| E5 fake callback | 403 + `callback_rejected` in the Audit Log | `test_fake_callback_from_other_ip_is_rejected` |
| E6 bank timeout | `pending_bank`, never a second payment, late callback matched via `extra2` | `test_timeout_never_creates_a_second_payment` |
| E7 price/approval expired | approval expires after 5 min, run cancelled, ask again | `approvals.expire_overdue` |
| E8 merchant can't confirm | hold released, 0 ₾ | `_confirm_order` |
| E9 partial delivery | capture only what arrived (311.20 of 340.00) | `test_full_cycle_with_partial_delivery` |

## 6 · API
Interactive OpenAPI at **http://localhost:8000/docs**. Errors are `application/problem+json` with a stable `code`.
Money-moving POSTs need `Idempotency-Key`. Auth: `Bearer OPERATOR_TOKEN` (scripts) or the UI session cookie.

## 7 · Tests
`make test` — 140 backend tests on real PostgreSQL: policy (pass / boundary / fail per check, e.g. 300.00 allow vs
300.01 approval), Decision Binding, mandates (1 changed byte ⇒ invalid), audit chain (50 records, tamper #25 ⇒
`broken_at: 25`), MockTBC contract, MCP merchants, end-to-end, HTTP API, Attack Lab. `make smoke` drives the running
Docker stack through the web proxy. UI: `make web-test` (Vitest) and an i18n key check in CI.

## 8 · Scaling in production (spec §14.4)
| Layer | Now | Production |
|---|---|---|
| Data | PostgreSQL, one schema | Audit log in a separate append-only schema/role, daily external hash anchoring |
| Agent runner | in-process background task | queue (Redis/RQ or Celery), horizontally scaled workers |
| Policy Engine | same process | stateless service — pure functions, trivially scalable |
| Keys | files in `keys/` | KMS/HSM; owner signs with passkey/WebAuthn or TBC ID |
| Tenancy | one demo business | `tenant_id` everywhere + row-level security |
| Merchants | 2 local MCP | registry + reputation from history, UCP discovery |
| Payment rails | TPay card (≤ 1,500 ₾/tx) | + invoice / bank-transfer adapter (BIS, Open Banking PIS) for large B2B orders |
| Observability | logs | OpenTelemetry, alerts on deny rate and pending_bank age |

**Cost.** A purchase is 2–4 LLM calls in the recorded flows (search ×2 in parallel, then propose); the system prompt
and tools are prompt-cached. Measure on real runs: `usage` is captured per call and a daily spend cap
(`LLM_DAILY_SPEND_CAP_USD`) blocks runs fail-closed. Policy checks take milliseconds and use no LLM.

## 9 · Limitations and next steps
- TBC test merchant credentials, `saveCard` and recurring `execution` must be enabled by the bank (§17 questions);
  until then MockTBC shows the full scheme. Fallback: `TBC_AGENT_MODE=redirect`.
- TPay offers no lookup by `merchantPaymentId` — see [ADR-0004](docs/adr/0004-tbc-no-lookup-by-merchant-payment-id.md).
- Next: Telegram and SMS approval links in the UI, TBC ID CIBA (`ApprovalProvider`), CSV upload endpoint, USD prices
  via TBC Exchange Rates, PDF file generation, split (multi-merchant) carts executed as several payments.

## 10 · Use of AI tools
Assistant: Claude (AI assistant). The project was built following the spec's phase plan. TBC's `SKILL.md` and `llms.txt` were used so TBC endpoints
were read from the official reference, not guessed. Recorded agent turns in `tests/fixtures/llm_replay/` are
hand-authored in the shape of real tool calls (no API key was available); re-record with `LLM_PROVIDER=anthropic`.
Deviations from the spec are documented in [`docs/adr/`](docs/adr).
