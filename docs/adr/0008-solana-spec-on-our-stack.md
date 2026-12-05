# ADR-0008 · Solana rail spec mapped onto the existing stack

**Status:** accepted (2026-12-03) · **Spec:** `docs/spec-solana.en.md` §2, §5, §6.

The Solana spec was written against a generic layout. Its rules (fail closed, rail chosen by code, keys only
in the vault, devnet guard, verify from balance deltas) are kept exactly; only the stack mapping differs:

| Spec says | We use | Why |
|---|---|---|
| Python 3.12 | Python 3.11 | ADR-0003; solana-py and solders support 3.11 |
| `trustzenix/rails/...` | `control_plane/rails/...` | existing package; same module split (router, solana/provider, tx, client, verify, vault, guard, reconciler) |
| HTMX + `static/wallet-link.js` | Angular service + Wallet Standard, bundled and served from our host | ADR-0001; still no CDN, CSP `script-src 'self'` |
| HTMX `X-CSRF-Token` | the same header from the Angular interceptor, synchronizer token stored in the server-side session | one CSRF scheme for the whole app |
| migration `0007_solana_rail` | next free Alembic revision | numbering continues from our history |
| `uv lock` with hashes | `pip-compile --generate-hashes`, resolved in `python:3.11-slim` | same guarantee, existing toolchain |
| `config/merchants.yaml` | the `merchants` registry table, seeded from `merchants/<name>/` data | single registry already used by Policy check `merchant_allowed` |

Order of work (spec §1.2: the rail starts only after the core is complete): finish main-spec P1
(US-15 → US-13 → US-14) → accounts (Solana spec §3, shared by both rails) → Solana rail → P2.
