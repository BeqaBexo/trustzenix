"""Payments (spec §8): delivery confirmation (capture what arrived), refunds."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Response
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import db, tenancy
from control_plane.api.schemas import Delivery, RefundIn, SimulateDelivery
from control_plane.api.views import payment_view
from control_plane.context import get_context
from control_plane.errors import AppError, not_found
from control_plane.models import Cart, Payment, Plan, Refund, Tenant
from control_plane.money import to_minor
from control_plane.payments import service as payments
from control_plane.security import Operator, idempotency_key, idempotent

router = APIRouter(prefix="/payments", tags=["payments"], dependencies=[Operator])


@router.get("/{payment_id}")
async def get(payment_id: str) -> dict:
    async with db.session_scope() as s:
        p = await s.get(Payment, payment_id)
        if p is None:
            raise not_found("payment")
        cart = await s.get(Cart, p.cart_id) if p.cart_id else None
        return payment_view(p) | {"run_id": p.run_id, "lines": cart.body_json["lines"] if cart else []}


@router.post("/{payment_id}/simulate-delivery")
async def simulate(payment_id: str, body: SimulateDelivery) -> dict:
    """DEMO: ask the merchant what it delivered; the owner then confirms it with /delivery."""
    ctx = get_context()
    if not ctx.settings.demo_mode:
        raise AppError(403, "demo_only", "available only in DEMO_MODE")
    async with db.session_scope() as s:
        p = await s.get(Payment, payment_id)
        cart = await s.get(Cart, p.cart_id) if p and p.cart_id else None
        if p is None or cart is None or not p.order_id:
            raise not_found("order")
        merchant, order_id = cart.merchant_id, p.order_id
    return await ctx.merchants.call(merchant, "simulate_delivery", {"order_id": order_id, "mode": body.mode})


@router.post("/{payment_id}/delivery")
async def delivery(payment_id: str, body: Delivery, key: str = Depends(idempotency_key)) -> dict:
    ctx = get_context()
    lines = [ln.model_dump() for ln in body.delivered]
    return await idempotent(
        key,
        f"delivery:{payment_id}",
        body.model_dump(),
        lambda: payments.confirm_delivery(ctx, payment_id, lines, body.evidence),
    )


@router.post("/{payment_id}/refund")
async def refund(payment_id: str, body: RefundIn, key: str = Depends(idempotency_key)) -> dict:
    ctx = get_context()

    async def handler() -> dict:
        r = await payments.refund(ctx, payment_id, to_minor(body.amount), body.reason)
        return {"refund_id": r.id, "status": r.status, "dispute_pack": r.dispute_pack_json}

    return await idempotent(key, f"refund:{payment_id}", body.model_dump(mode="json"), handler)


@router.get("/refunds/{refund_id}/dispute-pack", response_model=None)
async def dispute_pack(
    refund_id: str, format: Literal["json", "pdf"] = "json", lang: Literal["ka", "en"] = "ka"
) -> dict | Response:
    """The dispute pack frozen at refund time (receipt + reason), as JSON or a server-rendered PDF."""
    import asyncio

    from fastapi.encoders import jsonable_encoder

    from control_plane.api.audit import _stamp, pdf_response
    from control_plane.audit import pdf

    async with db.session_scope() as s:
        refund = await s.get(Refund, refund_id)
        if refund is None or not refund.dispute_pack_json:
            raise not_found("dispute pack")
        if not await _plan_has(s, "dispute_pack"):
            raise AppError(403, "plan_feature", "dispute packs are not in your plan")
        pack = refund.dispute_pack_json
    if format == "json":
        return pack
    content = await asyncio.to_thread(pdf.dispute_pack, jsonable_encoder(pack), lang, _stamp())
    return pdf_response(content, f"trustzenix-dispute-{refund_id}.pdf")


async def _plan_has(s: AsyncSession, feature: str) -> bool:
    tenant = await s.get(Tenant, tenancy.require())
    plan = await s.get(Plan, tenant.plan_id) if tenant else None
    return bool(plan and plan.limits_json.get(feature))
