# ADR-0020: Many companies, team members with roles, and an admin panel

Status: accepted (2026-12-05); phase A implemented (2026-12-05) · Supersedes spec §4.3 "Registration, multiple users, role management" and
ADR-0015 §8 "one tenant per deployment" · Extends ADR-0015, ADR-0018

## Context
The product will be hosted for many companies. Each company has several people who sign in, and they need
different rights. Every business setting is to be managed from an admin panel rather than from `.env`:
limits, the plan, which events send an SMS, mandates, payment methods.

Today the system serves one tenant. `TENANT_ID` is a constant in `notify/notifier.py`. Only `users` and
`notification_prefs` carry a `tenant_id`. The audit chain, the kill switch, mandates, runs and payments are
all global.

## Decision

### 1. Tenant isolation, enforced twice
- Every business table gets a `tenant_id NOT NULL` column with a foreign key to `tenants`. The existing rows
  are backfilled to the current tenant in the same migration. Child tables use composite foreign keys
  `(tenant_id, parent_id)`, so a row cannot point at another company's parent.
- **Application layer:** each request resolves `TenantContext(tenant_id, user_id, role)` from the session.
  Repositories take the context and filter by it. No query reads a tenant from a constant.
- **Database layer:** PostgreSQL Row-Level Security on every business table, with `FORCE ROW LEVEL SECURITY`
  and the policy `tenant_id = current_setting('app.tenant_id')::text`. `db.session_scope(ctx)` runs
  `SET LOCAL app.tenant_id` inside each transaction. If the application forgets a filter, the database still
  returns nothing (fail closed). Migrations and platform jobs use a separate role with `BYPASSRLS`. The app
  role never has it.
- Background workers (reconcile, notifier outbox, FX, Telegram, repeat orders) loop over the tenants and
  open one scoped transaction per tenant.
- **Per-tenant state:** the audit hash chain (an advisory lock per tenant and `prev_hash` per tenant), the
  kill switch, idempotency keys `(tenant_id, key, endpoint)`, the agent wallet and vault, Telegram binding,
  rail state and receipt numbering.
- **Merchants:** platform merchants (`tenant_id` NULL, read-only to companies, curated by the platform admin)
  and company merchants (CSV import, ADR-0013), visible only to their company. RLS allows `tenant_id IS NULL`
  for reads on this table only.
- **FX rates** stay global (public NBG data).

### 2. Roles (memberships, not a field on the user)
> **Superseded by ADR-0021 §6:** there are no roles. Every member of a company is a manager with full
> rights; protection comes from step-up, audit attribution and the last-member rule. The table below is
> kept for history only.

`memberships(user_id, tenant_id, role, status)`. One person may belong to several companies and picks the
active one after signing in. `users.role` is removed.

| Permission | owner | manager | employee | accountant |
|---|:-:|:-:|:-:|:-:|
| Start a purchase, see own runs | ✓ | ✓ | ✓ | – |
| See all purchases, receipts, statement, Audit Log | ✓ | ✓ | – | ✓ |
| Approve or reject purchases, kill switch | ✓ | ✓ | – | – |
| Mandates: create, amend limits, revoke (step-up) | ✓ | ✓ | – | – |
| Payment methods: bind card or wallet, choose the default rail (step-up) | ✓ | ✓ | – | – |
| Notification rules for the company (events → channels) | ✓ | ✓ | – | – |
| Merchants: CSV import, trust, enable or disable | ✓ | ✓ | – | – |
| Invite, change role, remove: employee and accountant | ✓ | ✓ | – | – |
| Invite, change role, remove: manager | ✓ | – | – | – |
| Plan, company profile, transfer ownership, delete company | ✓ | – | – | – |
| Own profile, password, 2FA, own phone and own alerts | ✓ | ✓ | ✓ | ✓ |

- Permissions live in a single table in code (`control_plane/access/permissions.py`). Routes declare
  `Depends(require("mandate.amend"))`. The default is deny: a route without a permission fails a test.
- **Approval authority** is data. Each company sets per-role amount caps (for example, a manager approves up
  to X GEL and the owner approves above that), stored in `tenant_settings`.
- A company always has at least one owner. The last owner cannot leave, be demoted or be removed.
- 2FA is mandatory for owners and managers outside demo mode.
- Changes to role, limits, mandate, payment method or plan require step-up and are written to the tenant's
  audit chain.

### 3. One person, many companies: identity first, company second
This is the pattern used by Slack, Stripe, GitHub, Notion and Xero.
- **The account is the person, not the company.** Sign-in asks only for email, password and 2FA, never for
  a company. A company picker on the login page would reveal which companies exist and would force a second
  login per company.
- **After sign-in:** a person with one company goes straight in. A person with several companies goes to the
  last-used company (remembered per user on the server) or, the first time, to a picker that shows company
  name, ID code and the person's role there.
- **The company is in the URL:** `/c/{slug}/…`. Two tabs can show two companies at once, and a shared link
  always opens the right company. The UI sends `X-Tenant: {slug}` on every API call. The server checks
  membership on every request and sets the RLS tenant. A non-member gets 404, never 403, so the company's
  existence is not revealed.
- **Always visible:** the sidebar header (top bar on a phone) shows the company's initials badge in a stable
  per-company colour, its name and the person's role, for example "Sadarbazo · Manager". It opens the
  switcher, which offers search, the list of companies with roles, and "create company".
- **Wrong-company guard:** every confirmation of a sensitive action names the company, for example
  "Change the limit for **Sadarbazo LLC**?". Approval SMS, Telegram and email messages start with the company
  name.

### 3a. Sign-up and company details (KYB)
- **Account sign-up:** email, then a verification link, then a password, then 2FA (mandatory outside demo
  mode). It is rate-limited per IP and per email, with uniform answers. The new account belongs to no
  company: next comes "create a company" or a pending invitation.
- **Create a company (wizard):** legal form (LLC, individual entrepreneur, JSC and similar), legal name in
  ka and en, **identification code** (9 digits; 11 for an individual entrepreneur's personal number),
  legal address, contact phone, VAT payer yes/no and, optionally, a logo. The creator becomes the owner on
  Basic.
- **Verification status:** `unverified` → `verified` (platform admin) → `suspended`. An unverified company
  can explore and simulate but cannot bind a real payment method or move real money. In demo mode the check
  is relaxed. If a second company is created with an ID code that is already registered, it is never merged
  or rejected silently: it goes to platform review, and the original company is not disclosed.
- **Data minimisation:** collect only what payments and receipts need. Personal ID numbers (the CIBA login
  hint) are Fernet-encrypted at rest and shown masked.
- **Invitation:** an owner or manager enters an email and a role. The invitee gets a 72-hour single-use
  token (only its SHA-256 is stored) and sets a password (and 2FA for manager or owner). The invitation can
  be revoked, and a pending invite can be sent again. An invitation never grants more than the inviter
  holds.
- Google sign-in (ADR-0018) checks memberships instead of `GOOGLE_ALLOWED_EMAILS`.

### 4. Admin panel (`/admin`, by permission)
- **Company:** names (ka/en), timezone, default language.
- **Team:** members, roles, invitations, sessions, remove a member.
- **Plan:** shows the current entitlements and usage. Switching plans is checked against usage (for example,
  you cannot downgrade with 3 active mandates onto a 1-mandate plan). Payment for plans is out of scope; the
  switch is recorded and audited.
- **Limits and mandates:** a guided editor for new mandate versions (signed as today), plus approval caps
  per role.
- **Notifications:** a company-wide matrix (event × channel: web, SMS, Telegram, email) that sets what is
  allowed. Within it each user picks their own phone, channels and quiet hours. The spec §13.3 rule still
  holds: system flag, plan and preference must all be on.
- **Payment methods:** bind or unbind a card (TPay) or wallet (Solana) and choose the default rail.
- **Alerts:** budget %, mandate expiry days and similar values move from `.env` to `tenant_settings`
  (the `.env` values become defaults for new companies).
- **Security:** Audit Log, chain verification, kill switch.

### 5. Platform admin (operator of the hosted service)
A separate `platform_admins` list (not a tenant role) with mandatory 2FA. It covers companies (list,
suspend), plans (edit entitlements, as data), platform merchants and system health. It cannot see a
company's purchases or audit detail. Every action goes into a platform audit chain.

### 6. What stays in `.env`
Secrets and infrastructure only: database URL, API keys (TBC, SMS gateway, LLM, Telegram), session and
encryption keys, provider switches. They are never shown in or edited from the UI.

## Phase A as built (2026-12-05)
- **Two database roles.** The schema owner (`trustzenix`) runs migrations (the `migrate` job, using
  `DATABASE_OWNER_URL`). The app role (`trustzenix_app`) owns nothing, has no BYPASSRLS, and has neither
  UPDATE nor DELETE on `audit_log`. The server refuses to start as any other kind of role
  (`db.check_role_is_safe`). It also refuses to start with an owner URL outside demo mode, where that URL
  only enables the demo reset. RLS is `ENABLE`d (not `FORCE`d): the owner is exempt by design, and the app
  never uses the owner role.
- **Company context.** `control_plane/tenancy.py` keeps a ContextVar. A SQLAlchemy `after_begin` hook copies
  it into `set_config('app.tenant_id', …, true)` at the start of every transaction, so a pooled connection
  never carries a company over. New rows take their `tenant_id` from that context; with no company,
  creating a company row raises an error.
- **Where the company comes from.** Sessions take the user's company. Scripts using the operator token send
  `X-Tenant` (a slug or an id). With exactly one company, the header may be omitted. With several, a
  missing header returns `400 tenant_required` and an unknown one returns 404. Background jobs run through
  `jobs.each_tenant`.
- **Public entry points** (SMS link, bank callback, Telegram buttons) resolve their company through
  `tenant_of(kind, ref)`, a SECURITY DEFINER function that returns only the company id. The shared Solana
  escrow check uses `platform_open_holds_base()`, which returns one sum and no rows.
- **Platform scope (no RLS):** `tenants`, `plans`, `users` and their sessions and tokens, `fx_*`,
  `telegram_state`, `rail_state` and `wallet_keys` (the sealed system keys). Sign-in events and
  approval-link codes that match no company go to the platform audit chain.
- **Foreign keys.** The schema had no foreign keys between company tables, only `tenant_id → tenants`. With
  RLS on every table, an ID from another company resolves to nothing, so no composite keys are needed.
- **Tests.** `tests/test_tenancy.py` checks that rows are hidden across companies, that the database refuses
  cross-company writes, that nothing is visible without a company, that each company has its own audit
  chain and kill switch, the resolver, the role safety check, and `X-Tenant`. The suite runs as the app role.

## Consequences
- This is the largest change since P0. It touches every repository and route. Cross-tenant tests are added
  for every resource: a user of company A gets 404 for company B's IDs, and RLS is tested directly with the
  app role.
- The current data becomes tenant `tenant_sadarbazo` and its two users become members, so nothing is lost.
- Phases: A isolation, RLS and the tenant schema (slug, KYB fields, status); B memberships, roles and
  permissions, `/c/{slug}` routing and the company switcher; C sign-up, company wizard and invitations;
  D admin panel; E platform admin and KYB review. Each phase ends with green `make lint`/`make test`, ka and en UI text, and checks at
  390 px and 1440 px.

## Phase B2 as built (2026-12-05)

- Every app screen lives under `/c/{slug}/…`; older and short links (`/`, `/purchase`, `/approve/…`) open inside the
  person's current company. In-app links go through the `cpath` pipe / `CompanyState.link()`.
- The UI sends the URL's company as `X-Tenant` on every API call (not on `/auth/*` and `/companies*`).
  `require_operator` accepts it only for a company the person is an **active member** of; any other slug answers
  404 `tenant_not_found` (indistinguishable from a company that does not exist). Without the header the last
  company used (`users.tenant_id`) applies. Expired demos answer 401 `demo_expired`; suspended companies 403.
- `GET /companies`, `POST /companies/switch` (remembers the last company, audited in that company's chain),
  `POST /companies` (one more company, same KYB questions, Basic plan until verified; not in the demo).
  New companies get their default settings (notification prefs, kill switch) right after creation.
- The company switcher is always visible: sidebar on laptops, top bar on phones; it keeps the current section when
  switching. Slugs are readable (Georgian transliterated: „შპს კალაკი“ → `kalaki-xxxx`).
