# ADR-0007 · Account page: business, card, plan and session as data

**Status:** accepted (2026-12-03) · **Spec:** §4.3 (one demo business, no registration/roles), §6.5 (card is
bound on mandate activation), §13.3 (plans table), §14.3 (ACCESS_CODE login). Adds a screen to the six in §13.

**Context.** The sidebar showed the business, card and plan as fixed text ("Pro" was hard-coded), and phones
had no way to reach settings or log out. Owners expect an account area: change card, plan, log out.

**Decision.**
1. `GET /account` (operator-only) returns business (ka + en, `tenants.business_ka`, migration 0004), plan
   entitlements from `plans`, the bound card (mask, provider, valid until, mandate version) and whether an
   access code is required. The saved-card token (`rec_id`) never leaves the server.
2. **Change card = sign a new mandate version.** The card belongs to the signed mandate (§6.5); editing card
   data outside that flow would break the mandate ⇄ card binding. The page explains this and links to Mandate.
3. **No password form yet.** Until accounts exist there are no stored passwords: access is the ACCESS_CODE
   plus an HttpOnly session, and money still needs the cart signature; a fake password form would be
   security theatre. *Superseded in part (2026-12-03):* the Solana spec §3 (`docs/spec-solana.en.md`) adds
   real accounts for the whole product (Argon2id passwords, TOTP/passkey, server-side sessions, step-up,
   `/settings/security`). This page then gains password, 2FA and session management, and "change card"
   additionally requires step-up.
4. **Log out** is shown when an access code is required (in the local demo the session is automatic).
5. Sidebar card links to `/account`; the phone top bar gets an account button (replaces the logo tile).

**Consequences.** Nothing on the account surface is hard-coded; plan changes are a data change in `plans` /
`tenants.plan_id`. Tests: `tests/test_account.py`.
