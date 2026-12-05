"""Home screen read model: one call for the company's command centre. Read only, no business logic: what the
agent is doing, what waits for a person, how much of the 24-hour limits is used and what happened last.
The screen's texts, pipeline steps and tunables are data (ADR-0026): GET /home/content."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter
from fastapi.encoders import jsonable_encoder
from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, db, tenancy
from control_plane.api.views import kill_switch_view
from control_plane.content import service as content
from control_plane.errors import AppError
from control_plane.guard import usage
from control_plane.guard.models import PaymentTransaction
from control_plane.journal import agent_settings
from control_plane.journal.models import Request, RequestEventRow
from control_plane.models import IndustryProfile, Tenant
from control_plane.security import Operator
from control_plane.sources import service as sources

router = APIRouter(tags=["home"], dependencies=[Operator])
CLOSED = {"FULFILLED", "EXPIRED", "CANCELLED", "DRAFT"}
SCREEN = "home"


@router.get("/home/content")
async def home_content() -> dict[str, Any]:
    """Texts (ka + en), the trust pipeline steps and the screen's settings; loaded once per visit."""
    async with db.session_scope() as s:
        return {
            "texts": await content.texts(s, SCREEN),
            "pipeline": await content.pipeline(s),
            "settings": await _settings(s),
        }


async def _settings(s: AsyncSession) -> dict[str, int]:
    values = await content.settings(s, SCREEN)
    if not values:  # fail closed: an unconfigured screen says so instead of guessing
        raise AppError(503, "content_missing", "home settings are not in the database")
    return values


@router.get("/home")
async def home() -> dict[str, Any]:
    now = clock.now()
    async with db.session_scope() as s:  # row-level security: this company only
        shown = await _settings(s)
        tenant = await s.get(Tenant, tenancy.require())
        if tenant is None:
            raise AppError(404, "tenant_not_found", "no company")
        profile = await s.get(IndustryProfile, tenant.profile_code) if tenant.profile_code else None
        body = {
            "company": {
                "name": {"ka": tenant.business_ka or tenant.business, "en": tenant.business},
                "industry": {"ka": profile.name_ka, "en": profile.name_en} if profile else None,
                "currency": tenant.base_currency,
            },
            "agent": await _agent(s, tenant),
            "limits": await usage.usage(s, tenant, now),
            "requests": await _requests(s),
            "payments": await _payments(s, now, shown["approvals_shown"]),
            "recent": await _recent(s, shown["recent_shown"]),
        }
    return jsonable_encoder(body)


async def _agent(s: AsyncSession, tenant: Tenant) -> dict[str, Any]:
    shown = await sources.view(s, tenant.profile_code or "")
    live = [a for a in shown if a["live"]]
    return {
        "stopped": (await kill_switch_view(s))["engaged"],
        "auto_buy": bool(await agent_settings.value(s, "auto_buy_enabled", False)),
        "sources_on": sum(1 for a in shown if a["enabled"]),
        "live_connected": sum(1 for a in live if a["enabled"]),
        "live_total": len(live),
        "source_errors": [a["name"] for a in live if (a.get("connection") or {}).get("status") == "error"],
    }


async def _requests(s: AsyncSession) -> dict[str, int]:
    rows = (await s.exec(select(Request.status, func.count()).group_by(Request.status))).all()
    by = Counter({status: n for status, n in rows})
    return {
        "open": sum(n for status, n in by.items() if status not in CLOSED),
        "candidates_ready": by["CANDIDATES_READY"],
        "watching": by["WATCHING"],
        "searching": by["SUBMITTED"] + by["SEARCHING"],
        "fulfilled": by["FULFILLED"],
    }


def _tx(tx: PaymentTransaction) -> dict[str, Any]:
    return {
        "id": tx.id,
        "request_id": tx.request_id,
        "title": tx.title,
        "status": tx.status,
        "reason": tx.reason,
        "amount_minor": str(tx.amount_minor),
        "currency": tx.currency,
        "expires_at": tx.expires_at,
        "initiated_by": tx.initiated_by,
        "updated_at": tx.updated_at,
    }


async def _payments(s: AsyncSession, now: datetime, approvals_shown: int) -> dict[str, Any]:
    since = now - timedelta(hours=24)
    waiting = (
        await s.exec(
            select(PaymentTransaction)
            .where(col(PaymentTransaction.status).in_((110, 120)))
            .order_by(col(PaymentTransaction.expires_at).asc().nulls_last())
        )
    ).all()
    approvals = [t for t in waiting if t.status == 110]
    recent = (
        await s.exec(select(PaymentTransaction).where(col(PaymentTransaction.updated_at) >= since))
    ).all()
    paid = [t for t in recent if t.status == 0]
    latest = (
        await s.exec(select(PaymentTransaction).order_by(col(PaymentTransaction.updated_at).desc()).limit(1))
    ).first()
    return {
        "approvals": [_tx(t) for t in approvals[:approvals_shown]],
        "approvals_total": len(approvals),
        "waiting_limit": sum(1 for t in waiting if t.status == 120),
        "paid_24h": len(paid),
        "paid_24h_minor": str(sum(t.amount_minor for t in paid)),
        "stopped_24h": sum(1 for t in recent if t.status == 313),
        "latest": _tx(latest) if latest else None,
    }


async def _recent(s: AsyncSession, limit: int) -> list[dict[str, Any]]:
    rows = (
        await s.exec(
            select(RequestEventRow, Request)
            .join(Request, col(Request.id) == col(RequestEventRow.request_id))
            .order_by(col(RequestEventRow.ts).desc())
            .limit(limit)
        )
    ).all()
    return [
        {
            "ts": e.ts,
            "actor": e.actor_type,
            "type": e.type,
            "text_key": e.text_key,
            "data": e.data_json,
            "request": {"id": r.id, "number": r.number, "title": r.title},
        }
        for e, r in rows
    ]
