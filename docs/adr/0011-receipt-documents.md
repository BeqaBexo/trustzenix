# ADR-0011 — Receipt documents and NBG equivalents

Status: accepted · 2026-12-03 · extends spec §13 (US-10)

## Context
The Receipts screen showed one explanation per run ("why this order"). Owners also need a document per money
operation, like a bank's or accounting department's receipt: a number, who paid whom, the purpose of payment,
line items, amounts, the date, the authorisation, and a currency equivalent.

## Decision
- Table `receipt_documents` (migration 0005): `seq` identity, unique `number` `TZ-<year>-<6 digits>`, `kind`
  (`payment` | `refund` | `verification`), unique (`kind`, `source_id`), `run_id`, `amount_minor` BIGINT,
  `operation_at`, `issued_at`, `doc_json` (frozen body), `doc_hash` (sha256 of canonical JSON).
- Issued idempotently by `receipts.service.sync()` under an advisory lock. Issuing appends `receipt.issued`
  `{number, kind, hash}` to the audit chain in the same transaction. A document is never edited or renumbered;
  a refund gets its own document that points to the original one.
- Types: `payment` = a captured purchase (held / charged / released, only delivered quantities);
  `refund` = a completed Refund; `verification` = the 0.10 ₾ card-binding check. Seed payments are skipped.
- Equivalents (USD, EUR — config) use the National Bank of Georgia's official rate in force on the operation
  date (public API, `date=` param, `rateFormated` parsed as `Decimal`), cached in table `fx_rates`
  (`rate_date`, `code`, `quantity`, `rate NUMERIC(14,6)`). They are informational, outside the hash, fetched
  outside any DB transaction, with a timeout; on failure the document is shown without them (`fx_provider=off`
  disables them).
- Legal framing on every document: it is the payer-side payment confirmation, not a VAT invoice or fiscal
  receipt (the seller issues those). Amounts in GEL.
- API: `GET /documents?kind&from&to`, `GET /documents/{number}` (body, integrity check, audit seq,
  equivalents). The old `/receipts/{run_id}` explanation stays and is linked from the document.

## Statement (ამონაწერი) and export
- Filters (type, period, seller, card) are one `Filters` dependency shared by the list, the totals and the
  statement; values are validated (enum, ISO dates, `from ≤ to`, seller/card patterns) and applied as bound
  JSONB predicates. The UI keeps them in the URL, re-validating them before use.
- `GET /documents/statement` returns the matching receipts with totals (paid, refunded, net), optionally every
  receipt in full (`full=true`, max 100; max 500 rows otherwise, else 422 `statement_too_large`).
- PDF is produced by the browser's print engine (Save as PDF; the file name is set from the document number).
  A server-side PDF library was not added; that needs a new dependency and a vendored Georgian font, so it is
  left for a later decision.
- CSV (UTF-8 BOM, with each receipt's hash) is built in the browser; cells that a spreadsheet would run as a
  formula are prefixed with an apostrophe (CSV-injection guard).

## Consequences
One PostgreSQL database, two new tables: the documents live next to the audit chain so issuing and anchoring
are one transaction. US-15 Telegram moves to ADR-0012.
