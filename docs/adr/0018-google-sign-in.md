# ADR-0018: Sign in with Google + a code step (test code in demo)

Status: accepted (2026-12-05) · Extends ADR-0015

## Context
The owner asked to sign in with their Gmail, with no registration form, followed by an authenticator code.
ADR-0015 §8 keeps one tenant per deployment and forbids self-registration. Multi-business accounts are
planned as a separate ADR. Until that lands, Google sign-in cannot open the door to any Gmail.

## Decision
1. **OIDC authorization-code flow with PKCE (S256), fully server side.** Implemented in
   `control_plane/auth/google.py` and routes `GET /auth/google/start` and `GET /auth/google/callback`.
   - `state`, `nonce` and the PKCE verifier live in a 10-minute HttpOnly `SameSite=Lax` cookie (`tzx_oidc`).
   - The code is exchanged server-to-server, using async httpx with a timeout and no DB transaction open.
   - The ID token claims are accepted only after checking `iss`, `aud`, `exp`, `nonce` and `email_verified`
     (OIDC Core §3.1.3.7; a token received directly from the token endpoint over TLS needs no signature check).
   - Anything missing or wrong is refused (fail closed).
2. **Who may enter is data, not code.** The allowed emails are `OWNER_EMAIL` plus `GOOGLE_ALLOWED_EMAILS`
   (comma-separated, case-insensitive). Any other Google account is refused with a polite message and is
   audited as `auth.google_refused`, recording only the email's domain. An invited email that has no account
   yet gets a `member` account in the owner's tenant (`auth.invited_joined`). It is never an owner.
3. **The code step.** After Google or the password, a session stays `mfa_pending` until a code is entered,
   whenever one of these is true:
   - the user has TOTP turned on;
   - `TEST_LOGIN_CODE` is set **and** `DEMO_MODE=true`. In that case the shared code (for example `1111`)
     is accepted for everyone, as the owner asked for testing.

   Outside demo mode the test code is ignored by code: `service.test_code()` returns `""`. Production
   therefore requires the real authenticator code (TOTP, ADR-0015).
4. **Demo without keys.** With no `GOOGLE_CLIENT_ID` and `DEMO_MODE=true`, a simulated Google in MockTBC
   (`mock_tbc/google.py`) speaks the same contract: an account chooser, a single-use code, PKCE checks and
   an ID token. Outside demo mode and with no keys, the Google button is hidden.

5. **The login page offers two doors:** "Enter the demo" (no sign-up, demo mode only) and "Continue with
   Google". The email and password form appears only when Google sign-in is off, so access never
   locks out. The password API (ADR-0015) stays as it is, for step-up and for a deployment without Google.

## Consequences
- One code path serves both the simulated and the real Google. Tests drive the full flow, including the
  allowlist, a forged state and the test code being ignored outside demo mode.
- When multi-business arrives (next ADR), point 2 changes: any verified Gmail may enter and create its first
  business.

## Getting real Google keys (owner's steps)
1. Open https://console.cloud.google.com, then **Select a project → New project** (name: TrustZenix).
2. Go to **APIs & Services → OAuth consent screen**. Choose **External** and fill in the app name, support
   email and developer email. On **Scopes**, add `openid`, `email` and `profile`. While in *Testing*, add
   your own Gmail under **Test users**.
3. Go to **APIs & Services → Credentials → Create credentials → OAuth client ID** and choose type
   **Web application**.
   - Authorised JavaScript origins: `http://localhost:4200`
   - Authorised redirect URIs: `http://localhost:4200/api/auth/google/callback`
   - In production, add the real `https://…` domain the same way.
4. Copy the **Client ID** and **Client secret** into `.env` (never into chat, code or git):
   `GOOGLE_CLIENT_ID=…`, `GOOGLE_CLIENT_SECRET=…`, and optionally `GOOGLE_ALLOWED_EMAILS=a@gmail.com,b@gmail.com`.
5. Run `docker compose up -d control-plane`. The login button now opens the real Google.
