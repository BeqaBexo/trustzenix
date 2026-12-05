"""Account flows (ADR-0015): step-up, 2FA enrolment, password change/reset. Sign-in: `control_plane.identity`.

Every function takes an open session and only touches the database; the caller owns the transaction.
Failures that must be remembered (throttle counters, audit) are committed by the caller before it raises.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import timedelta

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock
from control_plane.audit import chain
from control_plane.auth import passwords, sessions, throttle, totp
from control_plane.context import AppContext
from control_plane.errors import AppError
from control_plane.identity import settings as conf
from control_plane.identity.domain import DEMO_CODE, DemoRule
from control_plane.identity.ports import Outbox
from control_plane.models import AuthToken, PlatformSetting, RecoveryCode, User, UserSession

log = logging.getLogger("auth")
BAD_CREDENTIALS = AppError(401, "bad_credentials", "email or password is incorrect")
TOKEN_TTL = {"reset_password": timedelta(minutes=20), "verify_email": timedelta(minutes=30)}


def normalise_email(email: str) -> str:
    return email.strip().casefold()


def has_factor(user: User) -> bool:
    return user.totp_enabled_at is not None or user.password_hash is not None


async def by_email(s: AsyncSession, email: str) -> User | None:
    return (await s.exec(select(User).where(User.email == normalise_email(email)))).first()


async def _second_factor(s: AsyncSession, user: User, code: str) -> str | None:
    """'demo' | 'totp' | 'recovery' | None. TOTP steps cannot be replayed; recovery codes are single use."""
    from control_plane.context import get_context

    settings = get_context().settings
    row = await s.get(PlatformSetting, "auth.demo_code")
    demo_code = conf.code(row.value) if row else DEMO_CODE
    if DemoRule(settings.demo_mode, user.is_demo, settings.payments_are_test, demo_code).allows(code):
        return "demo"  # ADR-0021 §3: a demo account, demo mode and test payments, all three
    if user.is_demo or user.totp_secret_enc is None:
        return None

    secret = get_context().decrypt(user.totp_secret_enc)
    step = totp.match_step(secret, code, user.totp_last_step)
    if step is not None:
        user.totp_last_step = step
        return "totp"
    wanted = totp.normalise_recovery(code)
    if len(wanted) != 11:
        return None
    unused = (
        await s.exec(
            select(RecoveryCode).where(RecoveryCode.user_id == user.id, col(RecoveryCode.used_at).is_(None))
        )
    ).all()
    for rc in unused:
        if await passwords.verify_secret(rc.code_hash, wanted):
            rc.used_at = clock.now()
            await chain.append(s, "human", "auth.recovery_code_used", {"user": user.id})
            return "recovery"
    return None


BAD_CODE = AppError(401, "bad_code", "the code is not valid")


async def step_up(
    s: AsyncSession, current: UserSession, code: str | None, password: str | None
) -> tuple[str, UserSession] | None:
    """TOTP when enabled, otherwise the password. Rotates the session id; None = failure recorded."""
    user = await s.get(User, current.user_id)
    assert user is not None
    names = throttle.keys(user.email, current.ip)
    if await throttle.locked(s, names):
        raise AppError(429, "login_locked", "too many attempts; try again later")
    if user.totp_enabled_at is not None or user.is_demo:
        ok = bool(code) and await _second_factor(s, user, code or "") is not None
    else:
        ok = bool(password) and (await passwords.verify_password(user.password_hash, password or ""))[0]
    if not ok:
        await throttle.fail(s, names)
        await chain.append(s, "system", "auth.step_up_failed", {"user": user.id})
        return None
    token, row = await sessions.rotate(s, current, stepup_at=clock.now())
    await chain.append(s, "human", "auth.step_up", {"user": user.id})
    return token, row


# ── 2FA enrolment ──────────────────────────────────────────────────────────────────────────────────────
async def totp_begin(ctx: AppContext, user: User) -> dict:
    if user.totp_enabled_at is not None:
        raise AppError(409, "totp_already_on", "two-factor authentication is already on")
    secret = totp.new_secret()
    user.totp_secret_enc, user.totp_last_step = ctx.encrypt(secret), None
    uri = totp.provisioning_uri(secret, user.email)
    return {"secret": secret, "uri": uri, "qr_data_uri": totp.qr_data_uri(uri)}


async def totp_confirm(ctx: AppContext, s: AsyncSession, user: User, code: str) -> list[str]:
    if user.totp_secret_enc is None or user.totp_enabled_at is not None:
        raise AppError(409, "totp_not_started", "start the two-factor setup first")
    step = totp.match_step(ctx.decrypt(user.totp_secret_enc), code, None)
    if step is None:
        raise AppError(401, "bad_code", "the code is not valid")
    user.totp_enabled_at, user.totp_last_step = clock.now(), step
    codes = await new_recovery_codes(s, user)
    await chain.append(s, "human", "auth.totp_enabled", {"user": user.id})
    return codes


async def new_recovery_codes(s: AsyncSession, user: User) -> list[str]:
    for old in (await s.exec(select(RecoveryCode).where(RecoveryCode.user_id == user.id))).all():
        await s.delete(old)
    codes = totp.new_recovery_codes()
    for code in codes:
        s.add(
            RecoveryCode(
                user_id=user.id, code_hash=await passwords.hash_secret(totp.normalise_recovery(code))
            )
        )
    return codes


async def totp_disable(s: AsyncSession, user: User) -> None:
    user.totp_secret_enc, user.totp_enabled_at, user.totp_last_step = None, None, None
    for old in (await s.exec(select(RecoveryCode).where(RecoveryCode.user_id == user.id))).all():
        await s.delete(old)
    await chain.append(s, "human", "auth.totp_disabled", {"user": user.id})


# ── passwords ──────────────────────────────────────────────────────────────────────────────────────────
async def set_password(s: AsyncSession, user: User, password: str, *, keep_session: str | None) -> int:
    if error := passwords.policy_error(password, user.email):
        raise AppError(422, error, "this password is not allowed")
    user.password_hash, user.password_changed_at = await passwords.hash_password(password), clock.now()
    revoked = await sessions.revoke_all(s, user.id, keep=keep_session)
    await chain.append(s, "human", "auth.password_changed", {"user": user.id, "sessions_revoked": revoked})
    return revoked


def _token_sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def issue_token(s: AsyncSession, user: User, purpose: str) -> str:
    token = secrets.token_urlsafe(32)
    s.add(
        AuthToken(
            token_sha256=_token_sha(token),
            user_id=user.id,
            purpose=purpose,
            expires_at=clock.now() + TOKEN_TTL[purpose],
        )
    )
    return token


async def use_token(s: AsyncSession, token: str, purpose: str) -> User:
    row = await s.get(AuthToken, _token_sha(token[:100]))
    if row is None or row.purpose != purpose or row.used_at is not None or clock.now() > row.expires_at:
        raise AppError(400, "token_invalid", "this link is invalid, used or expired")
    row.used_at = clock.now()
    user = await s.get(User, row.user_id)
    assert user is not None
    return user


async def request_reset(ctx: AppContext, s: AsyncSession, email: str, outbox: Outbox) -> None:
    """Always the same answer; a link is mailed (after commit) only when the account exists."""
    user = await by_email(s, email)
    if user is None or user.is_demo:
        return
    token = await issue_token(s, user, "reset_password")
    url = f"{ctx.settings.public_base_url.rstrip('/')}/reset-password?token={token}"
    outbox.email(user.email, "reset_link", user.lang, url=url)
    await chain.append(s, "system", "auth.reset_requested", {"user": user.id})


async def reset_password(s: AsyncSession, token: str, password: str) -> None:
    user = await use_token(s, token, "reset_password")
    await set_password(s, user, password, keep_session=None)  # every session is revoked
    await chain.append(s, "human", "auth.password_reset", {"user": user.id})


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:1]}•••@{domain}" if domain else "•••"
