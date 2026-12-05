"""Kill switch, notification settings, health and demo reset (spec §8, §13.3, US-11)."""

from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import timedelta

import httpx
from fastapi import APIRouter
from sqlalchemy import text

from control_plane import clock, db, tenancy
from control_plane.api.schemas import KillSwitchIn, NotificationSettings, OtpIn, PhoneIn
from control_plane.api.views import kill_switch_view
from control_plane.audit import chain
from control_plane.context import get_context
from control_plane.errors import AppError
from control_plane.guard import service as guard
from control_plane.mandates import service as mandates
from control_plane.models import KillSwitch, NotificationPrefs, Plan, Tenant
from control_plane.notify import rules, templates
from control_plane.notify.notifier import mask_chat, mask_phone
from control_plane.payments.service import revoke_everything
from control_plane.security import CurrentPrincipal, Operator, Principal

log = logging.getLogger("notify")
router = APIRouter(tags=["system"])


@router.get("/kill-switch", dependencies=[Operator])
async def get_kill_switch() -> dict:
    async with db.session_scope() as s:
        return await kill_switch_view(s)


@router.post("/kill-switch", dependencies=[Operator])
async def set_kill_switch(body: KillSwitchIn) -> dict:
    """US-11: one button stops the agent, revokes tokens, releases holds and deletes the saved card."""
    ctx = get_context()
    async with db.session_scope() as s:
        ks = await s.get(KillSwitch, tenancy.require())
        if ks is None:
            ks = KillSwitch()
            s.add(ks)
        effects: dict = {}
        if body.engaged and not ks.engaged:
            ks.engaged, ks.engaged_by, ks.engaged_at, ks.reason = (
                True,
                "owner",
                clock.now(),
                body.reason or "manual",
            )
            effects = await revoke_everything(
                ctx, s, actor="human", reason="kill_switch", delete_card_of=await mandates.active(s)
            )
            effects["agent_purchases_stopped"] = await guard.stop_agent(s)
            if ctx.notifier:
                text = await templates.message(s, "kill_switch", "TrustZenix: agent stopped")
                await ctx.notifier.notify(s, "kill_switch", text)
        elif not body.engaged and ks.engaged:
            ks.engaged, ks.reason = False, body.reason or "released"
        await chain.append(s, "human", "kill_switch.set", {"engaged": ks.engaged, "reason": ks.reason})
        view = await kill_switch_view(s) | {"effects": effects}
    if effects.get("agent_purchases_stopped"):
        await guard.release_holds(ctx)  # the bank is called only after the transaction has committed
    return view


@router.get("/settings/notifications", dependencies=[Operator])
async def get_notifications() -> dict:
    async with db.session_scope() as s:
        prefs = await s.get(NotificationPrefs, tenancy.require())
        tenant = await s.get(Tenant, tenancy.require())
        plan = await s.get(Plan, tenant.plan_id) if tenant else None
        return {
            "phone": mask_phone(prefs.phone) if prefs and prefs.phone else None,
            "phone_verified": bool(prefs and prefs.phone_verified),
            "quiet_hours": prefs.quiet_hours_json if prefs else {},
            "events": rules.legacy_events(await rules.effective(s)),
            "plan": {"id": plan.id, "limits": plan.limits_json} if plan else None,
            "sms_enabled": get_context().settings.sms_enabled,
            "telegram": _telegram_status(),
        }


def _telegram_status() -> dict:
    ctx = get_context()
    configured = bool(ctx.notifier and ctx.notifier.telegram_configured())
    return {
        "configured": configured,
        "chat": mask_chat(ctx.settings.telegram_owner_chat_id) if configured else None,
    }


@router.put("/settings/notifications")
async def put_notifications(body: NotificationSettings, who: Principal = CurrentPrincipal) -> dict:
    """The older screen's shape (event → channels); each listed event becomes a rule (notify/rules.py)."""
    async with db.session_scope() as s:
        prefs = await s.get(NotificationPrefs, tenancy.require())
        if prefs is None:
            raise AppError(409, "not_seeded", "run make seed first")
        current = await rules.effective(s)
        for event, chosen in body.events.items():
            if event in current:
                outside = [c for c in chosen if c != "web"]
                await rules.save(
                    s,
                    event,
                    who,
                    enabled=bool(chosen),
                    channels=outside,
                    min_amount_minor=current[event]["min_amount_minor"],
                )
        prefs.quiet_hours_json = body.quiet_hours or prefs.quiet_hours_json
    return await get_notifications()


@router.post("/settings/notifications/phone", dependencies=[Operator])
async def start_phone_verification(body: PhoneIn) -> dict:
    """OTP before saving a number (§13.3). The console provider prints the code to the server log."""
    code = f"{secrets.randbelow(10000):04d}"
    async with db.session_scope() as s:
        prefs = await s.get(NotificationPrefs, tenancy.require())
        if prefs is None:
            raise AppError(409, "not_seeded", "run make seed first")
        prefs.pending_phone, prefs.pending_otp_sha256 = body.phone, hashlib.sha256(code.encode()).hexdigest()
        prefs.otp_expires_at = clock.now() + timedelta(minutes=5)
    log.info("[SMS console → %s] TrustZenix code: %s", mask_phone(body.phone), code)
    return {"sent": True, "to": mask_phone(body.phone)}


@router.post("/settings/notifications/verify", dependencies=[Operator])
async def verify_phone(body: OtpIn) -> dict:
    async with db.session_scope() as s:
        prefs = await s.get(NotificationPrefs, tenancy.require())
        valid = bool(
            prefs
            and prefs.pending_otp_sha256
            and prefs.otp_expires_at
            and clock.now() < prefs.otp_expires_at
            and secrets.compare_digest(
                prefs.pending_otp_sha256, hashlib.sha256(body.code.encode()).hexdigest()
            )
        )
        if not valid or prefs is None:
            raise AppError(422, "bad_otp", "wrong or expired code")
        prefs.phone, prefs.phone_verified, prefs.pending_otp_sha256 = prefs.pending_phone, True, None
    return {"verified": True}


@router.get("/healthz")
async def healthz() -> dict:
    ctx = get_context()
    status: dict = {
        "mode": {
            "demo": ctx.settings.demo_mode,
            "payment_provider": ctx.settings.payment_provider,
            "llm_provider": ctx.settings.llm_provider,
            "tbc_agent_mode": ctx.settings.tbc_agent_mode,
        }
    }
    try:
        async with db.session_scope() as s:
            await s.execute(text("SELECT 1"))
        status["db"] = "ok"
    except Exception:
        status["db"] = "down"
    mcp: dict[str, str] = {}
    for merchant_id in ctx.merchants.known():
        try:
            await ctx.merchants.call(merchant_id, "search_products", {"query": "__healthcheck__"})
            mcp[merchant_id] = "ok"
        except Exception:
            mcp[merchant_id] = "down"
    status["mcp_servers"] = mcp
    status["tbc"] = await _bank_health(
        ctx.settings.payment_provider, ctx.settings.mock_tbc_url, ctx.settings.tbc_base_url
    )
    status["status"] = "ok" if status["db"] == "ok" else "degraded"
    return status


async def _bank_health(provider: str, mock_url: str, tbc_url: str) -> str:
    url = f"{mock_url}/healthz" if provider == "mock" else tbc_url
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            r = await client.get(url)
        return "ok" if r.status_code < 500 else "down"
    except httpx.HTTPError:
        return "down"


@router.post("/demo/reset", dependencies=[Operator])
async def demo_reset() -> dict:
    ctx = get_context()
    if not ctx.settings.demo_mode:
        raise AppError(403, "demo_only", "available only in DEMO_MODE")
    from control_plane.seed import http_enter_card, reset

    return await reset(ctx, http_enter_card if ctx.settings.payment_provider == "mock" else None)
