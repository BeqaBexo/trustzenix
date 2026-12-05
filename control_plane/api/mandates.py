"""Mandates (spec §6, §8): parse (proposal only) → sign + bind card → active; revoke."""

from __future__ import annotations

from fastapi import APIRouter
from sqlmodel import select

from control_plane import clock, db
from control_plane.api.schemas import CreateMandate, ParseMandate, Revoke
from control_plane.api.views import budget
from control_plane.context import get_context
from control_plane.errors import AppError, not_found
from control_plane.mandates import parser
from control_plane.mandates import service as mandates
from control_plane.mandates.schema import MandateTerms
from control_plane.models import Mandate, MerchantCatalog, Offer
from control_plane.security import CurrentPrincipal, Operator, Principal, ensure_step_up

router = APIRouter(prefix="/mandates", tags=["mandates"], dependencies=[Operator])


@router.post("/parse")
async def parse(body: ParseMandate) -> dict:
    """Text → draft + diff ("what you wrote → what the system understood"). Stores nothing."""
    async with db.session_scope() as s:
        known = [m.id for m in await mandates.known_merchants(s)]
        seen = set((await s.exec(select(Offer.category).distinct())).all())
        for catalog in (await s.exec(select(MerchantCatalog))).all():  # hosted CSV tags (ADR-0013)
            seen |= {row["category"] for row in catalog.rows_json}
    proposal = parser.extract(body.text, known)
    terms, notes = parser.validate(proposal, body.text, set(parser.CATEGORY_WORDS) | seen, known, clock.now())
    return {"terms": terms.model_dump(mode="json"), "diff": notes, "proposal": proposal}


def _raises_limits(current: MandateTerms, new: MandateTerms) -> bool:
    a, b = current.limits, new.limits
    return (
        b.monthly_cap > a.monthly_cap
        or b.per_order_cap > a.per_order_cap
        or b.approval_threshold > a.approval_threshold
        or bool(set(new.allowed_merchants) - set(current.allowed_merchants))
        or bool(set(new.allowed_categories) - set(current.allowed_categories))
        or bool(set(new.allowed_rails) - set(current.allowed_rails))  # a new rail widens the mandate
        or (new.rails.budget_usdc if new.rails else 0) > (current.rails.budget_usdc if current.rails else 0)
    )


@router.post("")
async def create(body: CreateMandate, who: Principal = CurrentPrincipal) -> dict:
    """Signing binds the card: 2FA is mandatory outside demo; widening needs step-up (ADR-0015)."""
    ctx = get_context()
    if who.kind == "session" and not who.has_totp and not ctx.settings.demo_mode:
        raise AppError(403, "mfa_required", "turn on two-factor authentication before linking a card")
    async with db.session_scope() as s:
        current = await mandates.active(s)
        if current is not None and _raises_limits(mandates.body_of(current).terms, body.terms):
            ensure_step_up(who)
        m, approval_url = await mandates.create_and_bind(ctx, s, body.terms)
        return {"mandate": mandates.summary(m), "approval_url": approval_url}


@router.post("/{pk}/binding/refresh")
async def refresh_binding(pk: int) -> dict:
    """Called when the owner returns from the bank page; re-reads the bank (never trusts the redirect)."""
    ctx = get_context()
    async with db.session_scope() as s:
        m = await s.get(Mandate, pk)
        if m is None:
            raise not_found("mandate")
        await mandates.finalize_binding(ctx, s, m)
        return {"mandate": mandates.summary(m)}


@router.get("/active")
async def active() -> dict:
    async with db.session_scope() as s:
        m = await mandates.active(s)
        return {"mandate": mandates.summary(m) if m else None, "budget": await budget(s)}


@router.post("/{pk}/revoke")
async def revoke(pk: int, body: Revoke) -> dict:
    ctx = get_context()
    async with db.session_scope() as s:
        m = await mandates.revoke(ctx, s, pk, body.reason)
        return {"mandate": mandates.summary(m)}
