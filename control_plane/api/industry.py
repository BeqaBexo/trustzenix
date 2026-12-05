"""The Industry page (spec v2.1 §4, §11.1 screen 4): the current company's industry profile and settings.
Editing saves a new version after the plugin's validation; a sensitive change: needs a fresh second factor."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from control_plane import db, tenancy
from control_plane.errors import AppError
from control_plane.industries import service
from control_plane.models import IndustryProfile, Tenant
from control_plane.security import CurrentPrincipal, Operator, Principal, ensure_step_up

router = APIRouter(tags=["industry"], dependencies=[Operator])


class SettingsIn(BaseModel):
    changes: dict[str, Any] = Field(min_length=1, max_length=40)


async def _load(s: Any) -> tuple[Tenant, IndustryProfile]:
    tenant_id = tenancy.current()
    tenant = await s.get(Tenant, tenant_id) if tenant_id else None
    profile = await s.get(IndustryProfile, tenant.profile_code) if tenant and tenant.profile_code else None
    if tenant is None or profile is None:
        raise AppError(404, "no_industry", "this company has no industry profile yet")
    return tenant, profile


def _view(
    tenant: Tenant, profile: IndustryProfile, params: list[Any], now: service.Current
) -> dict[str, Any]:
    template = dict(profile.template_json)
    template["fields"] = service.fields(params, now.settings)
    template["limit_24h_minor"] = now.settings.get(
        "industry_24h_limit_minor", template.get("limit_24h_minor")
    )
    return {
        "company": {
            "slug": tenant.slug,
            "name": tenant.business,
            "name_ka": tenant.business_ka or tenant.business,
        },
        "profile": {
            "code": profile.code,
            "name_ka": profile.name_ka,
            "name_en": profile.name_en,
            "lifecycle": profile.lifecycle,
            "version": now.version,
        },
        "base_currency": tenant.base_currency,
        "active": True,  # the Active switch arrives with the Guard Service (phase 5)
        "template": template,
    }


@router.get("/industry")
async def current_industry() -> dict[str, Any]:
    async with db.session_scope() as s:
        tenant, profile = await _load(s)
        params = await service.dictionary(s, profile)
        now = await service.current(s, tenant, profile)
    return _view(tenant, profile, params, now)


@router.put("/industry/settings")
async def save_settings(body: SettingsIn, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    ensure_step_up(who)
    try:
        async with db.session_scope() as s:
            tenant, profile = await _load(s)
            now = await service.save(s, tenant, profile, body.changes, who.user_id)
            params = await service.dictionary(s, profile)
    except service.SettingsError as exc:
        raise AppError(422, "invalid_settings", "the settings were not saved", errors=exc.errors) from exc
    return _view(tenant, profile, params, now)
