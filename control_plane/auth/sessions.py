"""Server-side sessions (ADR-0015): random 256-bit id, only its SHA-256 stored; idle + absolute expiry."""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock
from control_plane.models import UserSession

IDLE = timedelta(minutes=30)
ABSOLUTE = timedelta(hours=12)
MFA_PENDING_TTL = timedelta(minutes=5)
STEP_UP_WINDOW = timedelta(minutes=5)
_TOUCH_EVERY = timedelta(seconds=60)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create(
    s: AsyncSession,
    user_id: str,
    *,
    mfa_pending: bool = False,
    stage: str | None = None,
    ip: str | None = None,
    ua: str | None = None,
) -> tuple[str, UserSession]:
    """`stage`: mfa (only the second step) | onboarding (only onboarding) | full (ADR-0021 §2)."""
    stage = stage or ("mfa" if mfa_pending else "full")
    mfa_pending = stage == "mfa"
    token, now = secrets.token_urlsafe(32), clock.now()
    row = UserSession(
        id_hash=digest(token),
        user_id=user_id,
        csrf_token=secrets.token_urlsafe(32),
        mfa_pending=mfa_pending,
        stage=stage,
        created_at=now,
        last_seen_at=now,
        expires_at=now + (MFA_PENDING_TTL if mfa_pending else ABSOLUTE),
        ip=ip,
        user_agent=(ua or "")[:200] or None,
    )
    s.add(row)
    return token, row


def alive(row: UserSession) -> bool:
    now = clock.now()
    return row.revoked_at is None and now < row.expires_at and now < row.last_seen_at + IDLE


async def load(s: AsyncSession, token: str | None) -> UserSession | None:
    if not token or len(token) > 100:
        return None
    row = await s.get(UserSession, digest(token))
    if row is None or not alive(row):
        return None
    if clock.now() - row.last_seen_at > _TOUCH_EVERY:
        row.last_seen_at = clock.now()
    return row


async def rotate(s: AsyncSession, old: UserSession, **changes: object) -> tuple[str, UserSession]:
    """New id (and CSRF token) for the same login; the absolute expiry stays anchored to the login."""
    token, row = await create(s, old.user_id, ip=old.ip, ua=old.user_agent)
    row.created_at, row.stepup_at = old.created_at, old.stepup_at
    row.expires_at = old.created_at + ABSOLUTE if not old.mfa_pending else clock.now() + ABSOLUTE
    for name, value in changes.items():
        setattr(row, name, value)
    old.revoked_at = clock.now()
    return token, row


def fresh_step_up(row: UserSession) -> bool:
    return row.stepup_at is not None and clock.now() - row.stepup_at <= STEP_UP_WINDOW


async def revoke_all(s: AsyncSession, user_id: str, *, keep: str | None = None) -> int:
    rows = (
        await s.exec(
            select(UserSession).where(UserSession.user_id == user_id, col(UserSession.revoked_at).is_(None))
        )
    ).all()
    count = 0
    for row in rows:
        if row.id_hash != keep:
            row.revoked_at, count = clock.now(), count + 1
    return count


async def active_for(s: AsyncSession, user_id: str) -> list[UserSession]:
    rows = (
        await s.exec(
            select(UserSession)
            .where(UserSession.user_id == user_id, col(UserSession.revoked_at).is_(None))
            .order_by(col(UserSession.last_seen_at).desc())
        )
    ).all()
    return [r for r in rows if alive(r) and r.stage == "full"]
