"""Protection check (ADR-0029): run every probe of today's flow and see which layer stopped each attack.
Safe anywhere — nothing is bought; the run itself is audited."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from sqlmodel import col, select

from control_plane import db
from control_plane.attacks import checks
from control_plane.content import service as content
from control_plane.models import AuditLog
from control_plane.security import CurrentPrincipal, Operator, Principal

router = APIRouter(prefix="/security/checks", tags=["security"], dependencies=[Operator])


@router.get("")
async def overview() -> dict[str, Any]:
    async with db.session_scope() as s:
        last = (
            await s.exec(
                select(AuditLog).where(AuditLog.event == "security.checked").order_by(col(AuditLog.id).desc())
            )
        ).first()
        return {
            "texts": await content.texts(s, "security"),
            "checks": await checks.order(s),
            "last": {"at": last.ts, **(last.payload_json or {})} if last else None,
        }


@router.post("/run")
async def run(who: Principal = CurrentPrincipal) -> dict[str, Any]:
    async with db.session_scope() as s:
        codes = await checks.order(s)
    results = await checks.run(codes)  # no transaction open while probing
    async with db.session_scope() as s:
        await checks.record(s, results, who.user_id)
    return {"results": [{"code": r.code, "stopped": r.stopped, "layer": r.layer} for r in results]}
