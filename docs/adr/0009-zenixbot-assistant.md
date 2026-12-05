# ADR-0009: ZenixBot — read-only product assistant

Status: accepted (2026-12-03, requested by the product owner; not in spec.md)

## Context
The owner asked for a built-in chatbot (bottom-right) that answers questions about the product, the
docs and the live data. The spec's agent rules (§10.1) must not be weakened by a second LLM surface.

## Decision
- `POST /assistant/ask` (Operator session, Pydantic `AskIn`: ≤ 500 chars, extra fields rejected,
  slowapi 20/minute). Code: `control_plane/assistant/`.
- **Read-only by construction:** no tools at all, no writes, no audit entries needed. It can never pay,
  approve, sign or change settings; action requests get a pointer to the right page.
- **Whitelisted facts** (`assistant/facts.py`): budget, kill switch, mandate limits/categories/version/card
  mask, pending approval count, last 5 run statuses. Never secrets, `rec_id`, keys, prompts or shop text
  (shop text would bypass the quarantine).
- **Knowledge is data** (`assistant/knowledge.json`, ka + en, with spec/ADR source ids and a route).
- **Two modes:** `knowledge` (deterministic retrieval, default and fallback) and `ai` when
  `LLM_PROVIDER=anthropic` — the same model setting, no tools, its own daily cap
  `ASSISTANT_DAILY_SPEND_CAP_USD`. Any LLM failure falls back to `knowledge` (never invents data).
- Facts are read in a session that is closed before the LLM call.
- Every answer carries its sources; the UI links them.

## Consequences
Telegram (planned) moves to ADR-0010. Later: conversation memory per session, docs search over spec
sections, streaming.
