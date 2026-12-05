"""Live, read-only facts for ZenixBot. Whitelisted fields only: no secrets, card tokens, keys or shop text."""

from __future__ import annotations

from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock
from control_plane.api.views import budget, kill_switch_view
from control_plane.mandates import service as mandates
from control_plane.models import Approval, Run


async def gather(s: AsyncSession) -> dict[str, Any]:
    mandate = await mandates.active(s)
    terms = mandates.body_of(mandate).terms if mandate else None
    runs = (await s.exec(select(Run).order_by(col(Run.created_at).desc()).limit(5))).all()
    pending = (await s.exec(select(Approval).where(Approval.status == "pending"))).all()
    return {
        "budget": await budget(s),
        "agent_stopped": (await kill_switch_view(s))["engaged"],
        "mandate": {
            "version": mandate.version,
            "card": mandate.card_mask,
            "limits": terms.limits.model_dump(mode="json"),
            "categories": terms.allowed_categories,
            "valid_until": terms.valid_until.date().isoformat(),
        }
        if mandate and terms
        else None,
        "pending_approvals": len(pending),
        "recent_runs": [
            {
                "id": r.id,
                "status": r.status,
                "blocked_reason": r.blocked_reason,
                "at": clock.local(r.created_at).strftime("%d.%m %H:%M"),
            }
            for r in runs
        ],
    }
