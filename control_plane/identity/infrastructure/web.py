"""HTTP routes for sign-up, sign-in, demo and onboarding (ADR-0021). Thin: parse, run a use case in one
transaction, send its messages after commit, set the cookie. Recorded failures are committed, then reported.
"""

from __future__ import annotations

import contextlib
import hmac
import logging
from collections.abc import Awaitable, Callable
from datetime import date

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from control_plane import db, tenancy
from control_plane.context import get_context
from control_plane.errors import AppError
from control_plane.identity import domain
from control_plane.identity.domain import IdentityError
from control_plane.identity.infrastructure import senders
from control_plane.identity.infrastructure.adapters import (
    ArgonHasher,
    ChainAudit,
    FernetCrypto,
    PyOtp,
    SystemClock,
)
from control_plane.identity.infrastructure.store_pg import PgStore
from control_plane.identity.ports import Deps, Policy
from control_plane.identity.use_cases import companies, demo, onboarding, registration, signin
from control_plane.identity.use_cases.common import Outcome
from control_plane.models import User, UserSession
from control_plane.ratelimit import limiter
from control_plane.security import app_settings, check_access_code, cookie_name, secret, set_session_cookie

log = logging.getLogger("identity")


async def _platform_scope() -> None:
    """Identity works above companies: its rows are platform rows unless a use case names a company."""
    tenancy.enter(None)


router = APIRouter(tags=["identity"], dependencies=[Depends(_platform_scope)])
UseCase = Callable[[Deps], Awaitable[Outcome]]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SignUpIn(_In):
    email: str = Field(max_length=254)
    password: str = Field(max_length=128)
    website: str = Field(default="", max_length=200)  # honeypot: people never see it
    lang: str = Field(default="ka", pattern="^(ka|en)$")


class EmailIn(_In):
    email: str = Field(max_length=254)


class EmailCodeIn(_In):
    email: str = Field(max_length=254)
    code: str = Field(min_length=4, max_length=12)


class LoginIn(_In):
    email: str = Field(max_length=254)
    password: str = Field(max_length=128)


class CodeIn(_In):
    code: str = Field(min_length=4, max_length=16)


class DemoIn(_In):
    lang: str = Field(default="ka", pattern="^(ka|en)$")
    access_code: str = Field(default="", max_length=200)  # ADR-0015 §9: a public demo can be gated


class ProfileIn(_In):
    first_name: str = Field(max_length=80)
    last_name: str = Field(max_length=80)
    lang: str = Field(pattern="^(ka|en)$")


class AccountTypeIn(_In):
    account_type: str = Field(pattern="^(company|individual)$")


class CompanyIn(_In):
    id_code: str = Field(max_length=11)
    name: str = Field(max_length=120)
    legal_form: str = Field(max_length=10)
    legal_address: str = Field(max_length=200)
    job_title: str = Field(max_length=20)
    industry: str = Field(max_length=20)
    size_band: str = Field(max_length=10)
    representative: bool


class IndividualIn(_In):
    birth_date: date


class PhoneIn(_In):
    phone: str = Field(max_length=20)


class ConsentsIn(_In):
    terms: bool
    privacy: bool
    marketing: bool = False


class StoredIn(_In):
    stored: bool


# ── plumbing ───────────────────────────────────────────────────────────────────────────────────────────
def policy() -> Policy:
    settings = app_settings()
    return Policy(settings.demo_mode, settings.payments_are_test, settings.public_base_url)


def deps_for(session: object) -> Deps:
    ctx = get_context()
    return Deps(
        store=PgStore(session),  # type: ignore[arg-type]
        hasher=ArgonHasher(),
        totp=PyOtp(),
        crypto=FernetCrypto(ctx.encrypt, ctx.decrypt, secret(ctx.settings, "session_secret")),
        clock=SystemClock(),
        audit=ChainAudit(session),  # type: ignore[arg-type]
        policy=policy(),
    )


def _app_error(e: IdentityError) -> AppError:
    return AppError(e.status, e.code, e.code.replace("_", " "), **e.extra)


async def run(use_case: UseCase) -> Outcome:
    """One transaction; messages leave only after it committed; a recorded failure is raised after commit."""
    try:
        with tenancy.use(None):  # platform scope, whichever route calls it (Google's callback included)
            async with db.session_scope() as s:
                deps = deps_for(s)
                outcome = await use_case(deps)
    except IdentityError as e:
        raise _app_error(e) from e
    await senders.flush(deps.outbox, app_settings())
    if outcome.error is not None:
        raise _app_error(outcome.error)
    return outcome


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _ua(request: Request) -> str | None:
    return request.headers.get("user-agent")


def _reply(outcome: Outcome, response: Response) -> dict:
    if outcome.token:
        set_session_cookie(response, app_settings(), outcome.token)
    return {"ok": True, "next": outcome.next, **outcome.data}


async def _session(request: Request, stage: str, csrf: str | None) -> tuple[UserSession, User]:
    """The caller's session, only if it is at `stage`; unsafe requests need the session's CSRF token."""
    from control_plane.auth import sessions

    async with db.session_scope() as s:
        row = await sessions.load(s, request.cookies.get(cookie_name(app_settings())))
        user = await s.get(User, row.user_id) if row else None
    if row is None or user is None or row.stage != stage:
        raise AppError(401, "unauthorized", "sign in again")
    if request.method != "GET" and not (csrf and hmac.compare_digest(csrf, row.csrf_token)):
        raise AppError(403, "csrf", "missing or wrong X-CSRF-Token")
    return row, user


# ── sign-up ────────────────────────────────────────────────────────────────────────────────────────────
@router.post("/auth/signup")
@limiter.limit("5/hour")
async def signup(request: Request, body: SignUpIn) -> dict:
    await run(lambda d: registration.RegisterByEmail(d)(body.email, body.password, body.website, body.lang))
    return {"ok": True, "next": "verify_email"}  # identical for new, existing and bot


@router.post("/auth/signup/resend")
@limiter.limit("5/hour")
async def signup_resend(request: Request, body: EmailIn) -> dict:
    with contextlib.suppress(AppError):  # an invalid address gets the same answer
        await run(lambda d: registration.ResendEmailCode(d)(body.email))
    return {"ok": True}


@router.post("/auth/signup/verify")
@limiter.limit("10/minute")
async def signup_verify(request: Request, body: EmailCodeIn, response: Response) -> dict:
    out = await run(lambda d: registration.VerifyEmail(d)(body.email, body.code, _ip(request), _ua(request)))
    return _reply(out, response)


# ── sign-in ────────────────────────────────────────────────────────────────────────────────────────────
@router.post("/auth/login")
@limiter.limit("10/minute")
async def login(request: Request, body: LoginIn, response: Response) -> dict:
    out = await run(
        lambda d: signin.SignInWithPassword(d)(body.email, body.password, _ip(request), _ua(request))
    )
    return _reply(out, response)


@router.post("/auth/login/mfa")
@limiter.limit("10/minute")
async def login_mfa(request: Request, body: CodeIn, response: Response) -> dict:
    from control_plane.auth import sessions

    async with db.session_scope() as s:  # the pending session has no CSRF token yet: the cookie is the proof
        pending = await sessions.load(s, request.cookies.get(cookie_name(app_settings())))
    if pending is None or pending.stage != "mfa":
        raise AppError(401, "unauthorized", "sign in again")

    async def second(d: Deps) -> Outcome:
        row = await d.store.s.get(UserSession, pending.id_hash)  # type: ignore[attr-defined]
        return await signin.CheckSecondFactor(d)(row, body.code)

    return _reply(await run(second), response)


@router.post("/auth/demo")
@limiter.limit("10/minute")
async def start_demo(request: Request, body: DemoIn, response: Response) -> dict:
    if not check_access_code(app_settings(), body.access_code):
        raise AppError(401, "bad_access_code", "wrong access code")
    out = await run(lambda d: demo.StartDemo(d)(body.lang, _ip(request), _ua(request)))
    from control_plane.seed import company_defaults

    for tenant_id in out.data["tenant_ids"]:  # default settings, in their own transactions after commit
        await company_defaults(get_context(), tenant_id)
    if app_settings().demo_sample_activity:  # sample activity, after the reply (ADR-0032)
        from control_plane.demo_data.fill import fill_later

        fill_later(get_context(), out.data["tenant_ids"])
    return _reply(out, response)


# ── onboarding ─────────────────────────────────────────────────────────────────────────────────────────
def _state(user: User, tenant: object | None, consents: list) -> dict:
    active = {c.kind for c in consents if c.withdrawn_at is None}
    company = None
    if tenant is not None and getattr(tenant, "kind", None) == "company":
        company = {
            k: getattr(tenant, k) for k in ("id_code", "legal_form", "legal_address", "industry", "size_band")
        } | {"name": getattr(tenant, "business_ka", None) or getattr(tenant, "business", None)}
    return {
        "step": min(user.onboarding_step, int(domain.Step.DONE)),
        "total": int(domain.TOTAL_STEPS)
        if user.account_type != "individual"
        else int(domain.TOTAL_STEPS) - 1,
        "email": user.email,
        "profile": {"first_name": user.first_name, "last_name": user.last_name, "lang": user.lang},
        "account_type": user.account_type,
        "company": company,
        "birth_date": user.birth_date,
        "phone": domain.mask_phone(user.phone_e164) if user.phone_e164 and user.phone_verified_at else None,
        "consents": {k: k in active for k in domain.CONSENT_KINDS},
        "consent_version": domain.CONSENT_VERSION,
        "totp": user.totp_enabled_at is not None,
        "choices": _choices(),
    }


def _choices() -> dict[str, tuple[str, ...]]:
    return {
        "legal_forms": domain.LEGAL_FORMS,
        "job_titles": domain.JOB_TITLES,
        "industries": domain.INDUSTRIES,
        "size_bands": domain.SIZE_BANDS,
    }


@router.get("/onboarding")
async def onboarding_state(request: Request) -> dict:
    _row, user = await _session(request, "onboarding", None)
    async with db.session_scope() as s:
        store = PgStore(s)
        member = await store.membership(user.id)
        tenant = await store.tenant(member.tenant_id) if member else None
        return _state(user, tenant, await store.consents(user.id))


async def _step(
    request: Request, csrf: str | None, action: Callable[[Deps, User], Awaitable[Outcome]]
) -> Outcome:
    row, _ = await _session(request, "onboarding", csrf)

    async def use(d: Deps) -> Outcome:
        user = await d.store.user_by_id(row.user_id)
        assert user is not None
        return await action(d, user)

    return await run(use)


CSRF = Header(default=None)


@router.post("/onboarding/profile")
async def ob_profile(request: Request, body: ProfileIn, x_csrf_token: str | None = CSRF) -> dict:
    out = await _step(
        request,
        x_csrf_token,
        lambda d, u: onboarding.SaveProfile(d)(u, body.first_name, body.last_name, body.lang),
    )
    return {"ok": True, **out.data}


@router.post("/onboarding/account-type")
async def ob_type(request: Request, body: AccountTypeIn, x_csrf_token: str | None = CSRF) -> dict:
    out = await _step(request, x_csrf_token, lambda d, u: onboarding.SaveAccountType(d)(u, body.account_type))
    return {"ok": True, **out.data}


@router.post("/onboarding/company")
async def ob_company(request: Request, body: CompanyIn, x_csrf_token: str | None = CSRF) -> dict:
    out = await _step(request, x_csrf_token, lambda d, u: onboarding.SaveCompany(d)(u, body.model_dump()))
    return {"ok": True, **out.data}


@router.post("/onboarding/individual")
async def ob_individual(request: Request, body: IndividualIn, x_csrf_token: str | None = CSRF) -> dict:
    out = await _step(request, x_csrf_token, lambda d, u: onboarding.SaveIndividual(d)(u, body.birth_date))
    return {"ok": True, **out.data}


@router.post("/onboarding/phone")
@limiter.limit("6/hour")
async def ob_phone(request: Request, body: PhoneIn, x_csrf_token: str | None = CSRF) -> dict:
    out = await _step(request, x_csrf_token, lambda d, u: onboarding.SendPhoneCode(d)(u, body.phone))
    return {"ok": True, **out.data}


@router.post("/onboarding/phone/verify")
@limiter.limit("10/minute")
async def ob_phone_verify(request: Request, body: CodeIn, x_csrf_token: str | None = CSRF) -> dict:
    try:
        out = await _step(request, x_csrf_token, lambda d, u: onboarding.VerifyPhone(d)(u, body.code))
    except AppError as e:
        if "uq_users_verified_phone" in str(e.__cause__ or ""):
            raise AppError(422, "phone_unavailable", "phone unavailable") from e
        raise
    return {"ok": True, **out.data}


@router.post("/onboarding/consents")
async def ob_consents(request: Request, body: ConsentsIn, x_csrf_token: str | None = CSRF) -> dict:
    given = body.model_dump()
    out = await _step(
        request, x_csrf_token, lambda d, u: onboarding.SaveConsents(d)(u, given, _ip(request), _ua(request))
    )
    return {"ok": True, **out.data}


@router.post("/onboarding/authenticator/begin")
async def ob_totp_begin(request: Request, x_csrf_token: str | None = CSRF) -> dict:
    out = await _step(request, x_csrf_token, lambda d, u: onboarding.BeginAuthenticator(d)(u))
    return {"ok": True, **out.data}


@router.post("/onboarding/authenticator/confirm")
@limiter.limit("10/minute")
async def ob_totp_confirm(request: Request, body: CodeIn, x_csrf_token: str | None = CSRF) -> dict:
    out = await _step(request, x_csrf_token, lambda d, u: onboarding.ConfirmAuthenticator(d)(u, body.code))
    return {"ok": True, **out.data}


@router.post("/onboarding/authenticator/stored")
async def ob_totp_stored(request: Request, body: StoredIn, x_csrf_token: str | None = CSRF) -> dict:
    out = await _step(request, x_csrf_token, lambda d, u: onboarding.ConfirmRecoveryStored(d)(u, body.stored))
    return {"ok": True, **out.data}


@router.post("/onboarding/team/skip")
async def ob_team_skip(request: Request, x_csrf_token: str | None = CSRF) -> dict:
    out = await _step(request, x_csrf_token, lambda d, u: onboarding.SkipTeam(d)(u))
    return {"ok": True, **out.data}


@router.post("/onboarding/finish")
async def ob_finish(request: Request, response: Response, x_csrf_token: str | None = CSRF) -> dict:
    row, _ = await _session(request, "onboarding", x_csrf_token)

    async def finish(d: Deps) -> Outcome:
        user = await d.store.user_by_id(row.user_id)
        session = await d.store.s.get(UserSession, row.id_hash)  # type: ignore[attr-defined]
        assert user is not None
        assert session is not None
        return await onboarding.FinishOnboarding(d)(user, session)

    out = await run(finish)
    if (tenant_id := await _current_tenant(row.user_id)) is not None:
        from control_plane.seed import company_defaults

        await company_defaults(get_context(), tenant_id)  # after commit, in the company's own context
    return _reply(out, response)


async def _current_tenant(user_id: str) -> str | None:
    with tenancy.use(None):
        async with db.session_scope() as s:
            user = await s.get(User, user_id)
            return user.tenant_id if user else None


# ── companies (ADR-0020 §3) ────────────────────────────────────────────────────────────────────────────
class SwitchIn(_In):
    slug: str = Field(min_length=2, max_length=64)


@router.get("/companies")
async def list_companies(request: Request) -> dict:
    _row, user = await _session(request, "full", None)
    with tenancy.use(None):
        async with db.session_scope() as s:
            rows = await PgStore(s).companies(user.id)
    return {"companies": [companies.company_view(t, user.tenant_id) for t in rows], "choices": _choices()}


@router.get("/companies/{slug}")
async def show_company(request: Request, slug: str) -> dict:
    row, _ = await _session(request, "full", None)

    async def use(d: Deps) -> Outcome:
        user = await d.store.user_by_id(row.user_id)
        assert user is not None
        return await companies.ShowOrganization(d)(user, slug)

    return (await run(use)).data


@router.post("/companies/switch")
async def switch_company(request: Request, body: SwitchIn, x_csrf_token: str | None = CSRF) -> dict:
    row, _ = await _session(request, "full", x_csrf_token)

    async def use(d: Deps) -> Outcome:
        user = await d.store.user_by_id(row.user_id)
        assert user is not None
        return await companies.SwitchCompany(d)(user, body.slug)

    return {"ok": True, **(await run(use)).data}


@router.post("/companies")
@limiter.limit("10/hour")
async def add_company(request: Request, body: CompanyIn, x_csrf_token: str | None = CSRF) -> dict:
    row, _ = await _session(request, "full", x_csrf_token)

    async def use(d: Deps) -> Outcome:
        user = await d.store.user_by_id(row.user_id)
        assert user is not None
        return await companies.AddCompany(d)(user, body.model_dump())

    out = await run(use)
    if (tenant_id := await _current_tenant(row.user_id)) is not None:
        from control_plane.seed import company_defaults

        await company_defaults(get_context(), tenant_id)
    return {"ok": True, **out.data}
