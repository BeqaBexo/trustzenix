"""Explanation receipt ("why this order") and dispute pack (spec §7, US-10, US-12)."""

from __future__ import annotations

from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane.audit import chain
from control_plane.errors import not_found
from control_plane.models import (
    Approval,
    AuditLog,
    Cart,
    Delivery,
    Intent,
    Mandate,
    Payment,
    PolicyDecision,
    Run,
)
from control_plane.money import to_major


def _money(minor: int | None) -> str | None:
    return None if minor is None else str(to_major(minor))


async def build(s: AsyncSession, run_id: str) -> dict[str, Any]:
    run = await s.get(Run, run_id)
    if run is None:
        raise not_found("run")
    mandate = (
        await s.exec(
            select(Mandate).where(Mandate.id == run.mandate_id, Mandate.version == run.mandate_version)
        )
    ).first()
    intent = (await s.exec(select(Intent).where(Intent.run_id == run_id))).first()
    cart = (
        await s.exec(select(Cart).where(Cart.run_id == run_id).order_by(col(Cart.created_at).desc()))
    ).first()
    decision = (
        (
            await s.exec(
                select(PolicyDecision)
                .where(PolicyDecision.cart_id == cart.id)
                .order_by(col(PolicyDecision.id).desc())
            )
        ).first()
        if cart
        else None
    )
    approval = (
        (
            await s.exec(
                select(Approval).where(Approval.cart_id == cart.id).order_by(col(Approval.created_at).desc())
            )
        ).first()
        if cart
        else None
    )
    payment = (
        await s.exec(select(Payment).where(Payment.run_id == run_id).order_by(col(Payment.created_at).desc()))
    ).first()
    delivery = (
        (await s.exec(select(Delivery).where(Delivery.payment_id == payment.id))).first() if payment else None
    )
    events = (
        await s.exec(select(AuditLog).where(AuditLog.run_id == run_id).order_by(col(AuditLog.seq)))
    ).all()
    weights = mandate.body_json["terms"]["weights"] if mandate else None
    return {
        "run_id": run.id,
        "status": run.status,
        "blocked_reason": run.blocked_reason,
        "request": run.request_text,
        "mode": run.mode,  # hp | hnp (US-16 repeat order, the owner was not present)
        "mandate": {
            "id": mandate.id,
            "version": mandate.version,
            "source_text": mandate.body_json["terms"]["source_text"],
            "body_hash": mandate.body_hash,
            "key_id": mandate.key_id,
            "card": mandate.card_mask,
        }
        if mandate
        else None,
        "intent": {"id": intent.id, "hash": intent.body_hash, "parent_hash": intent.parent_hash}
        if intent
        else None,
        "cart": {
            "id": cart.id,
            "merchant_id": cart.merchant_id,
            "lines": cart.body_json["lines"],
            "total": _money(cart.total_minor),
            "cart_hash": cart.cart_hash,
            "delivery_days": cart.delivery_days,
            "rationale": cart.rationale,
            "agent_score": cart.agent_score,
            "binding": cart.binding_json,
            "weights": weights,
        }
        if cart
        else None,
        "policy": {
            "decision": decision.decision,
            "checks": decision.checks_json,
            "risk_score": decision.risk_score,
        }
        if decision
        else None,
        "approval": {
            "status": approval.status,
            "channel": approval.channel,
            "signed_hash": approval.signed_hash,
            "decided_at": approval.decided_at,
        }
        if approval
        else None,
        "payment": {
            "id": payment.id,
            "status": payment.status,
            "provider": payment.provider,
            "held": _money(payment.amount_minor),
            "captured": _money(payment.confirmed_minor),
            "returned": _money(payment.returned_minor),
            "statement_extra": payment.mandate_id,
            "merchant_payment_id": payment.merchant_payment_id,
            "order_id": payment.order_id,
            "rail": "solana" if payment.provider == "solana" else "tbc",
            "solana": await _solana_proof(s, payment) if payment.provider == "solana" else None,
        }
        if payment
        else None,
        "delivery": {
            "verdict": delivery.verdict,
            "delivered": delivery.delivered_json,
            "expected": delivery.expected_json,
        }
        if delivery
        else None,
        "audit": {
            "run_events": len(events),
            "first_seq": events[0].seq if events else None,
            "last_seq": events[-1].seq if events else None,
            "chain": await chain.verify(s),
        },
        "chain_of_mandates": ["StandingMandate", "IntentMandate", "CartMandate", "PaymentMandate"],
    }


async def dispute_pack(s: AsyncSession, payment: Payment, amount_minor: int, reason: str) -> dict[str, Any]:
    receipt = await build(s, payment.run_id) if payment.run_id else {}
    return {
        "type": "DisputePack",
        "payment_id": payment.id,
        "pay_id": payment.pay_id,
        "refund_amount": _money(amount_minor),
        "reason": reason,
        "receipt": receipt,
    }


async def _solana_proof(s: AsyncSession, payment: Payment) -> dict:
    """Both on-chain signatures (hold, settle/refund) and what moved, in USDC (spec-solana §4.1 step 7)."""
    from control_plane.models import SolanaTx
    from control_plane.rails.solana.amounts import fmt_usdc

    txs = (
        await s.exec(
            select(SolanaTx)
            .where(SolanaTx.order_id == payment.id, SolanaTx.status == "confirmed")
            .order_by(col(SolanaTx.created_at))
        )
    ).all()
    info = payment.raw_last_json or {}
    from control_plane.context import get_context

    rail = get_context().solana
    return {
        "asset": "USDC",
        "cluster": rail.cluster if rail else None,
        "custodial_escrow": True,
        "held_usdc": fmt_usdc(int(info.get("usdc_base", 0))),
        "merchant_wallet": info.get("merchant"),
        "buyer_wallet": info.get("buyer"),
        "transactions": [
            {
                "kind": t.kind,
                "signature": t.signature,
                "slot": t.slot,
                "amount_usdc": fmt_usdc(t.amount_base),
                "refund_usdc": fmt_usdc(t.refund_base),
                "explorer": rail.explorer(t.signature) if rail else None,
            }
            for t in txs
        ],
    }
