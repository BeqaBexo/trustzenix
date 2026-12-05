"""Hourly purge of visitors' demo companies older than 24 hours (ADR-0021 §3)."""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import text

from control_plane import clock, db, tenancy

log = logging.getLogger("identity.cleanup")
EVERY_S = 3600


async def purge_once() -> int:
    """Deletes expired demo companies whole (a SECURITY DEFINER function: the app role may run only this)."""
    with tenancy.use(None):
        async with db.session_scope() as s:
            found = await s.exec(text("SELECT purge_expired_demos(:at)"), params={"at": clock.now()})  # type: ignore[call-overload]
            count = int(found.scalar_one())
    if count:
        log.info("purged %d expired demo companies", count)
    return count


async def run_forever() -> None:
    while True:
        try:
            await purge_once()
        except Exception:
            log.exception("demo purge failed; trying again in an hour")
        await asyncio.sleep(EVERY_S)
