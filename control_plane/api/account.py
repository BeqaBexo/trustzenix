"""Account overview (ADR-0007): business, plan entitlements, bound card and session — read-only data.

One demo business without user accounts (spec §4.3): there is no password to change; access is the
ACCESS_CODE session. The card belongs to the mandate (§6.5), so changing it means signing a new mandate
version, never editing card data here.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from control_plane import db, tenancy
from control_plane.config import Settings
from control_plane.context import get_context
from control_plane.errors import AppError
from control_plane.mandates import service as mandates
from control_plane.models import Mandate, Plan, Tenant
from control_plane.security import Operator, access_code_required

router = APIRouter(tags=["account"], dependencies=[Operator])


@router.get("/account")
async def account() -> dict[str, Any]:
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
            "plan": {"id": plan.id, "name": plan.name, "limits": plan.limits_json} if plan else None,
            "card": _card(mandate, settings),
            "session": {"access_code_required": access_code_required(settings)},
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
