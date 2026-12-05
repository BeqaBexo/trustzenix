"""Human-in-the-loop approvals (spec §10.4, §13.1, US-06). Approving signs the cart hash — never a session.

Channels share one card: what, why approval is needed, why the agent chose it, budget after, risk, deadline.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta
from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, tenancy
from control_plane.approvals import ciba
from control_plane.audit import chain
from control_plane.context import OWNER_KEY_ID, AppContext, get_context
from control_plane.errors import AppError, conflict, not_found
from control_plane.ids import new_id
from control_plane.mandates.signer import sign_payload
from control_plane.models import (
    Approval,
    ApprovalLink,
    AuditLog,
    Cart,
    Mandate,
    Merchant,
    PolicyDecision,
    Run,
)
from control_plane.money import fmt_gel, to_major
from control_plane.notify import templates
from control_plane.notify.notifier import tg_text
from control_plane.policy.risk import MANDATORY_APPROVAL_RISK
from control_plane.policy.types import PolicyResult
from control_plane.spend import spend_state

MAX_LINK_ATTEMPTS = 3


async def request(ctx: AppContext, s: AsyncSession, run: Run, cart: Cart, decision: PolicyResult) -> Approval:
    approval = Approval(
        id=new_id("apv"),
        cart_id=cart.id,
        run_id=run.id,
        channel=ctx.settings.approval_channel,
        expires_at=clock.now() + timedelta(seconds=ctx.settings.approval_window_s),
    )
    s.add(approval)
    run.status, run.updated_at = "awaiting_approval", clock.now()
    await chain.append(
        s,
        "policy",
        "approval.requested",
        {
            "approval_id": approval.id,
            "cart_hash": cart.cart_hash,
            "risk": decision.risk_score,
            "expires_at": approval.expires_at.isoformat(),
        },
        run_id=run.id,
    )
    if ctx.notifier:
        text = await _sms_text(ctx, s, cart, new_link(s, approval))
        telegram = await _telegram_card(ctx, s, cart, approval, decision.risk_score)
        channels = await ctx.notifier.notify(s, "approval_needed", text, telegram=telegram)
        await chain.append(
            s, "system", "notify.sent", {"event": "approval_needed", "channels": channels}, run_id=run.id
        )
    return approval


async def _load_pending(s: AsyncSession, approval_id: str) -> tuple[Approval, Cart, Run]:
    approval = await s.get(Approval, approval_id, with_for_update=True)  # one decision per approval
    if approval is None:
        raise not_found("approval")
    cart, run = await s.get(Cart, approval.cart_id), await s.get(Run, approval.run_id)
    assert cart is not None
    assert run is not None
    if approval.status != "pending":
        raise conflict("approval_not_pending", f"approval is {approval.status}")
    if clock.now() > approval.expires_at:
        await expire(s, approval, run)
        raise AppError(
            409, "approval_expired", "the approval window has expired; ask the agent for a fresh quote"
        )
    return approval, cart, run


async def approve(ctx: AppContext, s: AsyncSession, approval_id: str, *, channel: str = "web") -> Approval:
    approval, cart, run = await _load_pending(s, approval_id)
    signature = sign_payload(ctx.keys.load(OWNER_KEY_ID), cart.cart_hash)
    approval.status, approval.signed_hash, approval.signature = "approved", cart.cart_hash, signature
    approval.decided_at = clock.now()
    approval.channel = channel  # where the owner actually decided; shown on receipts
    run.status, run.updated_at = "paying", clock.now()
    await chain.append(
        s,
        "human",
        "approval.approved",
        {
            "approval_id": approval.id,
            "over": "cart_hash",
            "cart_hash": cart.cart_hash,
            "alg": "Ed25519",
            "channel": channel,
        },
        run_id=run.id,
    )
    return approval


async def reject(s: AsyncSession, approval_id: str, reason: str, *, channel: str = "web") -> Approval:
    approval, _cart, run = await _load_pending(s, approval_id)
    approval.status, approval.reason, approval.decided_at = "rejected", reason[:300], clock.now()
    approval.channel = channel
    run.status, run.blocked_reason, run.updated_at = "cancelled", "rejected_by_owner", clock.now()
    await chain.append(
        s,
        "human",
        "approval.rejected",
        {"approval_id": approval.id, "reason": reason[:300], "channel": channel},
        run_id=run.id,
    )
    return approval


async def expire(s: AsyncSession, approval: Approval, run: Run | None) -> None:
    approval.status, approval.decided_at = "expired", clock.now()
    if run and run.status == "awaiting_approval":
        run.status, run.blocked_reason, run.updated_at = "cancelled", "approval_expired", clock.now()
    await chain.append(
        s, "system", "approval.expired", {"approval_id": approval.id}, run_id=run.id if run else None
    )


async def expire_overdue(s: AsyncSession) -> int:
    rows = (
        await s.exec(
            select(Approval).where(Approval.status == "pending", col(Approval.expires_at) < clock.now())
        )
    ).all()
    for a in rows:
        await expire(s, a, await s.get(Run, a.run_id))
    return len(rows)


async def rail_view(s: AsyncSession, cart: Cart) -> dict[str, Any]:
    st = cart.body_json.get("settlement")
    if st:
        return {
            "kind": "solana",
            "cluster": st["cluster"],
            "asset": st["asset"],
            "amount": st["amount"],
            "to": f"{st['to'][:4]}…{st['to'][-4:]}",
        }

    m = (await s.exec(select(Mandate).where(Mandate.status == "active"))).first()
    return {"kind": "tbc", "card_mask": m.card_mask if m else None}


async def card(s: AsyncSession, approval: Approval) -> dict[str, Any]:
    """The approval card — the same content in every channel (§13.1)."""
    cart = await s.get(Cart, approval.cart_id)
    assert cart is not None
    merchant = await s.get(Merchant, cart.merchant_id)
    decision = (
        await s.exec(
            select(PolicyDecision)
            .where(PolicyDecision.cart_id == cart.id)
            .order_by(col(PolicyDecision.id).desc())
        )
    ).first()
    spend = await spend_state(s)
    return {
        "id": approval.id,
        "status": approval.status,
        "expires_at": approval.expires_at,
        "run_id": approval.run_id,
        "merchant": {
            "id": cart.merchant_id,
            "name_ka": merchant.name_ka if merchant else cart.merchant_id,
            "name_en": merchant.name_en if merchant else cart.merchant_id,
        },
        "lines": cart.body_json["lines"],
        "total": str(to_major(cart.total_minor)),
        "fx": cart.body_json.get("fx"),  # the signed NBG conversion of a foreign-currency quote (ADR-0014)
        "rail": await rail_view(s, cart),  # TBC card •• 4417 or Solana Devnet · USDC (spec-solana §2.4)
        "why_approval": [
            c for c in (decision.checks_json if decision else []) if c["status"] == "needs_approval"
        ],
        "rationale": cart.rationale,
        "agent_score": cart.agent_score,
        "binding": cart.binding_json,
        "risk_score": decision.risk_score if decision else None,
        "budget_after": str(to_major(spend.month_spent_minor + cart.total_minor)),
        "budget_before": str(to_major(spend.month_spent_minor)),
        "money_note": "held_only",
        "otp_required": approval.status == "pending" and await otp_link(s, approval.id) is not None,
        "ciba": await ciba.card_block(get_context(), s, approval, cart.cart_hash),  # US-17 bank-app channel
    }


# ── SMS approval links (§13.3, ADR-0006): open the card only; 3 failures on one approval block it ──────
async def _sms_text(ctx: AppContext, s: AsyncSession, cart: Cart, code: str) -> str:
    """The `approval_needed` template (data, the company may reword it); no personal data, categories
    instead of merchant-written titles (no phishing text)."""
    merchant = await s.get(Merchant, cart.merchant_id)
    name = merchant.name_ka if merchant else cart.merchant_id
    items = ", ".join(f"{line['category']} ×{line['qty']}" for line in cart.body_json["lines"][:3])
    template = await templates.message(s, "approval_needed", "{number}: {amount} {link}")
    return template.format(
        number=name, title=items[:80], amount=fmt_gel(cart.total_minor),
        minutes=max(1, ctx.settings.approval_window_s // 60),
        link=f"{ctx.settings.public_base_url.rstrip('/')}/a/{code}",
    )  # fmt: skip


async def _telegram_card(
    ctx: AppContext, s: AsyncSession, cart: Cart, approval: Approval, risk: int
) -> dict[str, Any]:
    """Telegram payload (ADR-0012): registry names and categories only; risk ≥ 60 → no Approve button."""
    lang = ctx.settings.default_lang
    merchant = await s.get(Merchant, cart.merchant_id)
    name = (merchant.name_ka if lang == "ka" else merchant.name_en) if merchant else cart.merchant_id
    items = ", ".join(f"{line['category']} ×{line['qty']}" for line in cart.body_json["lines"][:5])
    spend = await spend_state(s)
    step_up = risk >= MANDATORY_APPROVAL_RISK
    lines = [
        tg_text(lang, "approval_title"),
        f"{fmt_gel(cart.total_minor)} — {name}",
        items,
        tg_text(lang, "risk_line", risk=risk, after=to_major(spend.month_spent_minor + cart.total_minor)),
        tg_text(lang, "expires", minutes=max(1, ctx.settings.approval_window_s // 60)),
    ]
    if step_up:
        url = f"{ctx.settings.public_base_url.rstrip('/')}/approve/{approval.id}"
        lines.append(tg_text(lang, "step_up", url=url))
    return {"text": "\n".join(lines), "approval_id": approval.id, "approve_button": not step_up, "lang": lang}


def link_hash(code: str) -> str:
    return _sha(code)


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def new_link(s: AsyncSession, approval: Approval) -> str:
    code = secrets.token_urlsafe(6)[:6]
    s.add(ApprovalLink(approval_id=approval.id, code_sha256=_sha(code), expires_at=approval.expires_at))
    return code


async def open_link(ctx: AppContext, s: AsyncSession, code: str) -> Approval | None:
    """Single-use. None = invalid (the caller commits the audit record, then answers 404)."""
    link = (await s.exec(select(ApprovalLink).where(ApprovalLink.code_sha256 == _sha(code)))).first()
    if link is None:
        await chain.append(s, "system", "approval_link.invalid", {"known": False})
        await _alert_on_unknown_codes(ctx, s)
        return None
    if link.used_at is not None or clock.now() > link.expires_at:
        await chain.append(
            s, "system", "approval_link.invalid", {"known": True, "approval_id": link.approval_id}
        )
        await _count_failure(s, link)
        return None
    link.used_at = clock.now()
    approval = await s.get(Approval, link.approval_id)
    assert approval is not None
    if approval.status == "pending" and await needs_step_up(s, approval):
        otp = f"{secrets.randbelow(10000):04d}"
        link.otp_sha256 = _sha(otp)
        sent = await ctx.notifier.send_otp(s, otp) if ctx.notifier else False
        await chain.append(s, "system", "approval.otp_sent", {"approval_id": approval.id, "sent": sent})
    await chain.append(
        s, "human", "approval_link.opened", {"approval_id": approval.id}, run_id=approval.run_id
    )
    return approval


async def check_otp(s: AsyncSession, approval_id: str, otp: str | None) -> bool:
    """Step-up approvals need the 4-digit SMS code; wrong codes count towards the 3-attempt block."""
    link = await otp_link(s, approval_id)
    if link is None:
        return True
    assert link.otp_sha256 is not None
    if otp and secrets.compare_digest(link.otp_sha256, _sha(otp)):
        return True
    await chain.append(s, "human", "approval_otp.invalid", {"approval_id": approval_id})
    await _count_failure(s, link)
    return False


async def otp_link(s: AsyncSession, approval_id: str) -> ApprovalLink | None:
    query = select(ApprovalLink).where(
        ApprovalLink.approval_id == approval_id, col(ApprovalLink.otp_sha256).is_not(None)
    )
    return (await s.exec(query)).first()


async def needs_step_up(s: AsyncSession, approval: Approval) -> bool:
    decision = (
        await s.exec(
            select(PolicyDecision)
            .where(PolicyDecision.cart_id == approval.cart_id)
            .order_by(col(PolicyDecision.id).desc())
        )
    ).first()
    return decision is None or decision.risk_score >= MANDATORY_APPROVAL_RISK  # unknown risk → step up


async def _count_failure(s: AsyncSession, link: ApprovalLink) -> None:
    link.attempts += 1
    if link.attempts >= MAX_LINK_ATTEMPTS:
        await block(s, link.approval_id)


async def _alert_on_unknown_codes(ctx: AppContext, s: AsyncSession) -> None:
    """Unknown codes are not tied to any approval, so they never lock one (no lockout DoS, ADR-0006).

    They are rate-limited per IP at the route and audited; reaching the threshold raises one alert.
    """
    since = clock.now() - timedelta(seconds=ctx.settings.approval_window_s)
    recent = (
        await s.exec(
            select(AuditLog).where(AuditLog.event == "approval_link.invalid", col(AuditLog.ts) >= since)
        )
    ).all()
    if sum(1 for r in recent if not r.payload_json.get("known")) != MAX_LINK_ATTEMPTS:
        return
    await chain.append(s, "firewall", "approval_link.probing", {"window_s": ctx.settings.approval_window_s})
    if ctx.notifier and tenancy.current() is not None:  # an unknown code belongs to no company to alert
        text = (await templates.message(s, "attack_blocked", "{what}")).format(
            what=await templates.reason(s, "link_probing")
        )
        await ctx.notifier.notify(s, "attack_blocked", text)


async def block(s: AsyncSession, approval_id: str) -> None:
    """approval_bruteforce: the approval is closed (fail closed); the agent must ask for a fresh quote."""
    approval = await s.get(Approval, approval_id)
    if approval is None or approval.status != "pending":
        return
    run = await s.get(Run, approval.run_id)
    approval.status, approval.reason, approval.decided_at = "rejected", "approval_bruteforce", clock.now()
    if run and run.status == "awaiting_approval":
        run.status, run.blocked_reason, run.updated_at = "cancelled", "approval_bruteforce", clock.now()
    await chain.append(
        s, "system", "approval_bruteforce", {"approval_id": approval_id}, run_id=approval.run_id
    )
