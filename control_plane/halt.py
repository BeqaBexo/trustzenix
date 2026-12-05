"""The kill switch as every agent path sees it (spec §8, ADR-0029).

One question, asked by each piece of automatic work before it acts: has the company stopped its agent?
That covers the agent run, the journal's searches and watches, the live-source collection, the analyst, and
the purchases the agent queues for the Guard. A person's own actions are not blocked. Fail closed: if the
answer cannot be read, the work counts as stopped.
"""

from __future__ import annotations

import logging

from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import tenancy
from control_plane.models import KillSwitch

log = logging.getLogger("halt")


async def stopped(s: AsyncSession) -> bool:
    try:
        row = await s.get(KillSwitch, tenancy.require())
    except Exception:  # unknown state = stop
        log.exception("kill switch unreadable; treating the agent as stopped")
        return True
    return bool(row and row.engaged)
