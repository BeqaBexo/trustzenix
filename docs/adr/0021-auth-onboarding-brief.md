# ADR-0021: Sign-in, sign-up and onboarding (owner's brief)

Status: accepted (2026-12-05) · Source: `TrustZenix_Auth_Onboarding_Brief.pdf` (owner, kept outside the repo)
· Changes ADR-0015 (§7 2FA, §8 sign-up, §9 demo entry), ADR-0018 (allow-list, test code), ADR-0020 (§2 roles,
§3a invitation lifetime)

## Context
The owner wrote a detailed brief for sign-in, sign-up and onboarding. It follows the Slack/GitHub style,
collects only what work, security and Georgian law (the 2023 Law on Personal Data Protection, in force since
2024-03-01) require, and puts the identity code into clean layers. Where it differs from what was built, the
brief wins. There are two exceptions: the stack stays Angular and PostgreSQL (ADR-0001, ADR-0002), not
HTMX/SQLite.

## Decision

### 1. Layers (`control_plane/identity/`)
- `domain/`: entities and rules with no framework or DB: User, Organization, Membership, Consent,
  SecondFactor, Session. Examples of rules: email unique, company ID 9 digits (11 for an individual
  entrepreneur), 18+, marketing consent kept separate.
- `use_cases/`: one class per action. Register by email, verify email, sign in with password, sign in with
  Google, enrol authenticator, check second factor, sign in with a recovery code, save an onboarding step,
  finish onboarding, start a demo, reset password, sign out, delete account.
- `ports/`: interfaces for the user repository, password hasher, TOTP, mailer, SMS sender, OAuth provider,
  clock, audit log, rate limiter and encryption.
- `infrastructure/`: PostgreSQL repositories, Argon2id, pyotp, SMTP and console mailers, smsoffice, Google
  OIDC, the FastAPI routes. Use-case tests run against in-memory fakes, and the adapters get their own
  tests against PostgreSQL.

### 2. Sign-in
- Three ways: Google, email and password, or "View demo" (a separate button). The language switch is always
  visible, and the page works at 390 px.
- Wrong password and unknown email produce the same message. After a correct password: the second step, or
  the onboarding step where the user stopped. An unverified email gets "verify your email" and a
  "send again" button.
- **Authenticator (TOTP) is mandatory for every real account**, including Google sign-ins: Google is not our
  second factor. Codes are 30 s with ±1 step and no replay. **5 wrong codes lock the second step for 15 min**
  and the user is notified by SMS or email. "I don't have my code" leads to a recovery code.
- "Remember this device for 30 days" is P2. Even when it ships, money actions still ask for step-up.

### 3. Demo
- "View demo" creates a **separate temporary demo company per visitor**: its own seeded supplier data,
  mandate and history, deleted after 24 h by a cleanup job. Every demo sign-in is audited with a demo flag.
- The second step is shown in the demo too. Only `999999` is accepted, and only when **all three** hold:
  `DEMO_MODE=true`, the account carries the demo flag, and payments are test (mock or the TBC sandbox host).
  Otherwise the code is refused. This replaces `TEST_LOGIN_CODE` (ADR-0018 §3).
- **The server refuses to start** if `DEMO_MODE=true` while payments are live.
- A demo account cannot bind a real card or wallet, send real SMS (console only), change email or password,
  or invite anyone. A banner "Demo mode · test data" is always visible.

### 4. Sign-up
- **Email:** email and password (12–128 characters, no composition rules, the top 10,000 passwords refused,
  a password containing the email or name refused). Then a **6-digit email code** (15 min, 5 attempts,
  stored hashed). The answer is the same whether the email exists or not, and the real owner gets a
  "someone tried to sign up with your email" notice. Bots are slowed by 5 attempts per hour per IP and a
  honeypot field.
- **Google:** OIDC with PKCE, state and nonce. We take only email, name and `email_verified`. A new email
  goes straight to onboarding. An email that already has a password is **never merged automatically**: the
  user signs in with the password and links Google in Settings. External identities are kept in their own
  table (provider, subject, linked at). The Google email allow-list (ADR-0018) is removed.

### 5. Onboarding (one question per screen, "Step n/7", Back/Continue, every step saved at once)
Other pages stay closed until the required steps are done, and a user who leaves resumes at the same step.
1. Name, surname and interface language. Prefilled from Google.
2. Account type: **company** or **individual** (personal purchases). An individual gets a personal
   workspace, which is a tenant of type `individual`.
3. a. **Company:** ID code (9 digits, or 11 for an individual entrepreneur), name, legal form, legal
   address, the person's role in the company (director, owner, finance, procurement, other: a job title,
   not a permission), industry (offers templates), size (1–10, 11–50, 51–200, 200+, offers a plan), and the
   tick "I am an authorised representative". Until the platform admin verifies the company in the public
   registry, its limits are capped at Basic.
   b. **Individual:** date of birth, 18+ required. The personal number is asked only when a payment method is
   bound or a higher limit is requested. It is encrypted and shows only its last 3 digits.
4. **Phone:** +995 only, a 6-digit SMS code (10 min, 3 sends per hour). It belongs to the person, not the
   company, and **a verified number belongs to one account only**. A taken number gets a neutral message.
   The screen says what the number is used for and that it gets no marketing without consent.
5. **Consents:** a table of what we keep, why and for how long. Terms and Privacy are separate mandatory
   ticks, unticked by default. Marketing is optional and unticked. Each consent stores the document version,
   time, IP and device. Withdrawing one is a single button in Settings and is audited. The legal texts ship
   as templates versioned `v0-draft` and must be reviewed by a lawyer before launch.
6. **Authenticator:** a QR code plus the secret as text. Enrolment is done only after a correct code. Then
   10 recovery codes with Download and Copy. The user continues only after ticking "I stored them safely".
7. **Invite the team** (companies only, optional, Skip always visible): email addresses. The link is
   single-use and valid for **7 days**. The invitee goes through sign-up and the authenticator step too.
- **Finish:** a welcome screen with three next steps: create a mandate, add a payment method, set limits.
  Audited.

### 6. One role: every member is a manager (owner's decision, 2026-12-05)
There are no roles inside a company. Each person has **one unique account** (unique email and unique
verified phone, as on Facebook), and everyone who belongs to a company has full rights there: limits, plan,
SMS rules, mandates, payment methods, approvals, kill switch and invitations. A person may belong to several
companies and switches between them. Safety does not come from roles but from:
- step-up (an authenticator code within 5 minutes) for every sensitive action (§7);
- attribution: every action names the member in the company's audit chain;
- a company always keeps at least one member, so the last member cannot leave;
- a member can be removed by another member (step-up, audited, sessions in that company end at once).
The brief's role choice on the invitation screen and ADR-0020 §2 are dropped. The onboarding job title
(director, finance…) is kept as profile information only.

### 7. Sessions, limits, recovery, rights
- Sessions stay as in ADR-0015, plus HSTS. Rate limits: sign-in 5 per 15 min per account and per IP;
  sign-up 5 per hour per IP; email codes 5 per hour; SMS codes 3 per hour.
- Step-up (an authenticator code within 5 minutes) is required to change email, password or phone, bind a
  payment method, raise a limit, change the authenticator, regenerate recovery codes or delete the account.
- **New-device sign-in** sends an email with time, device and city-level location, plus a "this wasn't me"
  link. Location comes from a local IP-to-city database (DB-IP Lite, CC BY 4.0, a file on the server). The
  IP is never sent to an outside service.
- **Password reset:** a 20-minute single-use link. Then the authenticator or a recovery code is still
  required, and all other sessions close.
- **Lost authenticator with recovery codes:** sign in with a code (it is burnt) and enrol a new
  authenticator right away. **Without codes:** a support request. The platform admin verifies identity and
  removes the factor after a 48 h wait. Payments are frozen meanwhile, and the user is notified by email and
  SMS.
- **Rights:** download my data (one file), withdraw marketing consent, delete the account (step-up; personal
  data deleted or anonymised within 30 days; financial records and the Audit Log kept for the legal period,
  unlinked from the person).
- User status: active, frozen, or being deleted.
- **Mail:** a `Mailer` port with a console adapter (development) and SMTP (any provider, configured in
  `.env`). Messages are not sent from demo accounts.

### 8. Not collected
Card numbers (they stay with TBC), ID-document photos, gender, profile photo, contacts.

## Consequences
- The identity part of ADR-0015 is reorganised into `control_plane/identity/` with the same security
  properties. Existing users keep their password hashes and TOTP secrets. The demo owner becomes a normal
  account.
- Order: **B1** = the brief's P0 (sign-up and sign-in, mandatory TOTP, demo with all restrictions, the
  7-step onboarding, consents, phone, sessions and limits, audit). **B2** = memberships (one role),
  `/c/{slug}`, the switcher (ADR-0020). **C** = the brief's P1 (Google without merge, invitations, password
  reset with 2FA, new-device mail, admin verification of companies, data export and deletion).
  **P2:** passkeys, remembered device, automatic registry check.
- New screens: sign-up, email code, second step, recovery code, onboarding (7 steps), password reset,
  Settings → Security (password, authenticator, recovery codes, sessions, Google link) and Settings →
  Privacy (consents, export, delete), and Admin → company verification. All in ka and en, at 390 px, and
  usable by keyboard and screen reader.

## Phase B1 as built (2026-12-05)

- **Migration 0014**: profile fields on `users` (`tenant_id` now nullable until onboarding creates a company),
  `google_sub` (unique), partial unique index on verified phones, company kind/industry/size/verification on
  `tenants`, new tables `memberships`, `one_time_codes` (HMAC-SHA256 with a server key, never the code),
  `consents` (version, time, IP, device), `user_sessions.stage` (`mfa` | `onboarding` | `full`).
  `purge_expired_demos(at)` is a SECURITY DEFINER function: it deletes only demo companies past `expires_at`,
  and the audit trigger lets their rows go only inside it (transaction-local flag + `tenants.is_demo`).
- **Code**: `control_plane/identity/` — `domain.py` (rules, no I/O), `ports.py` (Protocols), `use_cases/`
  (registration, signin, onboarding, demo), `infrastructure/` (PostgreSQL store, Argon2id/pyotp/Fernet
  adapters, console/SMTP senders called only after commit, FastAPI routes), `cleanup.py` (hourly purge).
- **Sessions**: `require_operator` accepts only `full` sessions; `mfa` sessions reach only `/auth/login/mfa`,
  `onboarding` sessions only `/onboarding/*`. Existing accounts were not exempted: they complete onboarding
  (incl. the authenticator) at their next sign-in.
- **Demo**: 999999 is accepted only when `DEMO_MODE`, the account's demo flag and test payments (mock, or a
  `test-api.` TBC host) all hold; the server refuses to start with `DEMO_MODE=true` and live payments. The
  shared `TEST_LOGIN_CODE` (ADR-0018 §3) is removed. A demo step-up also takes 999999; the old "no factor in
  demo mode passes step-up" exception is gone.
- **Google**: linked by OIDC `sub`; an email that already has a password account is refused
  (`google=link_required`) instead of merged. `GOOGLE_ALLOWED_EMAILS` empty = open sign-up, set = closed pilot.
- **Not yet** (phase C): team invitations (step 7 can only be skipped), linking Google in Settings, replacing
  the authenticator after a recovery-code sign-in (the page sends the person to Account), new-device email,
  password reset requiring TOTP, admin verification, export/deletion, support-based 2FA removal, SMS gateway.
- **Legal texts**: `web/public/legal/{terms,privacy}-{ka,en}.html` are marked `v0-draft`; a lawyer must review them.
- **Mail in development (2026-12-05):** `docker compose` runs Mailpit (`localhost:8025`, bound to 127.0.0.1) and the
  control plane mails there unless `SMTP_HOST` is set in `.env`. Plain SMTP only to a local mailbox (`mailpit`,
  `localhost`, `127.0.0.1`); any other host requires STARTTLS with a verified certificate. In demo mode SMS texts
  are also copied to the local mailbox (no SMS gateway yet). The password-reset link now goes through the same
  sender (after commit) instead of the log. Fonts are self-hosted (`@fontsource-variable/*`), Google Fonts removed,
  CSP `font-src 'self'`.
- **Test code on sign-up (2026-12-05, user request):** on a test installation (`DEMO_MODE=true` and payments not
  live: mock or `test-api.` TBC) the code in `platform_settings.test_code` (`999999` from migration 0015; change
  it with SQL, empty = off) is accepted in place of the emailed and the SMS code, so testers
  can register without a mailbox or phone. A real code still works. Never on a live installation: the server
  refuses to start with demo mode and live payments, and the check needs both flags.
