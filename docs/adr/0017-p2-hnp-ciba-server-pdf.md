# ADR-0017: P2 — Human-Not-Present repeat orders, TBC ID CIBA approval, server-side PDF

Status: accepted · 2026-12-04

## Context
P2 of the spec (§4.2 US-16, US-17; §8 `GET /receipts/{run_id}?format=pdf`; §13.2 `ciba_mock`) is "an interface
and a Mock implementation". The plan table already carries the data flags (`human_not_present`,
`approval_channels` incl. `ciba_mock`, `dispute_pack`). TBC's Identity Assurance docs (read 2026-12-04:
`identity-assurance-ciba-flow`, `identity-assurance-bc-authorization`, `identity-assurance-ciba-oauth-token`)
document the CIBA endpoints but not every detail we need.

## Decisions

### US-16 Human-Not-Present repeat orders
1. A **repeat order** (`repeat_orders`) is a task + weekdays + time (Asia/Tbilisi) + a cap. Creating or resuming
   one needs step-up and the plan's `human_not_present` flag; at most 10.
2. **No new money authority.** The cap must be `0 < cap ≤ mandate approval threshold`, checked at creation and
   again by the policy on every run (`amount_limits` → `over_repeat_cap` → needs approval). Below the threshold the
   agent may already pay alone under the signed mandate; a repeat order only lets it *start* without the owner.
   Hence the mandate's `mode` field is not changed; the run is marked `runs.mode = "hnp"`, and its
   PaymentMandate carries `human_present: false` (AP2 v0.2).
3. Above the cap the run asks the owner exactly like any other run (web / Telegram / SMS / bank app). Nothing is
   bypassed.
4. Scheduling is in the reconciler loop. A due slot is claimed with `FOR UPDATE SKIP LOCKED` and advanced in the
   same transaction (no double runs across workers). A slot is **skipped and logged** (`repeat.skipped`) when the
   kill switch is on, no mandate is active, or the previous run of the order is still open.

### US-17 TBC ID CIBA approval (`ciba_mock`)
5. Contract as documented: `POST /psd2/openbanking/oauth/bc-authorization` (form: `client_id`, `scope=openid`,
   `login_hint` JSON with exactly one of `personal_number` = `PNOGE-…` or `msisdn`) → `auth_req_id`,
   `expires_in`, `interval`; poll `POST /openbanking/oauth/token` with
   `grant_type=urn:openid:params:grant-type:ciba`. Polling only.
6. **Not documented by TBC**, chosen from the OpenID CIBA Core / RFC 6749 standards and kept in one mapping
   (`approvals/ciba.py::CibaClient.poll`): the pending/denied codes (`authorization_pending`, `slow_down`,
   `access_denied`, `expired_token`), and `binding_message` (we send a short code from `cart_hash` so the owner
   can match the bank app with our card). TBC's flow is a two-step SMS-OTP (`user_code`, `id_token_hint`); the
   mock collapses it into one "push" tap. The real client must confirm these with TBC before going live.
7. The mock (`mock_tbc/app.py`) mirrors the paths and fields and adds a **simulated bank app** at
   `/mock/ciba/app`. Its `id_token` is unsigned (mock only); a real integration verifies the bank's signature
   via JWKS and needs TBC's mTLS client certificate. Only the mock is wired (`ciba_enabled` + mock provider).
8. Fail closed: only an explicit token approves, only `access_denied` rejects; transport errors or unknown
   answers leave the approval pending (the web card still works). The bank is never called inside a DB
   transaction; the answer is applied in a fresh transaction that re-locks the approval and checks it is still
   the same pending request. We store only `sha256(id_token)` in the audit chain.
9. Bank-app approval counts as strong customer authentication, so it stands in for our step-up/OTP. The approval
   is still signed with the owner key over `cart_hash`, and the policy is re-checked before the hold.
10. Approvals created on the `ciba_mock` channel are sent automatically by the reconciler; on any other channel
    the card shows "Approve in the TBC app" when the plan allows it.

### Server-side PDF
11. `GET /receipts/{run_id}?format=pdf&lang=ka|en` and `GET /payments/refunds/{id}/dispute-pack?format=pdf`
    (plan flag `dispute_pack`) are rendered with **fpdf2** and a vendored **DejaVu Sans** (Latin + full Georgian in
    one static font; Bitstream Vera/public-domain licence, file in `control_plane/assets/fonts/`). This replaces
    ADR-0011's "browser print only" for these two documents; the receipt documents of ADR-0011 keep printing in
    the browser.
12. Labels come from `web/src/locales/*.json` (copied into the image) so ka/en stay in one place. The font has no
    `₾`, so amounts print as `GEL`; any other glyph the font lacks becomes `?` — never silently dropped. The JSON
    remains the source of truth; the PDF prints the hashes so it can be checked with `GET /audit/verify`.

### Web bundle
13. Locale dictionaries are lazy chunks; the active one loads before the first render (`provideAppInitializer`).
    The initial bundle drops from 583 kB to 463 kB, under the 500 kB budget.

## Consequences
Migrations 0011 (repeat orders, `runs.mode`, `runs.repeat_id`) and 0012 (CIBA fields on approvals). New
dependency `fpdf2` (+ `fonttools`, `pillow`). Going live with CIBA needs TBC sandbox access, a client certificate
and confirmation of the points in decision 6.
