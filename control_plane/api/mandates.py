"""Mandates (spec §6, §8): parse (proposal only) → sign + bind card → active; revoke."""

from __future__ import annotations

from fastapi import APIRouter
from sqlmodel import select

from control_plane import clock, db
from control_plane.api.schemas import CreateMandate, ParseMandate, Revoke
from control_plane.api.views import budget
from control_plane.context import get_context
from control_plane.errors import AppError, not_found
from control_plane.mandates import cards, parser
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
        before = await mandates.active(s)
        old_pk = before.pk if before is not None else None
        await mandates.finalize_binding(ctx, s, m)
        view = mandates.summary(m)
    await cards.forget_old_card(ctx, old_pk, pk)  # after commit: the bank is never called inside a txn
    return {"mandate": view}


def _needs_second_factor(who: Principal) -> None:
    """Changing a payment card is a sensitive change: 2FA set up (outside demo) and confirmed just now."""
    if who.kind == "session" and not who.has_totp and not get_context().settings.demo_mode:
        raise AppError(403, "mfa_required", "turn on two-factor authentication before linking a card")
    ensure_step_up(who)


@router.post("/card/change")
async def change_card(who: Principal = CurrentPrincipal) -> dict:
    """Bind another TBC card: the same rules signed again; the old card works until the new one is in."""
    _needs_second_factor(who)
    return {"approval_url": await cards.change_tbc_card(get_context())}


@router.post("/card/flitt")
async def bind_flitt_card(who: Principal = CurrentPrincipal) -> dict:
    _needs_second_factor(who)
    return {"approval_url": await cards.start_flitt_binding(get_context())}


@router.post("/card/flitt/refresh")
async def refresh_flitt_card() -> dict:
    """Called on return from Flitt's page; reads Flitt's own status (never trusts the redirect)."""
    return {"state": await cards.finish_flitt_binding(get_context())}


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
