"""Activity log (user request, ADR-0023 item 8): every action of the company in plain words — who, when, what
and the resulting state — read from the company's tamper-evident audit chain (nothing is copied or edited)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from sqlmodel import col, func, select

from control_plane import db
from control_plane.models import AuditLog, User
from control_plane.security import CurrentPrincipal, Operator, Principal

router = APIRouter(tags=["activity"], dependencies=[Operator])
PAGE = 9  # one screen on a laptop
GROUPS = {  # filter chips → event prefixes (data for the UI; the chain itself is never filtered at write)
    "journal": ("journal.",),
    "settings": ("industry.", "agent.", "notify.", "journal.field_"),
    "payments": ("payment.", "approval.", "mandate.", "kill_switch"),
    "access": ("auth.", "company.", "onboarding."),
}


def _who(payload: dict[str, Any]) -> str | None:
    return payload.get("by") or payload.get("user") or payload.get("actor_id")


@router.get("/activity")
async def activity(
    page: int = Query(default=1, ge=1, le=1000),
    group: str | None = Query(default=None, max_length=20),
    mine: bool = False,
    size: int | None = Query(default=None, ge=1, le=PAGE),
    who: Principal = CurrentPrincipal,
) -> dict[str, Any]:
    """`mine` keeps only what the signed-in person did; `size` asks for fewer rows (the account overview)."""
    limit = size or PAGE
    async with db.session_scope() as s:  # row-level security: this company's chain only
        query = select(AuditLog)
        if mine:
            if not who.user_id:
                return {"total": 0, "page": page, "size": limit, "groups": list(GROUPS), "items": []}
            by = AuditLog.payload_json["by"].astext  # type: ignore[index]
            query = query.where(by == who.user_id)
        if group in GROUPS:
            prefixes = GROUPS[group]
            pattern = "^(" + "|".join(p.replace(".", r"\.") for p in prefixes) + ")"
            query = query.where(col(AuditLog.event).regexp_match(pattern))
        total = (await s.exec(select(func.count()).select_from(query.subquery()))).one()
        rows = (
            await s.exec(query.order_by(col(AuditLog.seq).desc()).offset((page - 1) * limit).limit(limit))
        ).all()
        ids = {w for r in rows if (w := _who(r.payload_json or {}))}
        people = (
            {
                u.id: " ".join(x for x in (u.first_name, u.last_name) if x) or u.email.split("@")[0]
                for u in (await s.exec(select(User).where(col(User.id).in_(ids)))).all()
            }
            if ids
            else {}
        )
    return {
        "total": total,
        "page": page,
        "size": limit,
        "groups": list(GROUPS),
        "items": [
            {
                "seq": r.seq,
                "ts": r.ts,
                "actor": r.actor,
                "event": r.event,
                "who": people.get(_who(r.payload_json or {}) or ""),
                "data": {k: v for k, v in (r.payload_json or {}).items() if k not in ("by", "user", "diff")},
                "changed": sorted((r.payload_json or {}).get("diff", {}).keys()),
            }
            for r in rows
        ],
    }
