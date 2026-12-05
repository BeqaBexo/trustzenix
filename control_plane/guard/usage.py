"""How much of each 24-hour limit is used right now (settled in the last 24 h + open reservations). Read only;
shared by the Guard's limits endpoint and the home screen."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane.guard import limits_data
from control_plane.guard.domain.ledger import positions
from control_plane.industries import service as industry
from control_plane.journal import agent_settings
from control_plane.models import IndustryProfile, Tenant


async def usage(s: AsyncSession, tenant: Tenant, now: datetime) -> dict[str, Any]:
    ledger = await limits_data.ledger(s, now)
    live = [p for p in positions(ledger) if p.settled_at is None or p.settled_at >= now - timedelta(hours=24)]
    by_industry: dict[str, int] = {}
    for p in live:
        code = p.tags.get("industry", "")
        by_industry[code] = by_industry.get(code, 0) + p.amount_minor
    industries = []
    profile = await s.get(IndustryProfile, tenant.profile_code) if tenant.profile_code else None
    if profile is not None:
        cap = int((await industry.current(s, tenant, profile)).settings.get("industry_24h_limit_minor", 0))
        industries.append(
            {
                "code": profile.code,
                "used_minor": str(by_industry.get(profile.code, 0)),
                "limit_minor": str(cap),
            }
        )
    overall = int(await agent_settings.value(s, "global_24h_limit", 0))
    return {
        "currency": tenant.base_currency,
        "global": {"used_minor": str(sum(p.amount_minor for p in live)), "limit_minor": str(overall)},
        "industries": industries,
    }
