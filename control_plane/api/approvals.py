"""Approvals (spec §8, §13.1). Approve signs cart_hash; the policy is re-checked, then the hold is placed."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlmodel import col, select

from control_plane import db, tenancy
from control_plane.api.schemas import Approve, Reject
from control_plane.approvals import ciba
from control_plane.approvals import service as approvals
from control_plane.context import get_context
from control_plane.errors import AppError, not_found
from control_plane.models import Approval
from control_plane.purchase import pay_after_approval
from control_plane.ratelimit import limiter
from control_plane.security import Operator, idempotency_key, idempotent

router = APIRouter(tags=["approvals"])


@router.get("/approvals/pending", dependencies=[Operator])
async def pending() -> dict:
    async with db.session_scope() as s:
        rows = (
            await s.exec(
                select(Approval).where(Approval.status == "pending").order_by(col(Approval.created_at).desc())
            )
        ).all()
        return {"approvals": [await approvals.card(s, a) for a in rows]}


@router.get("/approvals/{approval_id}", dependencies=[Operator])
async def get(approval_id: str) -> dict:
    async with db.session_scope() as s:
        a = await s.get(Approval, approval_id)
        if a is None:
            raise not_found("approval")
        return await approvals.card(s, a)


@router.post("/approvals/{approval_id}/approve", dependencies=[Operator])
async def approve(approval_id: str, body: Approve | None = None, key: str = Depends(idempotency_key)) -> dict:
    ctx = get_context()
    otp = body.otp if body else None

    async def handler() -> dict:
        async with db.session_scope() as s:  # committed on its own: wrong codes must count
            otp_ok = await approvals.check_otp(s, approval_id, otp)
        if not otp_ok:
            raise AppError(403, "otp_invalid", "wrong approval code")
        async with db.session_scope() as s:
            a = await approvals.approve(ctx, s, approval_id)
            cart_id = a.cart_id
        payment = await pay_after_approval(ctx, cart_id)
        return {"approval_id": approval_id, "status": "approved", "payment": payment}

    return await idempotent(key, f"approve:{approval_id}", {}, handler)


@router.post("/approvals/{approval_id}/ciba", dependencies=[Operator])
async def send_to_bank_app(approval_id: str) -> dict:
    """US-17: ask the owner in the bank app (TBC ID CIBA). Idempotent while the request is live."""
    return await ciba.start(get_context(), approval_id)


@router.get("/approvals/{approval_id}/ciba", dependencies=[Operator])
async def bank_app_status(approval_id: str) -> dict:
    """Polls the bank once (never faster than its interval) and applies an answer; the card polls this."""
    return await ciba.poll_once(get_context(), approval_id)


@router.post("/approvals/{approval_id}/reject", dependencies=[Operator])
async def reject(approval_id: str, body: Reject) -> dict:
    async with db.session_scope() as s:
        a = await approvals.reject(s, approval_id, body.reason)
        return {"approval_id": a.id, "status": a.status}


@router.get("/a/{code}")
@limiter.limit("10/minute")
async def open_link(request: Request, code: str) -> dict:
    """SMS link: opens the approval card only — approving still needs a button press (and login)."""
    code = code[:16]
    tenant_id = await db.resolve_tenant("approval_link", approvals.link_hash(code))
    with tenancy.use(tenant_id):  # unknown code → platform scope: audited there, alerts no company
        async with db.session_scope() as s:  # the failure is audited and counted even though we answer 404
            a = await approvals.open_link(get_context(), s, code)
            approval_id = a.id if a else None
    if approval_id is None:
        raise AppError(404, "approval_link_invalid", "this approval link is invalid, used or expired")
    return {"approval_id": approval_id, "next": f"/approve/{approval_id}"}
