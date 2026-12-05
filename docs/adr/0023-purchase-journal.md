# ADR-0023: The purchase journal (Journal MVP spec v1.0) and the user's additions

Status: accepted (2026-12-05) · Source: `_Project_\TrustZenix\new\TrustZenix Journal MVP Spec v1.0.pdf` and
`TrustZenix Journal Import Template.xlsx` (outside the repo) plus the user's instructions in chat.

## Principles (user)
- Everything that describes data lives in tables: dictionaries, fields, hints, import aliases, numbering, agent
  behaviour, adapters, notification recipients. Code holds only rules that must fail closed (status moves,
  matching formula, validation types).
- Pages never scroll on a laptop: a busy page splits into tabs or sub-pages. Every resolution, phone included.
  Plain language, light blocks, modern and restrained; layouts checked against leading products before building.

## J1–J2 as built (migration 0022)
- `control_plane/journal/` bounded context: `domain/status.py` (DRAFT → … → FULFILLED/EXPIRED/CANCELLED, every
  other move refused; priority queue: urgent first, ties by the order added; line progress OPEN → BOUGHT with
  `qty_bought`), `domain/criteria.py` (must / prefer / exclude, unknown fails closed unless accepted, 0–100 score).
- Tables: `requests` (+ `priority`), `request_revisions`, `request_lines` (+ `qty_bought`), `request_events`
  (append-only trigger; each event is also written to the audit chain in the same transaction),
  `request_counters` (A-112 under a row lock; prefix in `platform_settings.journal.number_prefix`),
  `dictionaries` (shared rows have no company; a company adds its own), `field_definitions` (a field is
  described once and reused by every industry — the base for "suggest an existing field"), `industry_fields`
  (which industry uses which field, step, required, bounds, default), `field_configs` (company overrides).
- API: `GET /journal/schema`, `GET /journal`, `POST/PATCH /requests`, `POST /requests/{id}/submit`
  (Idempotency-Key), `/cancel`, `/events`.

## Next, in order (user's list)
1. J3 UI: Journal page (list, filters, saved views), new request (AUTO_IMPORT wizard; DRESSUP/EXTRA_GE line
   tables), detail with timeline; no scrolling (tabs / sub-pages).
2. Field templates per industry (admin tab): add a field → the system suggests existing `field_definitions`
   (deterministic match by labels/aliases; the LLM only ranks and drafts labels — a person confirms).
3. J6 Excel/CSV import wizard (upload → columns with remembered aliases → check and fix cells → confirm),
   template download, error report; manual entry stays.
4. J4–J5 agent: outbox → search → match → candidates with explanations; WATCHING; line status and quantity
   updated per purchase, then the next line; queue by priority then date.
5. Industry overview: what is being searched, found, amounts, 110 approvals, rejections, statuses.
6. AI agent settings (tabs, all tables): adapters (which sites / APIs per industry), search intensity, how to
   search, compare and rank (weights), behaviour rules, auto-approval rules.
7. Notifications: which phone numbers / emails get SMS for purchase, payment and approval — per event, config.
8. Activity log in the Account area: every action in plain words — who, when, what, the resulting state.
9. Then payment (user: "think about payment after all this").

## Items 2–8 as built (2026-12-05, migrations 0023–0029)
- Field templates per company (0025): shared `field_definitions` (+ company-only ones), `company_fields`,
  suggestions by labels/synonyms/keys, Industry → "ჟურნალის ველები".
- Excel/CSV import (0026, `openpyxl`): upload → columns (remembered) → check & fix with proposed corrections →
  commit; template generated from the database; one row = one car request, one file = one list request.
- Agent J4–J5 (0027): outbox written in the submit transaction, worker by priority then age, demo feeds as
  data, `match_mode` per field (data), candidates with ✓ ☆ ? ✗ explanations, excluded with reason, WATCHING →
  watch_hit / EXPIRED. Choosing a candidate is recorded; buying through the Guard comes with payment (item 9).
- Industry overview (Industry → "მიმოხილვა").
- AI-agent settings (0028): adapters per industry and per company on/off; settings dictionary (intensity,
  ranking weights = 100, behaviour, approval) with company values key → value, versioned, step-up to change.
- Notification recipients per event (0029): SMS numbers and e-mail addresses; e-mail sent after commit.
- Activity log (Account → "აქტივობა"): the company's audit chain in plain words, who / when / what.
- Still open: item 9 payment (with the user), real adapters with API keys (SecretStore), SMS gateway.
