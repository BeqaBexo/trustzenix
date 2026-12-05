"""Telegram worker (ADR-0012): sends the outbox and handles button presses from getUpdates.

No DB transaction is open while Telegram is called. A press only ever decides through the same approval code
as the web route; anything unknown, foreign or unsigned changes nothing (fail closed) and is audited.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlmodel import col, select

from control_plane import clock, db, jobs, tenancy
from control_plane.approvals import service as approvals
from control_plane.audit import chain
from control_plane.context import AppContext
from control_plane.errors import AppError
from control_plane.models import Approval, Notification, TelegramState
from control_plane.notify.notifier import tg_text
from control_plane.notify.telegram import (
    Button,
    TelegramClient,
    TelegramError,
    sign_callback,
    verify_callback,
)
from control_plane.purchase import pay_after_approval

log = logging.getLogger("telegram")
OUTBOX_INTERVAL_S = 2
LEASE_S = 60
MAX_ATTEMPTS = 5
BATCH = 20
POLL_TIMEOUT_S = 25


@dataclass(frozen=True)
class Outgoing:
    id: int
    approval_id: str | None
    payload: dict[str, Any]
    attempts: int


# ── outbox ─────────────────────────────────────────────────────────────────────────────────────────────
async def _claim_due() -> list[Outgoing]:
    """Lease due rows for LEASE_S (SKIP LOCKED: several workers never take the same row)."""
    async with db.session_scope() as s:
        rows = (
            await s.exec(
                select(Notification)
                .where(
                    Notification.channel == "telegram",
                    Notification.status == "queued",
                    col(Notification.next_attempt_at) <= clock.now(),
                )
                .order_by(col(Notification.id))
                .limit(BATCH)
                .with_for_update(skip_locked=True)
            )
        ).all()
        claimed = []
        for row in rows:
            row.attempts += 1
            row.next_attempt_at = clock.now() + timedelta(seconds=LEASE_S)
            assert row.id is not None
            claimed.append(Outgoing(row.id, row.approval_id, dict(row.payload_json or {}), row.attempts))
        return claimed


async def _approval_still_pending(approval_id: str) -> bool:
    async with db.session_scope() as s:
        approval = await s.get(Approval, approval_id)
        return bool(approval and approval.status == "pending" and clock.now() < approval.expires_at)


def _buttons(ctx: AppContext, item: Outgoing) -> list[Button] | None:
    if not item.approval_id:
        return None
    token, lang = ctx.settings.telegram_bot_token.get_secret_value(), item.payload.get("lang", "en")
    buttons = [Button(tg_text(lang, "btn_reject"), sign_callback(token, "r", item.approval_id))]
    if item.payload.get("approve_button"):
        buttons.insert(0, Button(tg_text(lang, "btn_approve"), sign_callback(token, "a", item.approval_id)))
    return buttons


async def _finish(item: Outgoing, **fields: Any) -> None:
    async with db.session_scope() as s:
        row = await s.get(Notification, item.id)
        assert row is not None
        for name, value in fields.items():
            setattr(row, name, value)
        if fields.get("status") == "failed":
            await chain.append(s, "system", "notify.failed", {"channel": "telegram", "event": row.event})


async def deliver(ctx: AppContext, client: TelegramClient, item: Outgoing) -> None:
    if item.approval_id and not await _approval_still_pending(item.approval_id):
        await _finish(item, status="cancelled")  # never send live buttons for a decided approval
        return
    try:
        message_id = await client.send_message(
            ctx.settings.telegram_owner_chat_id,
            str(item.payload.get("text", "")),
            buttons=_buttons(ctx, item),
            silent=bool(item.payload.get("silent")),
        )
    except TelegramError as exc:
        retry_at = clock.now() + timedelta(seconds=min(LEASE_S, 2**item.attempts))
        status = "failed" if item.attempts >= MAX_ATTEMPTS else "queued"
        await _finish(item, status=status, last_error=str(exc)[:300], next_attempt_at=retry_at)
        return
    await _finish(item, status="sent", provider_msg_id=str(message_id), sent_at=clock.now())


async def flush_outbox(ctx: AppContext, client: TelegramClient) -> int:
    claimed = await _claim_due()
    for item in claimed:
        await deliver(ctx, client, item)
    return len(claimed)


# ── updates (button presses, /start) ───────────────────────────────────────────────────────────────────
async def _audit(actor: str, event: str, payload: dict[str, Any]) -> None:
    async with db.session_scope() as s:
        await chain.append(s, actor, event, payload)


def _error_key(exc: AppError) -> tuple[str, dict[str, Any]]:
    if exc.code == "approval_expired":
        return "expired", {}
    if exc.code == "approval_not_pending":
        return "already", {"status": exc.detail.removeprefix("approval is ")}
    return "failed", {}


async def _approve(ctx: AppContext, approval_id: str) -> tuple[str, dict[str, Any]]:
    async with db.session_scope() as s:
        approval = await s.get(Approval, approval_id, with_for_update=True)
        if approval is None:
            return "not_allowed", {}
        if approval.status == "pending" and (
            await approvals.needs_step_up(s, approval) or await approvals.otp_link(s, approval_id)
        ):  # re-checked server-side: an old or forged button cannot skip step-up
            await chain.append(
                s, "policy", "approval.step_up_required", {"approval_id": approval_id, "channel": "telegram"}
            )
            return "step_up_needed", {}
        cart_id = (await approvals.approve(ctx, s, approval_id, channel="telegram")).cart_id
    payment = await pay_after_approval(ctx, cart_id)  # policy re-check, outside the transaction
    return ("payment_blocked", {}) if payment.get("status") == "blocked" else ("approved", {})


async def _reject(approval_id: str) -> tuple[str, dict[str, Any]]:
    async with db.session_scope() as s:
        await approvals.reject(s, approval_id, "rejected_in_telegram", channel="telegram")
    return "rejected", {}


async def decide(ctx: AppContext, kind: str, approval_id: str) -> tuple[str, dict[str, Any]]:
    tenant_id = await db.resolve_tenant("approval", approval_id)  # the button carries no company
    if tenant_id is None:
        return "not_allowed", {}
    with tenancy.use(tenant_id):
        try:
            return await (_approve(ctx, approval_id) if kind == "a" else _reject(approval_id))
        except AppError as exc:
            return _error_key(exc)


def _is_owner(ctx: AppContext, user: dict[str, Any] | None) -> bool:
    return bool(user) and str(user.get("id")) == ctx.settings.telegram_owner_chat_id  # type: ignore[union-attr]


async def handle_callback(ctx: AppContext, client: TelegramClient, cq: dict[str, Any]) -> None:
    lang = ctx.settings.default_lang
    if not _is_owner(ctx, cq.get("from")):
        await _audit("firewall", "telegram.foreign_user", {"kind": "callback"})
        await client.answer_callback(cq["id"], tg_text(lang, "not_allowed"))
        return
    parsed = verify_callback(ctx.settings.telegram_bot_token.get_secret_value(), str(cq.get("data", "")))
    if parsed is None:
        await _audit("firewall", "telegram.bad_signature", {})
        await client.answer_callback(cq["id"], tg_text(lang, "not_allowed"))
        return
    key, values = await decide(ctx, *parsed)
    result = tg_text(lang, key, **values)
    await client.answer_callback(cq["id"], result)
    message = cq.get("message") or {}
    if key != "step_up_needed" and message.get("message_id"):
        original = str(message.get("text", ""))
        await client.edit_message(
            str(message["chat"]["id"]), int(message["message_id"]), f"{original}\n\n{result}"
        )


async def handle_message(ctx: AppContext, client: TelegramClient, message: dict[str, Any]) -> None:
    if not str(message.get("text", "")).startswith("/start"):
        return
    if not _is_owner(ctx, message.get("from")):
        log.info(
            "telegram /start from chat %s — set TELEGRAM_OWNER_CHAT_ID to allow it", message["chat"]["id"]
        )
        await _audit("firewall", "telegram.foreign_user", {"kind": "start"})
        return
    await client.send_message(str(message["chat"]["id"]), tg_text(ctx.settings.default_lang, "start"))


async def handle_update(ctx: AppContext, client: TelegramClient, update: dict[str, Any]) -> None:
    if "callback_query" in update:
        await handle_callback(ctx, client, update["callback_query"])
    elif "message" in update:
        await handle_message(ctx, client, update["message"])


async def _save_offset(offset: int) -> None:
    async with db.session_scope() as s:
        state = await s.get(TelegramState, 1)
        if state is None:
            s.add(TelegramState(id=1, update_offset=offset))
        else:
            state.update_offset = max(state.update_offset, offset)


async def poll_once(ctx: AppContext, client: TelegramClient, timeout_s: int = POLL_TIMEOUT_S) -> int:
    async with db.session_scope() as s:
        state = await s.get(TelegramState, 1)
        offset = state.update_offset if state else 0
    updates = await client.get_updates(offset, timeout_s)
    for update in updates:
        try:
            await handle_update(ctx, client, update)
        except Exception:  # one bad update never blocks the queue; nothing is approved on failure
            log.exception("telegram update %s failed", update.get("update_id"))
        await _save_offset(int(update["update_id"]) + 1)
    return len(updates)


# ── loops ──────────────────────────────────────────────────────────────────────────────────────────────
async def _outbox_forever(ctx: AppContext, client: TelegramClient) -> None:
    while True:
        try:
            await jobs.each_tenant(lambda: flush_outbox(ctx, client), "telegram_outbox")
        except Exception:
            log.exception("telegram outbox pass failed")
        await asyncio.sleep(OUTBOX_INTERVAL_S)


async def _updates_forever(ctx: AppContext, client: TelegramClient) -> None:
    while True:
        try:
            await poll_once(ctx, client)
        except TelegramError as exc:
            log.warning("telegram getUpdates: %s", exc)
            await asyncio.sleep(5)
        except Exception:
            log.exception("telegram poll failed")
            await asyncio.sleep(5)


def start(ctx: AppContext) -> list[asyncio.Task]:
    """Both loops, only when the bot is configured (token + owner chat id)."""
    if not (ctx.notifier and ctx.notifier.telegram_configured()):
        return []
    client = TelegramClient(
        ctx.settings.telegram_bot_token.get_secret_value(), timeout_s=ctx.settings.telegram_timeout_s
    )
    return [
        asyncio.create_task(_outbox_forever(ctx, client)),
        asyncio.create_task(_updates_forever(ctx, client)),
    ]
