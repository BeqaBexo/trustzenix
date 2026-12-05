# ADR-0025: Real source adapters: connecting the agent to outside APIs

Status: accepted, 2026-12-05. The user asked to connect real APIs, foreign or Georgian (sandboxes preferred), for
the four demo companies. It must be safe and polished, and the screens must keep the existing design.

## Research (2026-12-05)
- **Copart / IAAI:** no official developer API or sandbox. Only scrapers and resellers, which we do not use: their
  terms are unclear and they break.
- **Georgian marketplaces** (myauto.ge, extra.ge, …): no public developer API found. NBG rates are already used
  (ADR-0014).

Chosen providers: official, documented, each with a free or test tier.

| Industry | Adapter | Test mode | Credentials |
|---|---|---|---|
| FASHION_DISCOUNT (Dressup) | Shopify Storefront API (GraphQL) | `mock.shop`, Shopify's official mock store | none in test; a live store adds `shop domain` + optional storefront token |
| IMPORT_LANDED_COST (Extra.ge) | eBay Browse API `item_summary/search` | `api.sandbox.ebay.com` | client id + secret (OAuth client credentials) |
| CRYPTO_DIP_REVERSAL (Solana Crypto) | Binance Spot market data (klines) | `testnet.binance.vision` | none (public market data) |
| CRYPTO_DIP_REVERSAL | CoinGecko simple price | keyless public pool | optional Demo key (`x-cg-demo-api-key`) |
| AUTO_AUCTION_AI (Auto Import) | auto.dev Listings API | free plan (1 000 calls / month) | API key |

The demo feeds (Copart, China market, suppliers, regions, exchange) stay, marked "demo".

## Design (clean layers, `control_plane/sources/`)
- `domain.py`: `Query`, `Offer` (typed, minor units, no floats) and `SourceError` with a code (`needs_credentials`,
  `unauthorized`, `rate_limited`, `unavailable`, `bad_response`).
- `ports.py`: `SourcePort`, with `search(query)`, `fetch(ref)` (re-validation) and `check()` (test connection).
- `http.py`: the only way out.
  - https only, hosts fixed by the adapter definition in code, no redirects.
  - 10 s timeout, 2 MB response cap.
  - Status codes map to `SourceError`; secrets are never logged.
- `adapters/*.py`: one per provider. Each maps the provider's answer into the journal's field keys (anti-corruption
  layer), and every outside text is screened by the firewall detectors.
- `catalog.py`: adapter definitions (provider, environments with base URLs, credential fields) as data in
  `journal/data/agent.json`, plus a code registry `provider → class`.
- `vault.py`: credentials per company in `company_source_credentials`.
  - Fernet-encrypted (the app's key); RLS.
  - Write-only: the API returns only "set" plus the last 4 characters.
  - Step-up to change; audited without the value.
- `service.py`:
  - Connect / disconnect / test.
  - Refresh the offers for a request, then the search reads the database (network outside any transaction).
  - Refresh one offer before the Guard pays (`fetch`).

## Data (migration 0031)
- `agent_adapters` gains:
  - `provider`.
  - `config_json`: environments, credential fields, docs URL.
  - `needs_connection`.
- `company_adapters` gains:
  - `environment`.
  - `status` (`connected` | `error`).
  - `last_ok_at`, `last_error`, `connected_by`.
- New `company_source_credentials`: tenant, adapter, field, encrypted value, last4, timestamps.
- `source_offers` gains:
  - `tenant_id` (NULL = shared demo feed; RLS: shared rows readable by all, own rows only by the company).
  - `url`, `fetched_at`.
  - A unique index (tenant, source, ref).
- Live adapters are **off until connected**. Demo feeds stay on by default.

## Rules
- The agent and the matching stay deterministic. Outside data only fills `source_offers`. No LLM sees it unscreened.
- Fail closed: a failing source is skipped and its status shows the error code. A purchase whose offer cannot be
  re-fetched is cancelled `lot_closed` / `revalidation_failed`, never paid on stale data.
- Prices stay in the offer's currency. Price fields the journal compares (`max_unit_price`) are converted to the
  company's base currency with the NBG rate when the currencies differ, and skipped when there is no rate.

## As built (2026-12-05)
- Code:
  - `control_plane/sources/`: `domain`, `ports`, `http` (SafeHttp), `text`, `queries`, `registry`, `vault`,
    `service`.
  - Adapters in `sources/adapters/` (`shopify`, `ebay`, `crypto` [Binance, CoinGecko], `autodev`).
- Migration 0031 (PG18 backup `pre-0031-*.dump`):
  - `agent_adapters.provider/config_json` (`compare_currency` per adapter).
  - `company_adapters.environment/settings_json/status/last_ok_at/last_fetch_at/last_error/connected_by`.
  - `company_source_credentials` (RLS).
  - `source_offers.tenant_id/url/fetched_at`, with the same RLS as shared dictionaries: read own + shared,
    write only own (shared rows only outside a company).
  - Market `US_DEALER`; settings `sources.watch_interval_s` = 900 and `sources.offer_max_age_s` = 300.
- API (step-up for connect and disconnect):
  - `PUT /agent/adapters/{code}/connection {environment, values}`: the source is checked first and nothing is
    saved when it refuses.
  - `POST /agent/adapters/{code}/test`.
  - `DELETE /agent/adapters/{code}/connection`.
  - Toggling a live source on without a connection → 409 `needs_connection`.
- Flow:
  - The journal worker asks the connected live sources of each company before its outbox round (outside any
    transaction): submitted requests always, watched ones every `sources.watch_interval_s`, at most 10 searches
    per source per round.
  - The Guard re-fetches the lot before start, confirm and 120 retries. `live_offer` ignores a company's own
    offer older than `sources.offer_max_age_s` (fail closed).
- Normalising:
  - Shopify word sizes (Small → S) map to the journal's letters.
  - Money attributes are converted to the comparison currency with NBG rates, or dropped (fail closed).
- FX (ADR-0014 amended):
  - `FX_CURRENCIES` default is USD, EUR, GBP, CAD.
  - NBG is asked **one currency per request**: on 2026-12-05 NBG answered several multi-currency queries
    with `[]` while single-currency queries kept working.
  - A day with fewer rates than configured is asked again, at most every 10 minutes.
- UI:
  - Industry → Agent → Sources: "Live APIs" cards (status badge, environment, last success, Connect / Settings /
    Test, switch once connected) above "Demo sources".
  - `ui/source-connect.ts` sheet: environment (test marked), fields per environment, write-only key fields
    showing `••••last4`, security note, provider docs link, errors under the form in ka/en.
- Verified live (2026-12-05):
  - mock.shop connected from the UI; "Slides" (25 CAD) became a NEW candidate for a Dressup request.
  - Binance testnet and live, and CoinGecko keyless, answer.
  - eBay sandbox and auto.dev need the user's own keys.
