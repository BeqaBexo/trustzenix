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

## Industry page, phase 2 and phase 3 as built (2026-12-05)
- Sidebar: "Industry" (`/c/{slug}/industry`, `GET /industry`) replaced "Organization"; the demo has only the four
  industry companies (the café demo was removed, old demo copies purged). The sidebar company card was removed
  at the user's request; the Industry page's tabs switch between the four. Organization details stay at
  `/c/{slug}/organization`.
- Migration 0017: `industry_profiles.template_json` (24 h industry limit, source kind, fields shown on the page).
- Phase 2 (`control_plane/guard/domain/`, pure): status machine 0/110/120/313 with reason codes and
  never-raise re-validation; append-only ledger positions; Limit Engine (scope × metric × window × on_exceed,
  calendar windows in the company's time zone, DENY > WAIT > APPROVAL, no applicable limit = DENY).
- Phase 3 (`control_plane/industries/`): the plugin contract and four plugins (fashion_discount,
  import_landed_cost, crypto_dip_reversal, auto_auction_ai) with pydantic settings that refuse contradictions
  (§4.8), evaluate/size/score/revalidate as pure functions, every condition with its value and threshold.
  `catalog.json` `default_settings` are validated against the plugins by a test.
- Deviation: `quantity()` is `size()` (pieces + amount + currency), because crypto sizes by amount, not pieces.

## Payment flow per the user's developer spec (2026-12-05, migration 0019)
The user's document (DB schema, API/worker spec, admin UI, 110 e-mail template) overrides v2.1 §8.2 for card
industries: **no preauth/capture and no deposit refund**. Within the limits the payment runs at once (status 0).
Above a limit — per product, per industry or the overall 24 h limit — the transaction stops: 110 (industry/product
limit: e-mail approval within 10 minutes, re-validation, then 0 or 313) or 120 (overall limit: waits, re-validated
when the window frees, then 0, 110 or 313). Lifecycles are now `INSTANT_PAY` (Dressup, Extra.ge, Auto Import) and
`INSTANT_WALLET_TRANSFER` (Solana: buy, then a separate wallet transfer). Used amounts: settled in the last 24 h +
open 110 reservations (the Limit Engine already does this).

## Industry parameters as a key/value dictionary (2026-12-05, migrations 0020–0021)
User's architecture: each industry type defines the parameters it needs, so parameters are data, not columns.
- `industry_parameters` — the dictionary per type: key, value type (money, percent, int, number, list, labels,
  label, bool), unit, options, section (main / more), editable / locked, order, default value, and the `path`
  into the plugin's settings (`industries/paths.py`). A new parameter is one row.
- `industry_parameter_values` — a company's values, key → value (JSONB), append-only with RLS; every save writes
  the changed keys as version n+1 and an `industry.settings_changed` audit entry with the diff, in one transaction.
- The plugin runs with the type's `default_settings_json` plus the company's values; it validates every save
  (contradictions are refused with a reason code shown under the field). Editing needs a fresh second factor.
- Structured lists (EXTRA_GE products and regions, crypto assets) stay read-only here; they move to the catalog
  (`catalog_targets`) in phase 4.
