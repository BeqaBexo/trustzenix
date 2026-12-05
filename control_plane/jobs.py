"""Background work across companies (ADR-0020 §1): one company at a time, each in its own context."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

from control_plane import db, tenancy

log = logging.getLogger("jobs")
T = TypeVar("T")


async def each_tenant(job: Callable[[], Awaitable[T]], name: str) -> dict[str, T]:
    """Run `job` once per active company; one company's failure never stops the others."""
    results: dict[str, T] = {}
    for tenant_id in await db.active_tenants():
        with tenancy.use(tenant_id):
            try:
                results[tenant_id] = await job()
            except Exception:
                log.exception("%s failed for %s", name, tenant_id)
    return results
