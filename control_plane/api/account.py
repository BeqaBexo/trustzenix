"""Account overview (ADR-0007): business, plan entitlements, bound card and session — read-only data.
The personal account screen (ADR-0027 amendment) adds its content from the database and a profile edit.

One demo business without user accounts (spec §4.3): there is no password to change; access is the
ACCESS_CODE session. The card belongs to the mandate (§6.5), so changing it means signing a new mandate
version, never editing card data here.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from control_plane import db, tenancy
from control_plane.audit import chain
from control_plane.config import Settings
from control_plane.content import service as content
from control_plane.context import get_context
from control_plane.errors import AppError
from control_plane.identity import domain
from control_plane.identity.domain import IdentityError
from control_plane.mandates import service as mandates
from control_plane.models import Mandate, Membership, Plan, Tenant, User
from control_plane.security import CurrentPrincipal, Operator, Principal, access_code_required

router = APIRouter(tags=["account"], dependencies=[Operator])


class ProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    first_name: str = Field(max_length=80)
    last_name: str = Field(max_length=80)
    job_title: str | None = Field(default=None, max_length=20)


@router.get("/account/content")
async def account_content() -> dict[str, Any]:
    """The account screen's texts and tunables; loaded once per visit."""
    async with db.session_scope() as s:
        settings = await content.settings(s, "account")
        lists = await content.lists(s, "account")
        if not {"recent_items", "password_max_age_days"} <= settings.keys() or not lists.get("tabs"):
            raise AppError(503, "content_missing", "account settings are not in the database")
        return {
            "texts": await content.texts(s, "account"),
            "settings": settings,
            "lists": lists,
            "job_titles": list(domain.JOB_TITLES),
        }


@router.put("/account/profile")
async def save_profile(body: ProfileIn, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    """The signed-in person changes their own name and position in this company; audited. The e-mail is the
    sign-in and is not changed here."""
    if not who.user_id:
        raise AppError(403, "no_person", "only a signed-in person has a profile")
    try:
        first = domain.check_name(body.first_name, field="first_name")
        last = domain.check_name(body.last_name, field="last_name")
        job = domain.one_of(body.job_title, domain.JOB_TITLES, field="job_title") if body.job_title else None
    except IdentityError as exc:
        raise AppError(422, exc.code, "profile field is not valid") from exc
    async with db.session_scope() as s:
        user = await s.get(User, who.user_id)
        tenant = await s.get(Tenant, tenancy.require())
        if user is None or tenant is None:
            raise AppError(404, "not_found", "no such person")
        member = await s.get(Membership, (user.id, tenant.id))
        before = {"first_name": user.first_name, "last_name": user.last_name}
        user.first_name, user.last_name = first, last
        if member is not None:
            before["job_title"] = member.job_title
            member.job_title = job
        after = {"first_name": first, "last_name": last, "job_title": job}
        diff = {k: [before.get(k), v] for k, v in after.items() if before.get(k) != v}
        await chain.append(s, "human", "account.profile_changed", {"by": user.id, "diff": diff})
        return {"user": await _user(s, who, tenant)}


@router.get("/account")
async def account(who: Principal = CurrentPrincipal) -> dict[str, Any]:
    settings = get_context().settings
    async with db.session_scope() as s:
        tenant = await s.get(Tenant, tenancy.require())
        if tenant is None:
            raise AppError(409, "not_seeded", "run make seed first")
        plan = await s.get(Plan, tenant.plan_id)
        mandate = await mandates.active(s)
        return {
            "business": {
                "name_en": tenant.business,
                "name_ka": tenant.business_ka or tenant.business,
                "person": tenant.person,
                "role": tenant.role,
            },
            "user": await _user(s, who, tenant),
            "plan": {"id": plan.id, "name": plan.name, "limits": plan.limits_json} if plan else None,
            "card": _card(mandate, settings),
            "session": {"access_code_required": access_code_required(settings)},
        }


async def _user(s: Any, who: Principal, tenant: Tenant) -> dict[str, Any] | None:
    """The person signed in (not the company's contact): name, e-mail, job title; a demo visitor is marked."""
    if not who.user_id:
        return None
    user = await s.get(User, who.user_id)
    if user is None:
        return None
    member = await s.get(Membership, (user.id, tenant.id))
    name = " ".join(p for p in (user.first_name, user.last_name) if p) or None
    return {
        "name": name,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "lang": user.lang,
        "since": user.created_at,
        "email": None
        if tenant.is_demo
        else user.email,  # a demo visitor's address is a generated placeholder
        "job_title": member.job_title if member else None,
        "demo": tenant.is_demo,
    }


def _card(mandate: Mandate | None, settings: Settings) -> dict[str, Any] | None:
    if mandate is None or not mandate.card_mask:
        return None
    terms = mandates.body_of(mandate).terms
    return {
        "mask": mandate.card_mask,
        "provider": settings.payment_provider,
        "bound_until": terms.valid_until,
        "mandate_id": mandate.id,
        "mandate_version": mandate.version,
    }
