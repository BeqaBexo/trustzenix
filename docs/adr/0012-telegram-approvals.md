# ADR-0012 · Telegram approvals: Bot API over httpx, an outbox, signed buttons

**Status:** accepted (2026-12-04) · **Spec:** US-15, §13.1 ("telegram — python-telegram-bot inline buttons;
callback_data = approval_id + HMAC; only Nino's chat_id"), §13.3 (one Notifier, every send recorded).

**Context.** The spec names `python-telegram-bot`. We need four Bot API calls (`sendMessage`,
`editMessageText`, `answerCallbackQuery`, `getUpdates`). The library brings its own event loop runner,
job queue and HTTP stack next to ours, and its handlers would run inside our request path. Two rules of this
project also apply: no DB transaction is held open while calling an external service, and every significant
action is audited in the same transaction as the action.

**Decision.**
1. **httpx, no library.** `control_plane/notify/telegram.py` is a thin async client (timeouts, injectable
   transport for tests). The token sits in the URL path, so the `httpx` logger is held at WARNING.
2. **Outbox.** The Notifier only *inserts* a `notifications` row (`channel=telegram`, `status=queued`,
   `payload_json`) in the caller's transaction. A worker claims due rows with a 60 s lease
   (`FOR UPDATE SKIP LOCKED`, `next_attempt_at`), commits, sends outside any transaction, then records `sent`
   with the Telegram `message_id`. A crash mid-send → the lease runs out → resent (at-least-once).
   5 failed attempts → `failed`. An approval message whose approval is no longer pending is `cancelled`.
3. **getUpdates long-poll**, not a webhook: no public HTTPS endpoint is needed (local demo, test env).
   The update offset is stored in `telegram_state`, advanced after each update is handled.
4. **Signed buttons.** `callback_data = kind|approval_id|mac`, `mac` = first 12 bytes (base64url) of
   HMAC-SHA256 over `kind|approval_id`, keyed by a key derived from the bot token. Fits Telegram's 64 bytes.
5. **Only the owner.** A callback or message from any user id other than `TELEGRAM_OWNER_CHAT_ID` changes
   nothing and is audited (`telegram.foreign_user`); a bad mac is audited (`telegram.bad_signature`).
6. **Risk ≥ 60 gets no Approve button.** Those approvals need step-up (§13.3), which Telegram cannot give;
   the message says "open in the app" and offers only Reject. The server re-checks this on every press
   (a forged or old button cannot bypass it), and refuses Telegram approval when an SMS step-up OTP exists.
7. **One approval, one decision.** `_load_pending` locks the approval row (`SELECT … FOR UPDATE`), so web,
   SMS link and Telegram presses race safely; the loser gets "already decided". Approve runs the same code as
   the web route: sign `cart_hash`, commit, then `pay_after_approval` (policy re-check) outside the
   transaction. The audit payload records `channel: telegram`.
8. **Entitlements are data.** Telegram is used only when the bot is configured, the plan lists `telegram` in
   `approval_channels`, and the user ticked it for that event (Settings → Notifications). Quiet hours send
   silently (`disable_notification`) instead of dropping — except approvals, which are never created at night.
9. Text carries categories and registry names only (never merchant-written titles), no card data or IBANs.

**Consequences.** No new dependency; delivery survives restarts; a stolen screenshot of a button is useless
outside the owner's account. Long-poll means one API instance per bot token (fine for the hackathon; switch
to `setWebhook` + secret token header behind HTTPS in production).
Code: `control_plane/notify/telegram.py`, `control_plane/notify/telegram_worker.py`; migration `0006`;
tests: `tests/test_telegram.py`.
