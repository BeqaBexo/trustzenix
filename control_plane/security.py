"""API access control (spec §8, §11, §14.3; accounts: ADR-0015).

- Scripts/tests: `Authorization: Bearer <OPERATOR_TOKEN>`.
- Browser UI: a server-side session (`user_sessions`, only the id's SHA-256 stored) in an HttpOnly cookie.
  Unsafe requests must carry the session's synchronizer token in `X-CSRF-Token`.
- Sensitive changes need a fresh step-up (TOTP, or the password without 2FA) within 5 minutes.
- Money-moving POSTs require an `Idempotency-Key`; the stored response is replayed for the same key.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from fastapi import Depends, Header, Request, Response
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, db, tenancy
from control_plane.auth import sessions
from control_plane.canonical import canonical_json
from control_plane.config import Settings, get_settings
from control_plane.errors import AppError
from control_plane.models import IdempotencyKey, Membership, Tenant, User, UserSession

log = logging.getLogger("security")
_runtime_secrets: dict[str, str] = {}
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


def app_settings() -> Settings:
    """The running app's settings (the composition root's), falling back to the environment."""
    from control_plane.context import _current

    return _current.settings if _current is not None else get_settings()


def secret(settings: Settings, name: str) -> str:
    """Configured secret, or a random per-process one in development (logged once, never the value)."""
    value = getattr(settings, name).get_secret_value()
    if value:
        return value
    if name not in _runtime_secrets:
        _runtime_secrets[name] = secrets.token_urlsafe(32)
        log.warning("%s is not set; using a random value for this process", name.upper())
    return _runtime_secrets[name]


def secure_cookies(settings: Settings) -> bool:
    return settings.public_base_url.startswith("https")


def cookie_name(settings: Settings) -> str:
    """`__Host-` needs Secure, which browsers drop on plain http://localhost (ADR-0015 §4)."""
    return "__Host-tzx_session" if secure_cookies(settings) else "tzx_session"


def set_session_cookie(response: Response, settings: Settings, token: str) -> None:
    """A browser-session cookie (no Max-Age/Expires): closing the browser signs the person out. The server
    still ends the session after `sessions.IDLE` idle or `sessions.ABSOLUTE` in all (ADR-0015 amendment)."""
    response.set_cookie(
        cookie_name(settings),
        token,
        httponly=True,
        samesite="lax",
        secure=secure_cookies(settings),
        path="/",
    )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(cookie_name(settings), path="/", secure=secure_cookies(settings), httponly=True)


@dataclass(frozen=True)
class Principal:
    kind: str  # operator_token | session
    user_id: str | None = None
    session_hash: str | None = None
    step_up_fresh: bool = False
    has_totp: bool = False
    has_factor: bool = False


async def current_session(request: Request) -> tuple[UserSession, User] | None:
    token = request.cookies.get(cookie_name(app_settings()))
    async with db.session_scope() as s:
        row = await sessions.load(s, token)
        if row is None:
            return None
        user = await s.get(User, row.user_id)
        return (row, user) if user else None


async def _operator_tenant(x_tenant: str | None) -> str:
    """Scripts name the company (`X-Tenant: <slug or id>`); with exactly one company it may be omitted."""
    with tenancy.use(None):
        async with db.session_scope() as s:
            if x_tenant:
                found = (
                    await s.exec(select(Tenant).where(or_(Tenant.slug == x_tenant, Tenant.id == x_tenant)))
                ).first()
                if found is None:
                    raise AppError(404, "tenant_not_found", "no such company")
                return found.id
            ids = (await s.exec(select(Tenant.id).limit(2))).all()
    if len(ids) != 1:
        raise AppError(400, "tenant_required", "several companies exist: send X-Tenant")
    return ids[0]


async def member_tenant(user: User, wanted: str | None) -> str:
    """The company this person acts for: `X-Tenant` (the slug in the UI's URL) or the last one used, and
    only if they are an active member (ADR-0020 §3, ADR-0021 §6). Someone else's company looks like none.
    """
    ref = wanted or user.tenant_id
    if not ref:
        raise AppError(409, "no_company", "finish onboarding or join a company first")
    with tenancy.use(None):
        async with db.session_scope() as s:
            query = (
                select(Tenant)
                .join(Membership, col(Membership.tenant_id) == Tenant.id)
                .where(
                    Membership.user_id == user.id,
                    Membership.status == "active",
                    or_(Tenant.slug == ref, Tenant.id == ref),
                )
            )
            tenant = (await s.exec(query)).first()
    if tenant is None:
        raise AppError(404, "tenant_not_found", "no such company")
    if tenant.is_demo and tenant.expires_at is not None and tenant.expires_at <= clock.now():
        raise AppError(401, "demo_expired", "this demo has ended")
    if tenant.status == "suspended":
        raise AppError(403, "company_suspended", "this company is on hold")
    return tenant.id


async def require_operator(
    request: Request,
    authorization: str | None = Header(default=None),
    x_csrf_token: str | None = Header(default=None),
    x_tenant: str | None = Header(default=None),
) -> Principal:
    """Who is calling, and for which company: sets the request's company context (ADR-0020 §1)."""
    settings = app_settings()
    if authorization and authorization.startswith("Bearer "):
        if hmac.compare_digest(authorization[7:], secret(settings, "operator_token")):
            tenancy.enter(await _operator_tenant(x_tenant))
            return Principal("operator_token", step_up_fresh=True)
        raise AppError(401, "unauthorized", "invalid bearer token")
    found = await current_session(request)
    if found is None or found[0].stage != "full":
        raise AppError(401, "unauthorized", "login required")  # mfa/onboarding: only their own API
    row, user = found
    if request.method not in SAFE_METHODS and not (
        x_csrf_token and hmac.compare_digest(x_csrf_token, row.csrf_token)
    ):
        raise AppError(403, "csrf", "missing or wrong X-CSRF-Token")
    tenancy.enter(await member_tenant(user, x_tenant))
    return Principal(
        "session",
        user.id,
        row.id_hash,
        sessions.fresh_step_up(row),
        user.totp_enabled_at is not None or user.is_demo,  # a demo account confirms with 999999
        user.totp_enabled_at is not None or user.is_demo or user.password_hash is not None,
    )


def ensure_step_up(principal: Principal) -> None:
    """Sensitive change: a second factor confirmed within the last 5 minutes (ADR-0015 §6, ADR-0021 §2)."""
    if principal.step_up_fresh:
        return
    raise AppError(
        403, "step_up_required", "confirm it is you", method="totp" if principal.has_totp else "password"
    )


def access_code_required(settings: Settings) -> bool:
    return bool(settings.access_code.get_secret_value())


def check_access_code(settings: Settings, code: str) -> bool:
    expected = settings.access_code.get_secret_value()
    if not expected:
        return settings.demo_mode  # local demo without a code; set ACCESS_CODE on any public host
    return hmac.compare_digest(code.encode(), expected.encode())


# ── TBC callback IP allowlist (E5) ─────────────────────────────────────────────────────────────────────
def callback_allowlist(settings: Settings) -> set[str]:
    allowed = set(settings.tbc_callback_ips)
    if settings.payment_provider == "mock":  # MockTBC calls back from its own container
        host = urlparse(settings.mock_tbc_url).hostname or ""
        try:
            allowed |= {info[4][0] for info in socket.getaddrinfo(host, None)}
        except OSError:
            log.warning("cannot resolve mock host %s", host)
    return allowed


def ip_allowed(ip: str | None, allowlist: set[str]) -> bool:
    if not ip:
        return False
    try:
        return str(ipaddress.ip_address(ip)) in allowlist
    except ValueError:
        return False


# ── Idempotency (§8.2) ─────────────────────────────────────────────────────────────────────────────────
def idempotency_key(idempotency_key: str | None = Header(default=None)) -> str:
    if not idempotency_key or not 8 <= len(idempotency_key) <= 100:
        raise AppError(
            400, "idempotency_key_required", "money-related requests need an Idempotency-Key header"
        )
    return idempotency_key


async def idempotent(
    key: str, endpoint: str, request_body: Any, handler: Callable[[], Awaitable[dict[str, Any]]]
) -> dict[str, Any]:
    """Same key + same body → the stored response; same key + different body → 422; never calls twice."""
    request_hash = hashlib.sha256(canonical_json(request_body).encode()).hexdigest()
    async with db.session_scope() as s:
        found = await s.get(IdempotencyKey, (tenancy.require(), key, endpoint))
        if found:
            return _replay(found, request_hash)
    response = await handler()
    try:
        async with db.session_scope() as s:
            s.add(
                IdempotencyKey(
                    key=key,
                    endpoint=endpoint,
                    request_hash=request_hash,
                    status_code=200,
                    response_json=json.loads(json.dumps(response, default=str)),
                )
            )
    except IntegrityError:
        async with db.session_scope() as s:
            found = await s.get(IdempotencyKey, (tenancy.require(), key, endpoint))
            if found:
                return _replay(found, request_hash)
    return response


def _replay(found: IdempotencyKey, request_hash: str) -> dict[str, Any]:
    if found.request_hash != request_hash:
        raise AppError(
            422, "idempotency_key_reused", "this Idempotency-Key was used with a different request"
        )
    return dict(found.response_json or {}) | {"idempotent_replay": True}


Operator = Depends(require_operator)
Session = AsyncSession
CurrentPrincipal = Depends(require_operator)
