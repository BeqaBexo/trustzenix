# ADR-0014 · USD prices: the NBG official rate, fetched once a day, frozen per purchase

**Status:** accepted (2026-12-04) · **Spec:** US-14 ("USD price conversion — Exchange Rates API or fixed rate"),
§3 integrations table ("NBG and TBC commercial rates — convert USD/EUR prices to GEL").

**Context.** Mandate limits, policy checks and the TBC payment are all in GEL. A supplier may price in USD.
A hard-coded rate goes stale; a paid FX API needs a key and is not the legal reference in Georgia; the
National Bank of Georgia (NBG) publishes the official rate for every day through a public JSON API.

**Decision.**
1. **Source = NBG official rate**, stored in PostgreSQL (`fx_rates`, one row per day and currency, exact
   `NUMERIC`, parsed from the formatted string, never float). The receipts' equivalents (ADR-0011) use the same
   table.
2. **Once a day.** A background job checks hourly whether today's (Asia/Tbilisi) sync succeeded
   (`fx_sync` row: date, status, attempts, lease). If not, it claims the day with a 60 s lease row (committed
   before the HTTP call, so no DB transaction is held open and several API instances never fetch at once),
   fetches today's rates and records the outcome. Success → done for the day; failure → retried next hour.
   If a conversion needs a rate before the job ran, it triggers the same sync on demand.
3. **Fail closed.** No rate, or a rate older than `FX_MAX_AGE_DAYS` (3: covers weekends/holidays) → offers of a
   non-GEL merchant are not shown to the agent (`fx_unavailable`), never converted at a guessed rate.
4. **Currency is registry data.** `merchants.currency` (GEL | USD). A merchant answering in another currency than
   its registry entry is treated as a broken answer (rejected), like a payee swap.
5. **Frozen per purchase.** The rate is snapshotted on the run's offers at search time (`fx_rate`,
   `fx_quantity`, `fx_date`, `price_orig`). The quote is converted with the *same* snapshot, so the
   price-integrity check compares like with like and a day change mid-run cannot move the price.
   GEL = foreign × rate ÷ quantity, rounded half-up to the tetri, per unit price; a quote-level difference
   (fee, swap) is converted on its own, so `price_changed` still fires on a manipulated total.
6. **The owner signs the rate.** The Cart Mandate carries `fx {currency, total_original, rate, quantity,
   rate_date, source: "NBG"}`; it is inside `cart_hash`, so an approval covers the exact conversion.
7. **CSV import:** a price list may use `price_usd` instead of `price_gel`; the hosted merchant is registered
   with currency USD.

**Consequences.** No API key, an authoritative rate, one fetch a day, deterministic and auditable conversion.
The card is still charged in GEL by TBC; the bank's own card FX is not involved. Commercial (TBC) rates can be
added later as another provider behind the same table.
Code: `control_plane/fx/`; migration `0008`; tests: `tests/test_fx.py`.

## Amendment (2026-12-05, ADR-0025)
NBG is asked one currency per request (it answered some multi-currency queries with `[]`); `FX_CURRENCIES`
defaults to USD, EUR, GBP, CAD (the currencies live sources quote); a day stored with fewer rates than configured
is asked again, at most every 10 minutes.
