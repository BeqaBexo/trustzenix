# ADR-0027: Settings hub, notification rules and the delivery log

Status: accepted (2026-12-06)

## Context
Settings were spread over separate screens: the mandate, payment methods, the organization, the agent's
settings and sources (a tab on the Industry page), and a notifications screen. That screen had only an
event × channel switch matrix, which was hard-coded in the frontend.
The owner asked for:
- one clear settings dashboard;
- notification rules: when to send, to whom, by which channel, from what amount, and quiet hours;
- a log of what was sent, to whom, when and with what result;
- sources and API keys inside settings;
- everything as database rows.

## Decision
- **Hub `/c/{slug}/settings`**: a side menu on a laptop, a scrolling chip row on a phone. This follows the
  Stripe/Ramp settings pattern.
  - The menu comes from `settings_sections` (migration 0035; data in `content/data/settings.json`).
    Each row holds the order, part (company | notify), icon, path, and name and description in ka + en.
  - `GET /settings/content` returns the menu and its `st.*` texts. With no sections it fails closed: 503
    `content_missing`, and the hub shows an error instead of a guessed menu.
  - Each section is a child route that reuses the screen already doing the job:
    - limits → the mandate page;
    - automation and sources → `IndustryAgent`, which now takes a `sections` input from route data;
    - payments → the payment methods page;
    - company → the organization page;
    - recipients → `NotificationRecipients`.
    No logic is duplicated.
  - A reused screen keeps its own header. A section without one gets the menu row's name and description.
- **Overview**: one light card per section with one or two status lines (mandate, agent version, sources,
  card and wallet, plan, rules on, SMS number, recipients, sent and failed). Each fact comes from the
  endpoint that owns it. A fact that fails to load is left out, never guessed. A missing mandate, card or
  phone, or a failed send, is marked as a warning.
- **Notification rules** (migration 0034, `notify/rules.py`): one rule per event, grouped. It holds on/off,
  the channels besides the app (the app always shows everything) and, for money events, a minimum amount.
  - The rule is saved as soon as it is changed.
  - A weaker rule asks for the second factor: turning a rule off, removing a channel or raising the minimum.
  - Every change goes to the audit log.
  - The phone number, Telegram and quiet hours sit in a side panel, `NotificationChannels`. Saving the quiet
    hours sends no event matrix, so it never changes the rules.
- **Delivery log** `GET /notifications/log`: filter by channel and status, server-side paging. The page size
  and the number of days come from `platform_settings` (`notify.log_page_size`, `notify.log_days`). E-mail
  addresses are masked and links are never shown.
- The old notifications screen (`pages/settings.ts`) and its locale keys (`settings.title/lead/events/...`,
  `nr.tab.*`, `event.*`) are removed. The keys still used by the channels panel stay.

## Consequences
- The screen texts for the hub live in the database, as in ADR-0026; changing them needs a migration or a
  seed.
- The old routes `/mandate`, `/payments` and `/organization` still work for existing links.

## Amendment (2026-12-06): personal account, mobile menu, lists as data
- **Phone menu.** On a phone or tablet the hub shows one switcher button with the current section; tapping it
  opens the grouped menu. There is no sideways-scrolling chip row.
- **Account = the person only** (`/c/{slug}/account`):
  - a profile hero;
  - an *Overview* tab with four cards: Profile (edit own first and last name and position), Account protection,
    My companies, What I did lately;
  - *Sign-in & security* and *Activity*. The Activity tab has an "Only mine" switch.
  The card and plan moved to Settings → Company & plan, which now lists the plan's entitlements.
- **`PUT /account/profile`** changes the signed-in person's own name and position. Validation:
  - Pydantic with `extra=forbid`, so the e-mail is not editable;
  - the same name rules as onboarding;
  - the position must be one of the known job titles.
  The change is audited as `account.profile_changed` with a diff.
- **`GET /account/content`** (migration 0036 seeds `content/data/account.json`) returns the texts, the
  `recent_items` and `password_max_age_days` settings, and the lists. It fails closed with 503 when they are
  missing.
- **`GET /activity?mine=true&size=n`** returns only what the signed-in person did.
- **Lists are data, not code.** Comma lists in `platform_settings`, read by `content.lists()`:
  - `account.tabs` (code:icon);
  - `account.checks`;
  - `settings.plan_limits`;
  - `settings.log_channels` and `settings.log_statuses`. The log refuses any other filter with 422
    `bad_filter`;
  - `settings.log_ok_statuses` and `settings.log_bad_statuses`, the colours of the log statuses.
