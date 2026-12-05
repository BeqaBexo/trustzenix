"""PostgreSQL adapter of the IdentityStore port: one AsyncSession = one unit of work."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock
from control_plane.auth import sessions, throttle
from control_plane.identity.ports import RecoveryMatcher
from control_plane.models import (
    Consent,
    DemoCompany,
    IndustryProfile,
    Membership,
    OneTimeCode,
    PlatformSetting,
    RecoveryCode,
    Tenant,
    User,
    UserSession,
)


class PgStore:
    def __init__(self, session: AsyncSession) -> None:
        self.s = session

    async def user_by_email(self, email: str) -> User | None:
        return (await self.s.exec(select(User).where(User.email == email))).first()

    async def user_by_id(self, user_id: str) -> User | None:
        return await self.s.get(User, user_id)

    async def user_by_google(self, sub: str) -> User | None:
        return (await self.s.exec(select(User).where(User.google_sub == sub))).first()

    async def phone_taken(self, phone: str, *, except_user: str) -> bool:
        found = await self.s.exec(
            select(User.id).where(
                User.phone_e164 == phone, col(User.phone_verified_at).is_not(None), User.id != except_user
            )
        )
        return found.first() is not None

    def add(self, row: Any) -> None:
        self.s.add(row)

    async def flush(self) -> None:
        await self.s.flush()

    async def profile(self, code: str) -> IndustryProfile | None:
        return await self.s.get(IndustryProfile, code)

    async def member_count(self, tenant_id: str) -> int:
        query = (
            select(func.count())
            .select_from(Membership)
            .where(Membership.tenant_id == tenant_id, Membership.status == "active")
        )
        return int((await self.s.exec(query)).one())

    async def demo_companies(self) -> list[DemoCompany]:
        query = select(DemoCompany).where(DemoCompany.show_in_demo).order_by(col(DemoCompany.sort))
        return list((await self.s.exec(query)).all())

    async def settings(self, prefix: str) -> dict[str, str]:
        rows = await self.s.exec(select(PlatformSetting).where(col(PlatformSetting.key).startswith(prefix)))
        return {r.key: r.value for r in rows}

    async def latest_code(self, user_id: str, purpose: str) -> OneTimeCode | None:
        query = (
            select(OneTimeCode)
            .where(OneTimeCode.user_id == user_id, OneTimeCode.purpose == purpose)
            .order_by(col(OneTimeCode.id).desc())
            .limit(1)
        )
        return (await self.s.exec(query)).first()

    async def codes_sent_since(self, user_id: str, purpose: str, since: datetime) -> int:
        query = select(func.count()).where(
            OneTimeCode.user_id == user_id,
            OneTimeCode.purpose == purpose,
            col(OneTimeCode.created_at) >= since,
        )
        return int((await self.s.exec(query)).one())

    async def consents(self, user_id: str) -> list[Consent]:
        return list((await self.s.exec(select(Consent).where(Consent.user_id == user_id))).all())

    async def membership(self, user_id: str) -> Membership | None:
        query = select(Membership).where(Membership.user_id == user_id).order_by(col(Membership.created_at))
        return (await self.s.exec(query)).first()

    async def companies(self, user_id: str) -> list[Tenant]:
        """Active memberships, oldest first (the order of the company switcher)."""
        query = (
            select(Tenant)
            .join(Membership, col(Membership.tenant_id) == Tenant.id)
            .where(Membership.user_id == user_id, Membership.status == "active")
            .order_by(col(Membership.created_at))
        )
        return list((await self.s.exec(query)).all())

    async def tenant(self, tenant_id: str) -> Tenant | None:
        return await self.s.get(Tenant, tenant_id)

    async def slug_taken(self, slug: str) -> bool:
        return (await self.s.exec(select(Tenant.id).where(Tenant.slug == slug))).first() is not None

    async def replace_recovery_codes(self, user_id: str, hashes: list[str]) -> None:
        for old in (await self.s.exec(select(RecoveryCode).where(RecoveryCode.user_id == user_id))).all():
            await self.s.delete(old)
        for code_hash in hashes:
            self.s.add(RecoveryCode(user_id=user_id, code_hash=code_hash))

    async def use_recovery_code(self, user_id: str, matches: RecoveryMatcher) -> bool:
        unused = await self.s.exec(
            select(RecoveryCode).where(RecoveryCode.user_id == user_id, col(RecoveryCode.used_at).is_(None))
        )
        for row in unused.all():
            if await matches(row.code_hash):
                row.used_at = clock.now()
                return True
        return False

    async def locked(self, keys: list[str]) -> bool:
        return await throttle.locked(self.s, keys)

    async def fail(self, keys: list[str]) -> bool:
        return await throttle.fail(self.s, keys)

    async def clear(self, key: str) -> None:
        await throttle.clear(self.s, key)

    async def new_session(
        self, user_id: str, stage: str, ip: str | None, ua: str | None
    ) -> tuple[str, UserSession]:
        return await sessions.create(self.s, user_id, stage=stage, ip=ip, ua=ua)

    async def rotate_session(self, old: UserSession, stage: str, *, step_up: bool) -> tuple[str, UserSession]:
        changes: dict[str, object] = {"stage": stage, "mfa_pending": stage == "mfa"}
        if step_up:
            changes["stepup_at"] = clock.now()
        return await sessions.rotate(self.s, old, **changes)
