"""Adapters for the identity ports: Argon2id, pyotp, Fernet + HMAC, the system clock, the audit chain."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import date, datetime
from typing import Any

from sqlalchemy import text
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, tenancy
from control_plane.audit import chain
from control_plane.auth import passwords, totp


class ArgonHasher:
    async def hash(self, password: str) -> str:
        return await passwords.hash_password(password)

    async def verify(self, stored: str | None, password: str) -> tuple[bool, str | None]:
        return await passwords.verify_password(stored, password)

    def policy_error(self, password: str, email: str, names: tuple[str, ...] = ()) -> str | None:
        if error := passwords.policy_error(password, email):
            return error
        lowered = password.casefold()
        if any(len(n) >= 3 and n.casefold() in lowered for n in names):
            return "password_has_name"
        return None

    async def hash_secret(self, secret: str) -> str:
        return await passwords.hash_secret(secret)

    async def verify_secret(self, stored: str, secret: str) -> bool:
        return await passwords.verify_secret(stored, secret)


class PyOtp:
    new_secret = staticmethod(totp.new_secret)
    provisioning_uri = staticmethod(totp.provisioning_uri)
    qr_data_uri = staticmethod(totp.qr_data_uri)
    match_step = staticmethod(totp.match_step)
    new_recovery_codes = staticmethod(totp.new_recovery_codes)
    normalise_recovery = staticmethod(totp.normalise_recovery)


class FernetCrypto:
    """Secrets at rest with the app's Fernet key; one-time codes as HMAC-SHA256
    (a 6-digit code's plain SHA-256
    could be reversed by trying all million values)."""

    def __init__(self, encrypt: Any, decrypt: Any, mac_key: str) -> None:
        self._encrypt, self._decrypt = encrypt, decrypt
        self._key = hashlib.sha256(("one-time-codes:" + mac_key).encode()).digest()

    def encrypt(self, text_: str) -> str:
        return str(self._encrypt(text_))

    def decrypt(self, token: str) -> str:
        return str(self._decrypt(token))

    def code_mac(self, purpose: str, user_id: str, code: str) -> str:
        message = f"{purpose}|{user_id}|{code}".encode()
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()

    def new_code(self) -> str:
        return f"{secrets.randbelow(1_000_000):06d}"


class SystemClock:
    def now(self) -> datetime:
        return clock.now()

    def today(self) -> date:
        return clock.local(clock.now()).date()


class ChainAudit:
    """Identity events go to the platform chain; company events to that company's chain, same transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self.s = session

    async def record(
        self, actor: str, event: str, payload: dict[str, Any], *, tenant_id: str | None = None
    ) -> None:
        if tenant_id is None or tenant_id == tenancy.current():
            await chain.append(self.s, actor, event, payload)
            return
        previous = tenancy.current() or ""
        await self._switch(tenant_id)  # RLS reads app.tenant_id: point it at the company for this one row
        try:
            with tenancy.use(tenant_id):
                await chain.append(self.s, actor, event, payload)
        finally:
            await self._switch(previous)

    async def _switch(self, tenant_id: str) -> None:
        await self.s.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})
