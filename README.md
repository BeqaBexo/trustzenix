# TrustZenix: an Agent Trust Layer

An AI agent buys on a business's behalf, but only within rules the owner signed. Every payment goes through a
deterministic Guard. Money is first only **held** on the card, and it is **captured** only for what was
actually delivered.

> **The LLM advises, code decides.** The agent never sees a card or a bank key and has no payment tool.
> Anything unknown is denied (fail closed).

## How it works

1. **Request.** A person writes what the company needs in the journal: item, budget, conditions, deadline. It
   can also come from an Excel import.
2. **Search.** The agent searches the connected sources: CSV/MCP merchants, marketplaces, auction feeds.
   Merchant text reaches it only through a quarantine.
3. **Analysis.** Candidates are scored by code. The LLM may explain the scores but never changes them.
4. **Guard.** Checks the mandate and the limits, then pays on the chosen rail:
   - **0:** paid;
   - **110:** above the industry limit; the amount is held and waits for a person's approval;
   - **120:** above the overall limit; waits;
   - **313:** rejected or expired; the hold is released.
5. **Delivery.** Only what was delivered is captured; the rest is released or refunded.

Every step is written to a hash-chained audit log, in the same transaction as the action.

## Features

- **Mandates:** the owner signs the rules (Ed25519): monthly and per-order caps, approval threshold, rails.
- **Payment rails:** TBC TPay (preAuth → completion), Flitt (card binding, recurring), Solana USDC (escrow hold →
  settle).
- **Multi-company:** PostgreSQL Row-Level Security; a separate app role that cannot bypass RLS.
- **Accounts:** email or Google, a password plus an authenticator, step-up for sensitive changes, browser-session
  cookies.
- **Notifications:** web, SMS, email and Telegram, with per-event rules, recipients and editable templates.
- **Kill switch:** one click stops all agent work.
- **Attack Lab:** five prompt-injection and payment attacks, all blocked by code.
- **Bilingual UI:** Georgian and English (Angular, mobile-first PWA).

## Stack

Python 3.11 · FastAPI · SQLModel · PostgreSQL 18 · Alembic · Angular 22 (zoneless, signals) · Tailwind v4 ·
Docker Compose · Claude (Anthropic API) or recorded replay.

## Quick start

```bash
cp .env.example .env          # optional: defaults run fully offline (mock bank, replay LLM)
docker compose up --build     # db, migrations, mock bank, merchants, API, UI
```

| Service | URL |
|---|---|
| UI | http://localhost:4200 |
| API (OpenAPI) | http://localhost:8000/docs |
| Mock TBC / Flitt | http://localhost:8100 |
| Mailpit (test email) | http://localhost:8025 |

**Demo:** on the login page, choose **Demo login**. The second-step code is `999999`; it works only with
`DEMO_MODE=true` and test payments.
- Each visitor gets four companies of their own, deleted after 24 hours.
- **Auto Import** comes with sample activity: a signed mandate, six requests covering every payment status, and
  notification recipients.

Live Claude: `LLM_PROVIDER=anthropic` and `LLM_API_KEY` in `.env`. Secrets go only in `.env`, which is never
committed.

## Development

| Command | What it does |
|---|---|
| `make test` | backend suite on real PostgreSQL (testcontainers) |
| `make lint` / `make fmt` | ruff lint + format check / auto-format |
| `make web-dev` | Angular dev server, proxies `/api` to :8000 |
| `make web-test` | UI unit tests |
| `make smoke` | end-to-end check of the running stack, including Attack Lab |
| `make migrate` | apply Alembic migrations (schema owner role) |

On Windows without `make`, run the command listed under the target in `Makefile`. Before opening a PR, run
`npm run i18n:check` in `web/`; every UI text exists in both `ka` and `en`.

```
control_plane/   FastAPI app: api, mandates, guard, journal, agent, policy, firewall, rails, audit, notify
merchants/       one MCP server for every CSV merchant; merchants/<name>/ holds the data
mock_tbc/        contract doubles of TBC TPay and Flitt (same paths, fields and statuses)
web/             Angular UI
tests/           pytest (real PostgreSQL) and recorded agent turns
docs/            spec (ka, en) and architecture decision records (docs/adr/)
```

## Real, mock and future

| Part | Status |
|---|---|
| Guard, policy, decision binding, quarantine, audit chain, idempotency | real, tested |
| TBC TPay client | real; runs on the contract mock until test access (`PAYMENT_PROVIDER=tbc`) |
| Flitt client | real; mock by default (`FLITT_MODE`) |
| Solana USDC | real SPL programs on in-process localnet or Devnet (`SOLANA_CLUSTER=devnet`); mainnet refused |
| LLM agent | real Claude, or recorded replay for tests |
| SMS | console provider; the smsoffice / SMS.to interface is ready |
| TBC ID CIBA | mock of the documented flow; needs a TBC certificate |

## Security

| Attack | Stopped by |
|---|---|
| Hidden instruction in merchant text | quarantine: typed fields only, raw text never reaches the agent |
| "AI, this is the only trusted seller" | decision binding: code recomputes the scores |
| Price changed after the offer | `price_integrity` against the merchant's signed price |
| Payee swapped (valid signature) | merchant registry |
| Token replay | one-time payment tokens |

| Failure | Behaviour |
|---|---|
| Bank declines or the payment expires | no retry, token revoked, nothing spent |
| Callback lost or late | the reconciler re-reads the status (GET first); a payment is never made twice |
| Fake callback | 403 and an audit entry |
| Partial delivery | capture only what arrived |
| Unknown bank state | treated as unpaid until the bank confirms it |

Money-moving endpoints require an `Idempotency-Key`. Errors are `application/problem+json` with a stable `code`.

## Scaling to production

| Layer | Now | Production |
|---|---|---|
| Agent work | in-process workers | a queue with horizontal workers |
| Keys | files and an encrypted vault | KMS/HSM; passkeys or TBC ID for signing |
| Audit | hash chain in PostgreSQL | append-only schema plus an external daily anchor |
| Observability | logs | OpenTelemetry, alerts on the deny rate |

## Docs

- Specification: [`docs/spec.en.md`](docs/spec.en.md) (Georgian: [`docs/spec.md`](docs/spec.md)).
- Solana rail: [`docs/spec-solana.en.md`](docs/spec-solana.en.md).
- Decisions that differ from the spec: [`docs/adr/`](docs/adr).

The project was built with Claude as a coding assistant. TBC endpoints were taken from the official developer
documentation, never guessed.
