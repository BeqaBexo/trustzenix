# ADR-0028: Agent demo flow — catalogue source, LLM analyst, re-checks, every payment path

Status: accepted (2026-12-06), built in phases A–E below; §D as built and §F added the same day

## Context
The owner asked for one end-to-end, visible demo on all four demo industries:
1. a journal is uploaded;
2. the agent starts, searches a real catalogue and analyses the offers with the LLM (info + evaluation);
3. if nothing fits, the agent looks again later; if an offer appears or changes, it acts again;
4. purchases are paid automatically where the rules allow;
5. every payment path is simulated: auto pay (0), SMS/e-mail approval above a limit (110), waiting for the
   global limit (120), stop (313), amount block (hold) and its capture or release, and refund;
6. the rails are TBC, Flitt and Solana, using the owner's own keys.

Product data: DummyJSON (`https://dummyjson.com/products/...`, keyless, 24 categories). Price is in USD, and
each product has rating, stock, discount, warranty, shipping, return policy and minimum order. There is no
crypto category, so the crypto industry keeps Binance and CoinGecko (ADR-0025).

How comparable agent products work: Shopify, Amazon and Klarna shopping agents, Ramp and Brex spend agents,
Stripe's agentic checkout. The pattern they share:
- **retrieve → deterministic filter → model ranks and explains → policy engine decides → human
  approval above thresholds → payment with idempotency and holds**;
- the model's output is advice in a fixed schema, never the authority;
- every step is shown to the person as a timeline.
This product already follows that pattern (spec §10, ADR-0023/0024/0025). The work below completes it.

## Decision

### A. Catalogue source `dummyjson` (sources/adapters/dummyjson.py)
- A keyless provider. Host allow-list `dummyjson.com`, through SafeHttp: https only, no redirects, size and
  time caps.
- One `agent_adapters` row per industry:
  - `dummyjson_fashion` (Dressup);
  - `dummyjson_import` (Extra.ge);
  - `dummyjson_auto` (Auto Import).
- **Which categories feed which industry, and how a product becomes journal attributes, is data**: the row's
  `config_json` holds `categories` (slug → attribute overrides), `price_key`, `brand_key`, `title_key` and
  `defaults`. The code only reads these.
- Keyless (`auth = none`) providers count as connected in their safe default environment, so the demo needs
  no clicks. A company can still turn one off.
- Review texts and reviewer e-mails are dropped at the adapter. Only the average rating, the review count and
  the policy facts are kept.

### B. Analyst — the LLM advises, code decides (control_plane/analyst/)
- `AnalystPort.assess(brief) -> Assessment`.
  - The *brief* holds the request's criteria, the offer's typed facts (numbers and codes), the deterministic
    checks (✓/☆/?/✗) and the offer's text, which has passed through `firewall/quarantine.py`.
  - The *Assessment* (Pydantic, `extra=forbid`, capped lengths) holds:
    - `summary`, `pros[]`, `cons[]`, `risks[]` (ka + en);
    - `recommendation` BUY | WAIT | SKIP;
    - `value_score` and `confidence` (0–100).
- Adapters:
  - `ClaudeAnalyst`: Claude Opus 5.5 with structured output (`output_config.format` json_schema) and
    server-side refusal fallbacks. It is metered by the existing daily spend cap.
  - `RuleAnalyst`: deterministic; used when the LLM provider is `replay` or the LLM fails, and labelled
    "rule-based" on screen. No hidden fallback is presented as AI.
- Runs from the outbox (`journal.assess`) after the search transaction, never inside a DB transaction. Only
  the top-N candidates are assessed (a DB setting).
- **Safety rule: the model can only make things safer.** Auto-buy still needs the deterministic match, the
  limits and the Guard. A `SKIP` from the analyst vetoes auto-buy. A `BUY` never bypasses anything.
- Each assessment is stored in `candidate_assessments` and audited (`analyst.assessed`, with the model, mode
  and hash of the brief).

### C. Re-checks and changes
- A WATCHING request is searched again every `journal.watch_interval_s`, and its sources are re-collected
  every `sources.watch_interval_s` (DB settings; the owner can set 1800 or 3600).
- **Change detection.** When a stored offer's price, stock or availability changes, or a new offer appears,
  the store records `offer_changed` or `offer_new` and queues `journal.reevaluate` for the open requests of
  that industry. Re-evaluation searches again (new candidates), re-assesses changed candidates and can trigger
  auto-buy. A price rise above the limit simply fails the deterministic check.

### D. Rails — the Guard pays through a rail (as built)
- The Guard speaks one `PaymentProvider` contract; each rail maps its answers to the same status words
  (`WaitingConfirm`, `Succeeded`, `Returned`, `Failed`, …), so the Guard's state machine is rail-agnostic.
  - TBC: the existing TPay client against MockTBC, or the real API by `.env`.
  - Flitt (`payments/flitt.py`): Flitt's public host-to-host contract (`/api/recurring/` with `preauth`,
    `/api/capture/order_id/`, `/api/reverse/order_id/`, `/api/status/order_id/`; SHA-1 signature). `FLITT_MODE`
    = `mock` (the contract double `mock_tbc/flitt.py` with Flitt's published test merchant) | `live`
    (`FLITT_MERCHANT_ID` / `FLITT_PAYMENT_KEY` from `.env`; missing → the rail is not offered) | `off`.
  - Solana: since ADR-0030 also a Guard rail (USDC hold → settle / release on the custodial escrow; no
    refund after settle). The old cart path keeps its own escrow flow (ADR-0016).
- The company's rail is data: agent setting `payment_rail` (TBC | FLITT | SOLANA), chosen in Settings → Automation.
  `guard/rails.py` picks the provider and the saved card token (mandate card; on a contract double, a demo
  company uses the double's test card from `platform_settings`). A rail that is not configured is never used.
- **110 = amount block** (agent setting `hold_on_approval`, default on): the amount is pre-authorised on the
  card after the 110 transaction commits; approve → capture; reject → released at once; timeout → released by
  the worker (`release_holds`). A refused hold ends the purchase (313, no money moved). An unknown answer is
  stored as `hold_unknown`, and the bank is asked before anything is released — never assumed.
- **Refund** (`POST /guard/transactions/{id}/refund`): owner only, second factor, Idempotency-Key, audited
  (`guard.refunded`); the ledger gets an `ADJUST` of the full amount, so the 24-hour limit is freed.
- New notifications: `payment_released`, `payment_refunded`.

### F. Message templates are data (amendment, 2026-12-06)
- Every notification event has exactly one message template, with the event's own code: platform default in
  `content_texts` (`nt.msg.<event>`, plus `nt.reason.<code>` for the reasons a message names). No message text
  is in code or read from a file at runtime.
- A company may reword any template in ka + en (Settings → Notifications → Message templates), stored in
  `notification_templates` (RLS). Reset returns to the default.
- Checked on the server before saving: only the default's placeholders; `{link}` kept wherever the default
  has it; no typed link or web address (anti-phishing: an SMS that looks like ours must not send people
  elsewhere); a length cap (`notify.template_max_len`). Saving needs the second factor and is audited.
- `budget_80_percent` is now really sent: by the purchase that pushes a 24-hour limit past
  `notify.budget_alert_pct`.

### E. Demo story (visible)
- `GET/POST /demo/story`: one click per industry, or for all four. It:
  1. imports that industry's sample journal (DB data);
  2. submits it;
  3. lets the agent run, with each payment path forced through `X-Mock-Scenario` data on the sample rows.
- The UI page "Agent at work" shows four lanes with a live timeline: upload → search (sources, counts) →
  analysis (score, BUY/WAIT/SKIP, why) → decision → payment path (0 / 110 hold + SMS / 120 / 313 / refund) →
  result. Each step links to the journal request, the transaction and the sent SMS (delivery log / Mailpit).
- As built (2026-12-06): `GET /story` + `POST /story/start` on `/story`, per company. Each story is the
  `platform_settings` row `story.<PROFILE>` (settings, request, lines, steps); request dates are `dates`
  {field: days from today} (older rows: `need_by_days`). Stories exist for FASHION_DISCOUNT and
  IMPORT_LANDED_COST (three lines: 0 / 110 / 120, reject → 313, the waiting one pays) and AUTO_AUCTION_AI
  (one car per request, so one path: 110 hold → a person approves → captured; migration 0039). The limits
  leave room for a USD/GEL rate between about 2.5 and 2.9.

## Consequences
- With `LLM_PROVIDER=anthropic` and a key in `.env`, the analysis is Claude's. Without them it is rule-based
  and says so.
- The owner's TBC, Flitt and Solana credentials go only in `.env`. Missing ones mean the rail's contract
  double is used, and it is labelled "simulation".
