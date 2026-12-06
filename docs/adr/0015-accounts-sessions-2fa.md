# ADR-0015 · Accounts: Argon2id, TOTP, server-side sessions, step-up

**Status:** accepted (2026-12-04) · **Spec:** `spec-solana.en.md` §3.1–3.4 (applies to the whole product),
OWASP ASVS 5.0 V6–V7, NIST SP 800-63B. Supersedes the ACCESS_CODE-only login of ADR-0007 §3.

**Decision.**
1. **Users** (`users`): email (unique, case-folded), Argon2id hash (`argon2-cffi`, RFC 9106 low-memory profile,
   rehash on login when parameters change), 12–128 characters, no composition rules, the 10,000 most common
   passwords rejected from a local list (SecLists, MIT; no network call). Errors are uniform
   ("email or password is incorrect"); unknown emails still run a dummy hash (no timing oracle).
2. **Brute force:** 5 failures per 15 minutes per account *and* per IP → locked for 15 min × 2ⁿ (capped at
   24 h); counters in `auth_throttle`; every failure is audited, the lockout raises an `attack_blocked`
   notification. A correct password during a lock is still refused.
3. **TOTP** (`pyotp`, RFC 6238, 30 s, ±1 step): enrolment shows a QR (SVG from `segno`, server-rendered, no
   third-party JS) and is confirmed with a code; the secret is Fernet-encrypted (vault key); a used time-step
   cannot be replayed. 10 recovery codes, Argon2id-hashed, single use, shown once. Passkeys (WebAuthn) stay P2.
4. **Sessions** (`user_sessions`): 256-bit random id, only its SHA-256 stored; cookie `__Host-tzx_session`
   (`HttpOnly; Secure; SameSite=Lax; Path=/`) when served over HTTPS, `tzx_session` without `Secure` on plain
   `http://localhost` (browsers drop `Secure` cookies there). 30 min idle, 12 h absolute; id rotated on login
   and on step-up; list of devices and "sign out everywhere"; a password reset revokes all sessions.
   Login with 2FA is two-step: the password creates an `mfa_pending` session that can do nothing but
   `/auth/login/mfa`.
5. **CSRF:** synchronizer token per session, sent as `X-CSRF-Token` on every unsafe request (returned by
   `GET /auth/me`, kept in memory, never in storage).
6. **Step-up** = TOTP (or, without 2FA, the password) within the last 5 minutes (`stepup_at`), required for:
   raising a mandate limit, removing a notification channel, changing the password, disabling 2FA, revoking
   sessions. The API answers `403 step_up_required`; the UI asks for the code and retries the request once.
7. **Mandatory 2FA** before linking a payment method (activating a mandate binds the card) — enforced when
   `DEMO_MODE=false`. In demo mode the UI shows a "2FA is off" warning instead, so the hackathon flow works.
8. **Password reset:** single-use token, SHA-256 stored, TTL 20 min, delivered by a `console` mailer (logs the
   link; dev only) until an email provider is configured; the answer is the same whether the email exists.
   **No self-registration:** one tenant per deployment, so a stranger must never be able to join the owner's
   business. The owner account is created by the seed (`OWNER_EMAIL`, optional `OWNER_PASSWORD`); invited
   users with email verification (same token table, `verify_email`) come with roles (Business plan, P2).
9. **Demo entry:** with `DEMO_MODE=true` a "continue as the demo owner" button opens an owner session
   (behind `ACCESS_CODE` when one is set), audited as `auth.demo_login`. It does not exist in production.
   Scripts keep the `Authorization: Bearer OPERATOR_TOKEN` path.
10. Audit: sign-in, failure, lockout, 2FA on/off, recovery code use, step-up, password change/reset,
    sessions revoked — all in the hash chain.

**Consequences.** No passwords or tokens in the browser's JS; a stolen password alone is not enough once 2FA
is on; sensitive changes need a fresh second factor. Code: `control_plane/auth/`, `control_plane/api/auth.py`,
`control_plane/security.py`; migration `0009`; tests: `tests/test_auth.py`.

**Amendment (2026-12-06): closing the browser signs out.** The session cookie has no `Max-Age`/`Expires`, so
the browser drops it when it closes, as on bank sites. Opening the site again shows the sign-in page. The
server limits are unchanged: 30 min idle, 12 h absolute. A browser set to "continue where you left off" may
keep session cookies; the 30-minute idle limit still ends the session on the server.
