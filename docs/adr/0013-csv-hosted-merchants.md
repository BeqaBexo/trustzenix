# ADR-0013 · CSV → MCP: hosted merchants inside a validated, scanned import

**Status:** accepted (2026-12-04) · **Spec:** US-13, §8 (`POST /merchants/import`), §9 ("CSV → MCP is just adding
a new CSV"), §9.1 (CSV format), §13.3 plans table.

**Context.** The two demo merchants run as separate containers from `merchants/common/server.py`. An upload at
run time cannot start a container without giving the API the Docker socket (host takeover risk), and writing
files into the image is lost on restart. A price list from a stranger is untrusted input: formula cells, hidden
Unicode, prompt injection in descriptions, absurd prices, a payee IBAN typo.

**Decision.**
1. **Hosted merchants.** The import is stored in PostgreSQL (`merchant_catalogs`: rows, sha256, version). The
   control plane builds the merchant with the *same* `build_server()` used by the containers and registers it in
   the MCP gateway in-process. Same tools, same signed quotes, same quarantine and Decision Binding.
   It is rebuilt from the DB at startup. Registry `url = hosted:<id>`.
2. **Custodial signing key.** TrustZenix generates the merchant's Ed25519 key in its KeyStore and puts the
   public key in the registry. The signature still proves "this quote came from this catalogue version", but
   not the shop's own intent, so hosted merchants start at a lower **trust** (`IMPORTED_MERCHANT_TRUST`, 60,
   data), shown as "hosted" in the UI. A shop that runs its own MCP server keeps its own key (the containers).
3. **Strict validation, all-or-nothing.** UTF-8 (BOM allowed), ≤ 256 KiB, ≤ 500 rows, the exact §9.1 header;
   per field: SKU pattern, category tag `[a-z0-9_]`, price a positive decimal with ≤ 2 places (never float),
   integer stock / days / quality in range, length caps, no duplicate SKU, no leading formula characters
   (`= + - @ \t \r`) in text. Every problem is reported with row + field + stable code; any error → nothing is
   stored. Payee must be a Georgian IBAN with a valid ISO 13616 mod-97 checksum.
4. **Injection scan at the door.** Every title and description runs through the firewall detectors
   (§10.2). A *strong* hit (instruction, hidden Unicode) rejects the import; weak hits are shown as warnings.
   This is in addition to (not instead of) the run-time quarantine.
5. **Preview first.** `dry_run: true` returns the parsed summary (products, categories, warnings) without
   storing anything; the UI shows it before the owner confirms.
6. **Mandate stays the gate.** An imported merchant is *known*, never *allowed*: the agent can buy from it only
   after the owner signs a mandate that lists it. Re-importing the same id creates a new catalogue version,
   audited with its sha256; changing the payee needs a new merchant id (the registry rule of §9.2).
7. **Entitlements are data.** `plans.limits_json.csv_import` and `merchants` (count). Pro and Business allow
   import (the demo tenant is Pro); the spec table lists import under Business only — we read the §2 pitch
   ("a small shop uploads a price-list CSV and becomes agent-ready in a minute") as a core feature.
8. JSON body (CSV text + metadata) instead of multipart: Pydantic validates it like every other input and no
   extra parser dependency is added.

**Consequences.** No Docker socket, no file writes, restarts keep imports; one code path for every merchant.
Hosted merchant state (stock after orders) is in memory like the containers'. Production would move hosting to a
separate `merchant-host` service with the same DB table and expose each one at a public MCP URL.
Code: `control_plane/merchant_import/`, `control_plane/api/merchants.py`; migration `0007`;
tests: `tests/test_merchant_import.py`.
