"""The demo story (ADR-0028 §E): one click puts a sample purchase journal of the company's industry through
the real flow — catalogue search → analysis → automatic purchase → Guard → rail — with limits set so
the payment paths show: 0 paid at once, 110 the amount held + an SMS / e-mail approval,
120 waiting for the overall limit.
A person then rejects the 110 (313, the hold released), the waiting purchase pays itself, and a refund is
one click on a paid one.

Nothing here pays or decides: the story only writes the company's settings and a journal request through the
same services the screens use (validated, versioned, audited). The agent's workers do the rest, as always.
The story itself is data (`platform_settings` key `story.<PROFILE>`), and only a demo company may run it.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, tenancy
from control_plane.audit import chain
from control_plane.industries import service as industry
from control_plane.journal import agent_settings
from control_plane.journal import service as journal
from control_plane.journal.models import Request
from control_plane.models import IndustryProfile, PlatformSetting, Tenant


class StoryError(Exception):
    def __init__(self, status: int, code: str, errors: Any = None) -> None:
        super().__init__(code)
        self.status, self.code, self.errors = status, code, errors


async def script(s: AsyncSession, profile_code: str) -> dict[str, Any] | None:
    row = await s.get(PlatformSetting, f"story.{profile_code}")
    if row is None or not row.value.strip():
        return None
    try:
        return json.loads(row.value)
    except ValueError:
        return None  # a broken row is not a story (fail closed: nothing is written)


async def overview(s: AsyncSession) -> dict[str, Any]:
    tenant = await s.get(Tenant, tenancy.require())
    plot = await script(s, tenant.profile_code or "") if tenant else None
    started = []
    if plot:
        same = select(Request).where(Request.title == plot["request"]["title"]).order_by(col(Request.id))
        started = list((await s.exec(same)).all())
    return {
        "available": bool(plot and tenant and tenant.is_demo),
        "steps": (plot or {}).get("steps", []),
        "requests": [r.id for r in started],
    }


def _dates(plot: dict[str, Any]) -> dict[str, Any]:
    """Request date fields as days from today: `dates` {field: days}, or the older `need_by_days`."""
    dates = plot.get("dates")
    return dict(dates) if isinstance(dates, dict) else {"need_by": plot.get("need_by_days", 30)}


async def start(s: AsyncSession, user_id: str | None) -> int:
    """Settings for the story, then the sample journal request, submitted. Returns the request id."""
    tenant = await s.get(Tenant, tenancy.require())
    if tenant is None or not tenant.is_demo:
        raise StoryError(403, "demo_only")
    plot = await script(s, tenant.profile_code or "")
    profile = await s.get(IndustryProfile, tenant.profile_code or "")
    if plot is None or profile is None:
        raise StoryError(404, "no_story")
    today = clock.local(clock.now()).date()
    try:
        dates = {k: (today + timedelta(days=int(d))).isoformat() for k, d in _dates(plot).items()}
    except (TypeError, ValueError) as exc:
        raise StoryError(422, "story_invalid") from exc
    try:
        if plot.get("industry"):
            await industry.save(s, tenant, profile, plot["industry"], user_id)
        if plot.get("agent"):
            await agent_settings.save(s, tenant, plot["agent"], user_id)
        req = await journal.create_draft(
            s, tenant, dict(plot["request"]) | dates, plot.get("lines") or [], user_id
        )
        await journal.submit(s, req, user_id, today)
    except (industry.SettingsError, agent_settings.AgentSettingsError, journal.JournalError) as exc:
        errors = getattr(exc, "errors", None) or getattr(exc, "code", None)
        raise StoryError(422, "story_invalid", errors) from exc  # the whole story is rolled back
    await chain.append(s, "human", "story.started", {"request": req.id, "by": user_id})
    assert req.id is not None
    return req.id
