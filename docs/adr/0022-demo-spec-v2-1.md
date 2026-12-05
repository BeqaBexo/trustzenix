# ADR-0022: Adopting "TrustZenix Demo Spec v2.1" (industries, Limit Engine, statuses 0/110/120/313)

Status: accepted (2026-12-05) · Source: `_Project_\TrustZenix\TrustZenix Demo Spec v2.1.pdf` (outside the repo)
plus `Instruction.txt`.

## Decision
v2.1 becomes the product spec for the purchase core. We build it on the existing stack, in the spec's phase order
(§12): 1 skeleton → 2 domain (status machine, Limit Engine, Ledger) → 3 the four industry plugins → 4 adapters →
5 Guard Service + workers → 6 Flitt → 7 agent → 8 admin UI + Dry-Run → 9 audit/attacks → 10 E2E.

## Deviations from v2.1 (best practice wins, ADR-0001)
| v2.1 says | We do | Why |
|---|---|---|
| Jinja2 + HTMX UI | Angular 22 (existing) | Built, tested, approved by the user; same screens and rules (§11) |
| Python 3.12, PostgreSQL 16 | Python 3.11, PostgreSQL 18 | Existing stack (ADR-0019); nothing in v2.1 needs 3.12 |
| `app/domain…` repo layout | Clean layers inside `control_plane/` (`identity/` pattern) | Same dependency rule, no big move |
| Roles owner/approver/viewer | Kept the ADR-0021 single role for now; roles arrive with the admin phase | The user decided "no roles" earlier; revisit in phase 8 |
| Demo = 4 shared companies | Each demo visitor gets a private copy of the 4 (plus the café) for 24 h | Visitors cannot disturb each other; purge already exists |
| Flitt as the card rail | Flitt adapter added; TBC TPay stays as another `PaymentPort` | `PAYMENT_PROVIDER` chooses; Flitt endpoints only from docs.flitt.com |

## Phase 1 as built (migration 0016)
- `industry_profiles` (FASHION_DISCOUNT, IMPORT_LANDED_COST, CRYPTO_DIP_REVERSAL, AUTO_AUCTION_AI) and
  `demo_companies` (DRESSUP, EXTRA_GE, SOLANA_CRYPTO, AUTO_IMPORT) are data (`control_plane/industries/catalog.json`),
  loaded by the migration and kept in step by the seed. App role: SELECT only.
- `tenants` gained `profile_code`, `base_currency` (GEL), `timezone` (Asia/Tbilisi), `website`, `demo_key`.
- Demo start creates the four industry companies for the visitor; the switcher lists them after the café.
- Organization page `/c/{slug}/organization` (`GET /companies/{slug}`, members only, else 404 `tenant_not_found`).
  The full-width test/demo banners were replaced by a quiet "test environment" chip; the demo expiry and
  "create a real account" live on the Organization page (user request: no banner above the main content).

## Open (owners per v2.1 §13)
Monthly/yearly limit logic and pre-payment analysis (Nukri), agent-instruction matrix (team): demo defaults from
§13 apply and stay configurable.
