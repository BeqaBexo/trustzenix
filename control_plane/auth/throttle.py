"""Sign-in throttling (ADR-0015): 5 failures / 15 min per account and per IP → exponential lockout."""

from __future__ import annotations

import hashlib
from datetime import timedelta

from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock
from control_plane.models import AuthThrottle

WINDOW = timedelta(minutes=15)
MAX_FAILURES = 5
BASE_LOCK = timedelta(minutes=15)
MAX_LOCK = timedelta(hours=24)


def keys(email: str, ip: str | None) -> list[str]:
    """Hashed keys: the table never holds a raw email or IP."""
    out = ["acct:" + hashlib.sha256(email.encode()).hexdigest()[:40]]
    if ip:
        out.append("ip:" + hashlib.sha256(ip.encode()).hexdigest()[:40])
    return out


async def locked(s: AsyncSession, names: list[str]) -> bool:
    now = clock.now()
    for name in names:
        row = await s.get(AuthThrottle, name)
        if row and row.locked_until and row.locked_until > now:
            return True
    return False


async def fail(s: AsyncSession, names: list[str]) -> bool:
    """Count one failure on every key; True when this failure starts a lockout."""
    now, started = clock.now(), False
    for name in names:
        row = await s.get(AuthThrottle, name)
        if row is None:
            row = AuthThrottle(key=name, failures=0, window_start=now)
            s.add(row)
        if now - row.window_start > WINDOW:
            row.failures, row.window_start = 0, now
        row.failures += 1
        if row.failures >= MAX_FAILURES:
            row.locked_until = now + min(BASE_LOCK * (2**row.lockouts), MAX_LOCK)
            row.lockouts, row.failures, row.window_start, started = row.lockouts + 1, 0, now, True
    return started


async def clear(s: AsyncSession, name: str) -> None:
    row = await s.get(AuthThrottle, name)
    if row:
        row.failures, row.lockouts, row.locked_until = 0, 0, None
