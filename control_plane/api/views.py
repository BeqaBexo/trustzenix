"""Read models for the UI (spec §8.1). Amounts leave the API as decimal strings, never floats."""

from __future__ import annotations

from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, tenancy
from control_plane.approvals import service as approvals
from control_plane.mandates import service as mandates
from control_plane.models import Approval, Cart, KillSwitch, Payment, PolicyDecision, Run, RunStep
from control_plane.money import to_major
from control_plane.spend import spend_state


def m(minor: int | None) -> str | None:
    return None if minor is None else str(to_major(minor))


async def budget(s: AsyncSession) -> dict[str, Any]:
    mandate = await mandates.active(s)
    spend = await spend_state(s)
    cap = mandates.body_of(mandate).terms.limits.minor("monthly_cap") if mandate else 0
    return {
        "spent": m(spend.month_spent_minor),
        "cap": m(cap),
        "remaining": m(max(cap - spend.month_spent_minor, 0)),
        "today_card": m(spend.today_card_minor),
    }


async def run_view(s: AsyncSession, run: Run) -> dict[str, Any]:
    steps = (await s.exec(select(RunStep).where(RunStep.run_id == run.id).order_by(col(RunStep.id)))).all()
    cart = (
        await s.exec(select(Cart).where(Cart.run_id == run.id).order_by(col(Cart.created_at).desc()))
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
        await s.exec(
            select(Approval).where(Approval.run_id == run.id).order_by(col(Approval.created_at).desc())
        )
    ).first()
    payment = (
        await s.exec(select(Payment).where(Payment.run_id == run.id).order_by(col(Payment.created_at).desc()))
    ).first()
    names = {mm.id: {"ka": mm.name_ka, "en": mm.name_en} for mm in await mandates.known_merchants(s)}
    return {
        "run_id": run.id,
        "status": run.status,
        "blocked_reason": run.blocked_reason,
        "request": run.request_text,
        "lang": run.lang,
        "attack": run.attack_scenario,
        "mode": run.mode,
        "repeat_id": run.repeat_id,
        "question": run.agent_question,
        "unavailable_merchants": run.unavailable_merchants or [],
        "created_at": run.created_at,
        "steps": [
            {
                "t": clock.local(st.at).strftime("%H:%M:%S"),
                "kind": st.kind,
                "name": st.name,
                "merchant": st.merchant,
                "result": st.result,
            }
            for st in steps
        ],
        "comparison": _comparison(cart, names) if cart else [],
        "cart": {
            "id": cart.id,
            "merchant_id": cart.merchant_id,
            "merchant": names.get(cart.merchant_id),
            "total": m(cart.total_minor),
            "lines": cart.body_json["lines"],
            "rationale": cart.rationale,
            "agent_score": cart.agent_score,
            "binding": cart.binding_json,
            "delivery_days": cart.delivery_days,
            "cart_hash": cart.cart_hash,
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
        "approval": (await approvals.card(s, approval)) if approval else None,
        "payment": payment_view(payment) if payment else None,
        "budget": await budget(s),
    }


def _comparison(cart: Cart, names: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    rows = []
    for c in cart.binding_json.get("candidates", []):
        rows.append(
            {
                "index": c["index"],
                "merchants": [names.get(mid, {"ka": mid, "en": mid}) for mid in c["merchants"]],
                "total": m(c["total_minor"]),
                "delivery_days": c["delivery_days"],
                "score": c["score"],
                "eligible": c["eligible"],
                "chosen": c["index"] == 0,
                "risk_flags": c["risk_flags"],
            }
        )
    return sorted(rows, key=lambda r: (not r["chosen"], -r["score"]))


def payment_view(p: Payment) -> dict[str, Any]:
    return {
        "id": p.id,
        "status": p.status,
        "provider": p.provider,
        "held": m(p.amount_minor),
        "captured": m(p.confirmed_minor),
        "returned": m(p.returned_minor),
        "order_id": p.order_id,
        "hold_deadline": p.hold_deadline,
        "statement_extra": p.mandate_id,
    }


async def kill_switch_view(s: AsyncSession) -> dict[str, Any]:
    ks = await s.get(KillSwitch, tenancy.require())
    return {
        "engaged": bool(ks and ks.engaged),
        "engaged_at": ks.engaged_at if ks else None,
        "reason": ks.reason if ks else None,
    }
