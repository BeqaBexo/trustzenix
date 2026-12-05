"""Test helpers for ADR-0021 accounts: an onboarded person with an authenticator, and two-step sign-in."""

from __future__ import annotations

from datetime import timedelta

import httpx
import pyotp
from sqlmodel import select

from control_plane import clock, db, tenancy
from control_plane.context import AppContext
from control_plane.models import Consent, User

PHONE = "+995555123456"


async def onboard(ctx: AppContext, email: str, *, phone: str = PHONE) -> str:
    """Finish onboarding for an existing account directly in the database; returns the TOTP secret."""
    secret = pyotp.random_base32()
    now = clock.now()
    with tenancy.use(None):
        async with db.session_scope() as s:
            user = (await s.exec(select(User).where(User.email == email))).one()
            user.first_name, user.last_name, user.account_type = "Nino", "Beridze", "company"
            user.phone_e164, user.phone_verified_at = phone, now
            user.totp_secret_enc, user.totp_enabled_at = ctx.encrypt(secret), now
            user.onboarding_step, user.onboarding_done_at = 8, now
            for kind in ("terms", "privacy"):
                s.add(Consent(user_id=user.id, kind=kind, doc_version="v0-draft", granted_at=now))
    return secret


def code(secret: str) -> str:
    """The next authenticator code: the clock moves one step so a code is never a replay."""
    clock.freeze(clock.now() + timedelta(seconds=30))
    return pyotp.TOTP(secret).at(clock.now())


async def sign_in(c: httpx.AsyncClient, email: str, password: str, secret: str) -> httpx.Response:
    first = await c.post("/auth/login", json={"email": email, "password": password})
    assert first.status_code == 200, first.text
    assert first.json()["next"] == "mfa"
    return await c.post("/auth/login/mfa", json={"code": code(secret)})


async def demo_sign_in(c: httpx.AsyncClient) -> None:
    started = await c.post("/auth/demo", json={})
    assert started.status_code == 200, started.text
    assert (await c.post("/auth/login/mfa", json={"code": "999999"})).status_code == 200


async def csrf(c: httpx.AsyncClient) -> dict[str, str]:
    return {"X-CSRF-Token": (await c.get("/auth/me")).json()["csrf_token"]}
