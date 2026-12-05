# ADR-0001 · Angular instead of Jinja2 + HTMX for the UI

**Status:** accepted (2026-12-02) · **Spec:** §13 proposed FastAPI + Jinja2 + HTMX + Tailwind.

## Decision
The UI is a standalone Angular 22 app (`web/`, zoneless, signals, lazy routes) styled with Tailwind v4,
served by nginx, which also proxies `/api/*` to the Control Plane.

## Why
- The product is presented on a phone and a laptop; a SPA gives smoother live updates (approval timer,
  agent timeline, Attack Lab) and finer control over the mockup design.
- Strict TypeScript templates catch UI/API contract errors at build time.
- The UI still "calls only the public API" (§13) — it has no server-side access at all.

## Consequences
- A second toolchain (Node 22) — isolated in `web/` and its own Docker stage.
- Same-origin proxy ⇒ no CORS in production, HttpOnly session cookie, CSRF header (`X-Requested-With`).
- i18n keeps the spec's rule: all text in `web/src/locales/{ka,en}.json`; CI fails if keys differ
  (`npm run i18n:check`).
