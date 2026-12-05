"""Guard Service endpoints (ADR-0024): ask to buy a candidate, see the company's payment transactions
with their limit checks and status log, answer a 110. Money-moving calls need an Idempotency-Key."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from sqlmodel import col, select

from control_plane import clock, db, tenancy
from control_plane.context import get_context
from control_plane.errors import AppError
from control_plane.guard import service as guard
from control_plane.guard import usage
from control_plane.guard.models import PaymentTransaction, TransactionLog
from control_plane.journal.models import Request
from control_plane.models import Tenant
from control_plane.security import (
    CurrentPrincipal,
    Operator,
    Principal,
    ensure_step_up,
    idempotency_key,
    idempotent,
)

router = APIRouter(prefix="/guard", tags=["guard"], dependencies=[Operator])
PAGE = 8


class Evaluate(BaseModel):
    candidate_id: int = Field(gt=0)


def _fail(exc: guard.GuardError) -> AppError:
    return AppError(exc.status, exc.code, exc.detail)


async def _one(tx_id: str) -> dict[str, Any]:
    async with db.session_scope() as s:
        tx = await s.get(PaymentTransaction, tx_id)  # row-level security: another company's is not found
        if tx is None:
            raise AppError(404, "not_found", "no such transaction")
        req = await s.get(Request, tx.request_id)
        logs = (
            await s.exec(
                select(TransactionLog)
                .where(TransactionLog.transaction_id == tx_id)
                .order_by(col(TransactionLog.id))
            )
        ).all()
        return jsonable_encoder(
            guard.view(tx)
            | {
                "request_number": req.number if req else "",
                "log": [
                    {
                        "at": r.at,
                        "from": r.from_status,
                        "to": r.to_status,
                        "event": r.event,
                        "actor": r.actor_type,
                    }
                    for r in logs
                ],
            }
        )


@router.post("/evaluate")
async def evaluate(
    body: Evaluate, who: Principal = CurrentPrincipal, key: str = Depends(idempotency_key)
) -> dict[str, Any]:
    """Buy a candidate: re-validated, limits checked, then 0 / 110 / 120 / 313 (the user's payment spec)."""

    async def handler() -> dict[str, Any]:
        try:
            tx_id = await guard.start(
                get_context(), body.candidate_id, key=f"user:{key}", by="user", user_id=who.user_id
            )
        except guard.GuardError as exc:
            raise _fail(exc) from exc
        return await _one(tx_id)

    return await idempotent(key, f"guard-evaluate:{body.candidate_id}", body.model_dump(), handler)


@router.post("/transactions/{tx_id}/confirm")
async def confirm(
    tx_id: str, who: Principal = CurrentPrincipal, key: str = Depends(idempotency_key)
) -> dict[str, Any]:
    async def handler() -> dict[str, Any]:
        try:
            await guard.confirm(get_context(), tx_id, who.user_id)
        except guard.GuardError as exc:
            raise _fail(exc) from exc
        return await _one(tx_id)

    return await idempotent(key, f"guard-confirm:{tx_id}", {}, handler)


@router.post("/transactions/{tx_id}/reject")
async def reject(
    tx_id: str, who: Principal = CurrentPrincipal, key: str = Depends(idempotency_key)
) -> dict[str, Any]:
    async def handler() -> dict[str, Any]:
        try:
            await guard.reject(tx_id, who.user_id)
        except guard.GuardError as exc:
            raise _fail(exc) from exc
        await guard.release_holds(get_context())  # the held amount goes back at once, not on the next round
        return await _one(tx_id)

    return await idempotent(key, f"guard-reject:{tx_id}", {}, handler)


@router.post("/transactions/{tx_id}/refund")
async def refund(
    tx_id: str, who: Principal = CurrentPrincipal, key: str = Depends(idempotency_key)
) -> dict[str, Any]:
    """Give a paid purchase back to the card (ADR-0028 §D): the second factor, an Idempotency-Key, audited."""
    ensure_step_up(who)

    async def handler() -> dict[str, Any]:
        try:
            await guard.refund(get_context(), tx_id, who.user_id)
        except guard.GuardError as exc:
            raise _fail(exc) from exc
        return await _one(tx_id)

    return await idempotent(key, f"guard-refund:{tx_id}", {}, handler)


@router.get("/transactions/{tx_id}")
async def transaction(tx_id: str) -> dict[str, Any]:
    return await _one(tx_id)


@router.get("/transactions")
async def transactions(
    status: Annotated[list[int] | None, Query()] = None,
    request_id: int | None = Query(default=None, gt=0),
    page: int = Query(default=1, ge=1, le=1000),
) -> dict[str, Any]:
    async with db.session_scope() as s:
        query = select(PaymentTransaction)
        if status:
            query = query.where(col(PaymentTransaction.status).in_(status))
        if request_id is not None:
            query = query.where(PaymentTransaction.request_id == request_id)
        rows = (await s.exec(query.order_by(col(PaymentTransaction.created_at).desc()))).all()
        numbers = {r.id: r.number for r in (await s.exec(select(Request))).all()}
        counts: dict[int, int] = {}
        for r in (await s.exec(select(PaymentTransaction))).all():
            counts[r.status] = counts.get(r.status, 0) + 1
    chunk = rows[(page - 1) * PAGE : page * PAGE]
    items = [guard.view(t) | {"request_number": numbers.get(t.request_id, "")} for t in chunk]
    return jsonable_encoder(
        {"items": items, "total": len(rows), "page": page, "per_page": PAGE, "counts": counts}
    )


@router.get("/limits")
async def limits() -> dict[str, Any]:
    """How much of each 24-hour limit is used right now (settled + open reservations)."""
    async with db.session_scope() as s:
        tenant = await s.get(Tenant, tenancy.require())
        if tenant is None:
            raise AppError(404, "tenant_not_found", "no company")
        return await usage.usage(s, tenant, clock.now())
