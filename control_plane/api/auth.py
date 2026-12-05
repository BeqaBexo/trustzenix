"""Accounts API (ADR-0015, ADR-0021): who am I, sign-out, step-up, 2FA, password, sessions, Google.

Sign-up, sign-in, the demo and onboarding live in `control_plane.identity`.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse

from control_plane import clock, db, tenancy
from control_plane.api.schemas import CodeIn, ForgotIn, NewPasswordIn, ResetIn, StepUpIn
from control_plane.audit import chain
from control_plane.auth import google, sessions
from control_plane.auth import service as accounts
from control_plane.config import Settings
from control_plane.context import get_context
from control_plane.errors import AppError
from control_plane.identity.infrastructure import senders
from control_plane.identity.infrastructure import web as identity_web
from control_plane.identity.infrastructure.store_pg import PgStore
from control_plane.identity.ports import Outbox
from control_plane.identity.use_cases import signin
from control_plane.identity.use_cases.companies import company_view
from control_plane.models import User, UserSession
from control_plane.ratelimit import limiter
from control_plane.security import (
    CurrentPrincipal,
    Principal,
    access_code_required,
    app_settings,
    clear_session_cookie,
    cookie_name,
    current_session,
    ensure_step_up,
    secure_cookies,
    set_session_cookie,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _ua(request: Request) -> str | None:
    return request.headers.get("user-agent")


@router.get("/me")
async def me(request: Request) -> dict:
    settings = app_settings()
    found = await current_session(request)
    base = {
        "demo_mode": settings.demo_mode and settings.payments_are_test,
        "access_code_required": access_code_required(settings),
        "payment_provider": settings.payment_provider,
        "google_login": google.provider(settings) is not None,
        "google_simulated": bool((p := google.provider(settings)) and p.simulated),
    }
    if found is None:
        return base | {"authenticated": False, "stage": None}
    row, user = found
    full = row.stage == "full"
    return base | {
        "authenticated": full,
        "stage": row.stage,  # mfa | onboarding | full (ADR-0021 §2)
        "mfa_pending": row.stage == "mfa",
        "demo_account": user.is_demo,  # the second step accepts 999999 here (and only here)
        "csrf_token": None if row.stage == "mfa" else row.csrf_token,
        "user": await _user_view(user) if full else None,
        "step_up_fresh": sessions.fresh_step_up(row),
    }


async def _user_view(user: User) -> dict:
    with tenancy.use(None):
        async with db.session_scope() as s:
            mine = [company_view(t, user.tenant_id) for t in await PgStore(s).companies(user.id)]
    company = next((c for c in mine if c["current"]), None)
    return {
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "lang": user.lang,
        "is_demo": user.is_demo,
        "has_password": user.password_hash is not None,
        "totp": user.totp_enabled_at is not None,
        "password_changed_at": user.password_changed_at,
        "company": company,  # the one used last; the UI's URL (/c/{slug}) may pick another
        "companies": mine,
    }


@router.post("/logout")
async def logout(request: Request, response: Response) -> dict:
    async with db.session_scope() as s:
        row = await sessions.load(s, request.cookies.get(cookie_name(app_settings())))
        if row is not None:
            row.revoked_at = clock.now()
            await chain.append(s, "human", "auth.signed_out", {"user": row.user_id})
    clear_session_cookie(response, app_settings())
    return {"ok": True}


@router.post("/step-up")
@limiter.limit("10/minute")
async def step_up(
    request: Request, body: StepUpIn, response: Response, who: Principal = CurrentPrincipal
) -> dict:
    if who.session_hash is None:
        return {"ok": True}
    async with db.session_scope() as s:
        row = await s.get(UserSession, who.session_hash)
        assert row is not None
        done = await accounts.step_up(s, row, body.code, body.password)
    if done is None:
        raise accounts.BAD_CODE
    set_session_cookie(response, app_settings(), done[0])
    return {"ok": True}


# ── 2FA ────────────────────────────────────────────────────────────────────────────────────────────────
async def _user(who: Principal) -> str:
    if who.user_id is None:
        raise AppError(400, "session_required", "this needs a signed-in user")
    return who.user_id


@router.post("/totp/begin")
async def totp_begin(who: Principal = CurrentPrincipal) -> dict:
    ensure_step_up(who)
    async with db.session_scope() as s:
        user = await s.get(User, await _user(who))
        assert user is not None
        return await accounts.totp_begin(get_context(), user)


@router.post("/totp/confirm")
async def totp_confirm(body: CodeIn, who: Principal = CurrentPrincipal) -> dict:
    async with db.session_scope() as s:
        user = await s.get(User, await _user(who))
        assert user is not None
        return {"recovery_codes": await accounts.totp_confirm(get_context(), s, user, body.code)}


@router.post("/totp/disable")
async def totp_disable(who: Principal = CurrentPrincipal) -> dict:
    ensure_step_up(who)
    if not app_settings().demo_mode:
        raise AppError(409, "totp_required", "two-factor authentication cannot be turned off for an owner")
    async with db.session_scope() as s:
        user = await s.get(User, await _user(who))
        assert user is not None
        await accounts.totp_disable(s, user)
    return {"ok": True}


@router.post("/recovery-codes")
async def recovery_codes(who: Principal = CurrentPrincipal) -> dict:
    ensure_step_up(who)
    async with db.session_scope() as s:
        user = await s.get(User, await _user(who))
        assert user is not None
        if user.totp_enabled_at is None:
            raise AppError(409, "totp_off", "turn on two-factor authentication first")
        codes = await accounts.new_recovery_codes(s, user)
        await chain.append(s, "human", "auth.recovery_codes_renewed", {"user": user.id})
        return {"recovery_codes": codes}


# ── password ───────────────────────────────────────────────────────────────────────────────────────────
@router.post("/password")
async def change_password(body: NewPasswordIn, who: Principal = CurrentPrincipal) -> dict:
    ensure_step_up(who)
    async with db.session_scope() as s:
        user = await s.get(User, await _user(who))
        assert user is not None
        revoked = await accounts.set_password(s, user, body.password, keep_session=who.session_hash)
    return {"ok": True, "sessions_revoked": revoked}


@router.post("/password/forgot")
@limiter.limit("5/minute")
async def forgot(request: Request, body: ForgotIn) -> dict:
    outbox = Outbox()
    with tenancy.use(None):
        async with db.session_scope() as s:
            await accounts.request_reset(get_context(), s, body.email, outbox)
    await senders.flush(outbox, app_settings())  # after commit
    return {"ok": True}  # same answer whether or not the account exists


@router.post("/password/reset")
@limiter.limit("10/minute")
async def reset(request: Request, body: ResetIn) -> dict:
    async with db.session_scope() as s:
        await accounts.reset_password(s, body.token, body.password)
    return {"ok": True}


# ── sessions ───────────────────────────────────────────────────────────────────────────────────────────
@router.get("/sessions")
async def list_sessions(who: Principal = CurrentPrincipal) -> dict:
    async with db.session_scope() as s:
        rows = await sessions.active_for(s, await _user(who))
        return {
            "sessions": [
                {
                    "id": r.id_hash[:16],
                    "current": r.id_hash == who.session_hash,
                    "created_at": r.created_at,
                    "last_seen_at": r.last_seen_at,
                    "ip": r.ip,
                    "user_agent": r.user_agent,
                }
                for r in rows
            ]
        }


@router.post("/sessions/{short_id}/revoke")
async def revoke_session(short_id: str, who: Principal = CurrentPrincipal) -> dict:
    ensure_step_up(who)
    async with db.session_scope() as s:
        for r in await sessions.active_for(s, await _user(who)):
            if r.id_hash.startswith(short_id[:16]) and len(short_id) >= 16 and r.id_hash != who.session_hash:
                r.revoked_at = clock.now()
                await chain.append(s, "human", "auth.session_revoked", {"user": r.user_id})
                return {"ok": True}
    raise AppError(404, "not_found", "session not found")


@router.post("/sessions/revoke-others")
async def revoke_others(who: Principal = CurrentPrincipal) -> dict:
    ensure_step_up(who)
    async with db.session_scope() as s:
        count = await sessions.revoke_all(s, await _user(who), keep=who.session_hash)
        await chain.append(s, "human", "auth.sessions_revoked", {"user": who.user_id, "count": count})
    return {"ok": True, "revoked": count}


# ── Google (ADR-0018) ──────────────────────────────────────────────────────────────────────────────────
def _to_login(settings: Settings, query: str) -> RedirectResponse:
    res = RedirectResponse(f"{settings.public_base_url.rstrip('/')}/login?{query}", status_code=303)
    res.delete_cookie(google.FLOW_COOKIE, path="/")
    return res


@router.get("/google/start")
@limiter.limit("20/minute")
async def google_start(request: Request) -> RedirectResponse:
    settings = app_settings()
    p = google.provider(settings)
    if p is None:
        return _to_login(settings, "google=off")
    flow = google.start(settings, p)
    res = RedirectResponse(flow.url, status_code=303)
    res.set_cookie(
        google.FLOW_COOKIE,
        flow.cookie,
        max_age=google.FLOW_TTL_S,
        httponly=True,
        samesite="lax",  # sent on Google's top-level redirect back to us
        secure=secure_cookies(settings),
        path="/",
    )
    return res


@router.get("/google/callback")
@limiter.limit("20/minute")
async def google_callback(
    request: Request, code: str = "", state: str = "", error: str = ""
) -> RedirectResponse:
    settings = app_settings()
    p = google.provider(settings)
    if p is None or error or not code:
        return _to_login(settings, "google=cancelled")
    try:
        nonce, verifier = google.read_flow(request.cookies.get(google.FLOW_COOKIE), state)
        claims = await google.exchange(settings, p, code, verifier)  # no DB transaction is open here
        email = google.verified_email(claims, p, nonce)
    except AppError as exc:
        return _to_login(settings, f"google={'expired' if exc.code == 'google_state' else 'failed'}")
    if not google.allowed(settings, email):
        async with db.session_scope() as s:
            await chain.append(s, "firewall", "auth.google_refused", {"domain": email.split("@")[-1]})
        return _to_login(settings, "google=not_allowed")
    try:
        out = await identity_web.run(
            lambda d: signin.SignInWithGoogle(d)(
                str(claims.get("sub", "")),
                email,
                str(claims.get("given_name", "")),
                str(claims.get("family_name", "")),
                _ip(request),
                _ua(request),
            )
        )
    except AppError as exc:
        return _to_login(
            settings, "google=link_required" if exc.code == "google_link_required" else "google=failed"
        )
    res = _to_login(settings, f"next={out.next}")
    if out.token:
        set_session_cookie(res, settings, out.token)
    return res
