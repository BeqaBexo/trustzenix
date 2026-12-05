"""A person's companies (ADR-0020 §3, ADR-0021 §6): list, switch, add one more. Every member is a manager."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from control_plane.identity import domain
from control_plane.identity.domain import IdentityError
from control_plane.identity.ports import Deps
from control_plane.identity.use_cases.common import Outcome
from control_plane.identity.use_cases.onboarding import apply_details, new_company
from control_plane.models import Tenant, User


def company_view(tenant: Tenant, current: str | None) -> dict[str, Any]:
    return {
        "slug": tenant.slug,
        "name": tenant.business,
        "name_ka": tenant.business_ka or tenant.business,
        "kind": tenant.kind,
        "verified": tenant.status == "verified",
        "is_demo": tenant.is_demo,
        "profile": tenant.profile_code,
        "website": tenant.website,
        "expires_at": tenant.expires_at,
        "current": tenant.id == current,
    }


@dataclass
class SwitchCompany:
    """Remember the company the person works in now; only one they are a member of."""

    deps: Deps

    async def __call__(self, user: User, slug: str) -> Outcome:
        d = self.deps
        tenant = next((t for t in await d.store.companies(user.id) if t.slug == slug), None)
        if tenant is None:
            raise IdentityError("tenant_not_found", 404)
        if tenant.id != user.tenant_id:
            user.tenant_id = tenant.id
            await d.audit.record("human", "company.switched", {"user": user.id}, tenant_id=tenant.id)
        return Outcome(data={"company": company_view(tenant, tenant.id)})


@dataclass
class AddCompany:
    """One more company for a person who already finished onboarding (the same KYB questions)."""

    deps: Deps

    async def __call__(self, user: User, form: dict[str, Any]) -> Outcome:
        d = self.deps
        if user.is_demo:
            raise IdentityError("demo_restricted", 403)
        if user.onboarding_done_at is None:
            raise IdentityError("onboarding_incomplete", 409)
        details = domain.company_details(form)
        tenant = await new_company(d, user, details.name, details.job_title)
        tenant.kind = "company"
        apply_details(tenant, details, d.clock.now())
        await d.audit.record("human", "company.created", {"user": user.id}, tenant_id=tenant.id)
        return Outcome(data={"company": company_view(tenant, tenant.id)})


@dataclass
class ShowOrganization:
    """One company's profile page, members only (anyone else: tenant_not_found, as if it did not exist)."""

    deps: Deps

    async def __call__(self, user: User, slug: str) -> Outcome:
        d = self.deps
        tenant = next((t for t in await d.store.companies(user.id) if t.slug == slug), None)
        if tenant is None:
            raise IdentityError("tenant_not_found", 404)
        profile = await d.store.profile(tenant.profile_code) if tenant.profile_code else None
        details = {
            "legal_form": tenant.legal_form,
            "id_code": tenant.id_code,
            "legal_address": tenant.legal_address,
            "industry": tenant.industry,
            "size_band": tenant.size_band,
            "base_currency": tenant.base_currency,
            "timezone": tenant.timezone,
            "plan": tenant.plan_id,
            "status": tenant.status,
            "created_at": tenant.created_at,
            "members": await d.store.member_count(tenant.id),
            "profile": None
            if profile is None
            else {
                "code": profile.code,
                "name_ka": profile.name_ka,
                "name_en": profile.name_en,
                "lifecycle": profile.lifecycle,
            },
        }
        return Outcome(data={"company": company_view(tenant, user.tenant_id) | details})
