# ADR-0026: Home as a command centre; its content comes from the database

Status: accepted (2026-12-06)

## Context
The home screen was built on the legacy Runs model (`/overview`). The product now runs on the Journal
(ADR-0023), the Guard (ADR-0024) and real sources (ADR-0025), so the home said little about what matters:
what the agent is doing, what waits for a person, how much of the 24-hour limits is used.
The trust pipeline diagram showed the old mandate → hold → settle flow.

The owner also asked that the screen's texts, errors, numbers and steps live in the database and not in code.
This deviates from CLAUDE.md "UI text only from `web/src/locales/*.json`" for this screen.

## Decision
- **Live read model `GET /home`** (`control_plane/api/home.py`), read only, under the company's RLS.
  It returns:
  - the company and the agent: stopped or not, auto-buy, sources on, live APIs connected, source errors;
  - the 24-hour limits (shared with `/guard/limits` through `guard/usage.py`);
  - request counts;
  - payments: 110 approvals with `expires_at`, 120 waiting, paid and stopped in 24 h, the latest transaction;
  - the latest journal events.
- **Content `GET /home/content`** (loaded once per visit):
  - texts (ka + en) from `content_texts`;
  - the pipeline steps from `pipeline_stages` (actor, icon, name, description, `active_on` Guard statuses,
    `blocked_by` 313 reasons, `optional`);
  - the tunables from `platform_settings` `home.*` (refresh interval, items shown, meter thresholds).
- Migration 0032 seeds them from `control_plane/content/data/home.json`, and `seed` does the same, only for
  rows that are missing, so an admin's edits survive. The app role only reads these tables.
- **Fail closed:** without its `home.*` settings, `/home` answers 503 `content_missing`.
  An unknown Guard status lights no pipeline step.
- **Kept in code:** logic only. That covers the mapping algorithm, the Guard's own status codes 0 and 313, and the
  journal's closed statuses.
- **Kept in the locale files:**
  - the generic `common.error`, shown when even the content could not load;
  - the journal event texts `jr.ev.*`, shared with the journal screens.
- **UI:** the diagram is smaller and every step carries a one-line description (what it does and why).
  It lights up from the latest Guard transaction.

## Consequences
- An admin changes the home's texts, steps and thresholds in SQL, with no deploy.
- The layout has six card slots; a seventh step needs a layout change.
- The rest of the app still uses the locale files. Moving other screens is done screen by screen when they
  are reworked.
- Templates use the `dt` pipe for database texts; `i18n:check` keeps checking the `t` keys.

## Amendment 2026-12-06: the journal list
The same principle applies to the journal list (`/journal`):
- **Content `GET /journal/content`:**
  - texts (`content_texts`, screen `journal`);
  - how each request status reads, from `request_status_views`: name, tone, `live` (the agent works on it now)
    and a one-line "what happens now";
  - the filter chips and their statuses (`journal_groups`);
  - `platform_settings` `journal.page_size` and `journal.refresh_seconds`.
- Migration 0033 and the seed load them from `content/data/journal.json`. The seed now reads every
  `content/data/*.json` file.
- **Fail closed:** without `journal.page_size`, the content call answers 503 `content_missing`. The list data itself
  stays readable.
- **UI:**
  - a header that says what the journal is;
  - gold "New request" as the one primary action;
  - status chips with counts, tinted by group;
  - every row shows its status with a pulsing dot while the agent works, plus what happens now;
  - an empty state that explains the three steps;
  - the list refreshes itself.
- **Still in the locale files** (shared with the request detail and form screens until those are reworked):
  `jr.st.*`, `jr.prio.*` and `jr.col.name/qty/maxPrice/status`.
