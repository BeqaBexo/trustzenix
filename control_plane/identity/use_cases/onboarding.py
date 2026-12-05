"""Onboarding (ADR-0021 §5): one question per screen, each saved at once, resumed where the person stopped.

A step can be saved again (Back), but never before the steps in front of it are done.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from control_plane.identity import domain
from control_plane.identity.domain import IdentityError, Step
from control_plane.identity.ports import Deps
from control_plane.identity.use_cases.common import Outcome, check_code, issue_code
from control_plane.models import Consent, Membership, Tenant, User, UserSession

BASIC_PLAN = "basic"


def _open(user: User, step: Step) -> None:
    if user.onboarding_done_at is not None:
        raise IdentityError("onboarding_done", 409)
    if step > user.onboarding_step:
        raise IdentityError("step_locked", 409)


def _advance(user: User, step: Step) -> None:
    nxt = domain.next_step(step, is_company=user.account_type == "company")
    user.onboarding_step = max(user.onboarding_step, int(nxt))


def full_name(user: User) -> str:
    return " ".join(p for p in (user.first_name, user.last_name) if p) or user.email


@dataclass
class SaveProfile:
    deps: Deps

    async def __call__(self, user: User, first: str, last: str, lang: str) -> Outcome:
        _open(user, Step.PROFILE)
        user.first_name = domain.check_name(first, field="first_name")
        user.last_name = domain.check_name(last, field="last_name")
        user.lang = domain.one_of(lang, domain.LANGS, field="lang")
        _advance(user, Step.PROFILE)
        return Outcome(data={"step": user.onboarding_step})


@dataclass
class SaveAccountType:
    deps: Deps

    async def __call__(self, user: User, account_type: str) -> Outcome:
        _open(user, Step.ACCOUNT_TYPE)
        kind = domain.one_of(account_type, ("company", "individual"), field="account_type")
        if user.account_type not in (None, kind) and user.onboarding_step > Step.DETAILS:
            user.onboarding_step = int(Step.DETAILS)  # a different type: its details must be filled again
        user.account_type = kind
        _advance(user, Step.ACCOUNT_TYPE)
        return Outcome(data={"step": user.onboarding_step})


class _Workspace:
    """The company (or personal workspace) onboarding creates; created once, edited on Back."""

    def __init__(self, deps: Deps) -> None:
        self.deps = deps

    async def ensure(self, user: User, kind: str, label: str) -> Tenant:
        d = self.deps
        member = await d.store.membership(user.id)
        tenant = await d.store.tenant(member.tenant_id) if member else None
        if tenant is None:
            tenant = await new_company(d, user, label)
        tenant.kind = kind
        return tenant


async def new_company(d: Deps, user: User, label: str, job_title: str | None = None) -> Tenant:
    """A company on the Basic plan with this person as its member, now their current company."""
    now = d.clock.now()
    tenant = Tenant(
        id="tenant_" + secrets.token_hex(6),
        slug=await free_slug(d, label),
        business=label,
        business_ka=label,
        person=full_name(user),
        role="manager",
        plan_id=BASIC_PLAN,
        created_at=now,
    )
    d.store.add(tenant)
    await d.store.flush()
    d.store.add(Membership(user_id=user.id, tenant_id=tenant.id, job_title=job_title, created_at=now))
    user.tenant_id = tenant.id
    return tenant


async def free_slug(d: Deps, label: str) -> str:
    base = domain.slug_base(label)
    for _ in range(8):
        slug = f"{base}-{secrets.token_hex(2)}"
        if not await d.store.slug_taken(slug):
            return slug
    return "co-" + secrets.token_hex(6)


def apply_details(tenant: Tenant, details: domain.CompanyDetails, now: datetime) -> None:
    tenant.business = tenant.business_ka = details.name
    tenant.legal_form, tenant.id_code = details.legal_form, details.id_code
    tenant.legal_address, tenant.industry, tenant.size_band = (
        details.legal_address,
        details.industry,
        details.size_band,
    )
    tenant.representative_confirmed_at = now
    tenant.status = "unverified"  # the platform admin checks the public registry (limits stay Basic)


@dataclass
class SaveCompany:
    deps: Deps

    async def __call__(self, user: User, form: dict[str, Any]) -> Outcome:
        d = self.deps
        _open(user, Step.DETAILS)
        if user.account_type != "company":
            raise IdentityError("account_type_invalid")
        details = domain.company_details(form)
        tenant = await _Workspace(d).ensure(user, "company", details.name)
        apply_details(tenant, details, d.clock.now())
        member = await d.store.membership(user.id)
        if member is not None:
            member.job_title = details.job_title
        await d.audit.record("human", "company.details_saved", {"user": user.id}, tenant_id=tenant.id)
        _advance(user, Step.DETAILS)
        return Outcome(data={"step": user.onboarding_step, "tenant": tenant.slug})


@dataclass
class SaveIndividual:
    deps: Deps

    async def __call__(self, user: User, birth: date) -> Outcome:
        d = self.deps
        _open(user, Step.DETAILS)
        if user.account_type != "individual":
            raise IdentityError("account_type_invalid")
        user.birth_date = domain.check_adult(birth, d.clock.today())
        tenant = await _Workspace(d).ensure(user, "individual", full_name(user))
        tenant.business = tenant.business_ka = tenant.person = full_name(user)
        tenant.status = "verified"  # a personal workspace has no registry entry to check
        _advance(user, Step.DETAILS)
        return Outcome(data={"step": user.onboarding_step})


@dataclass
class SendPhoneCode:
    deps: Deps

    async def __call__(self, user: User, raw_phone: str) -> Outcome:
        d = self.deps
        _open(user, Step.PHONE)
        phone = domain.normalise_phone(raw_phone)
        if await d.store.phone_taken(phone, except_user=user.id):
            raise IdentityError("phone_unavailable")  # never says whose it is
        code = await issue_code(d, user, "phone_verify", target=phone)
        if code is None:
            raise IdentityError("too_many_codes", 429)
        d.outbox.sms(phone, "phone_code", user.lang, code=code)
        return Outcome(data={"phone": domain.mask_phone(phone)})


@dataclass
class VerifyPhone:
    deps: Deps

    async def __call__(self, user: User, code: str) -> Outcome:
        d = self.deps
        _open(user, Step.PHONE)
        row = await check_code(d, user, "phone_verify", code)
        if row is None or row.target is None:
            return Outcome(error=IdentityError("bad_code", 401))
        if await d.store.phone_taken(row.target, except_user=user.id):
            raise IdentityError("phone_unavailable")
        user.phone_e164, user.phone_verified_at = row.target, d.clock.now()
        await d.audit.record("human", "auth.phone_verified", {"user": user.id})
        _advance(user, Step.PHONE)
        return Outcome(data={"step": user.onboarding_step})


@dataclass
class SaveConsents:
    deps: Deps

    async def __call__(self, user: User, given: dict[str, bool], ip: str | None, ua: str | None) -> Outcome:
        d = self.deps
        _open(user, Step.CONSENTS)
        if not all(given.get(kind) is True for kind in domain.REQUIRED_CONSENTS):
            raise IdentityError("consents_required")
        await record_consents(d, user, given, ip, ua)
        _advance(user, Step.CONSENTS)
        return Outcome(data={"step": user.onboarding_step})


async def record_consents(
    d: Deps, user: User, given: dict[str, bool], ip: str | None, ua: str | None
) -> None:
    """A row per consent granted (version, time, IP, device); unticking an active one withdraws it."""
    now = d.clock.now()
    active = {c.kind: c for c in await d.store.consents(user.id) if c.withdrawn_at is None}
    for kind in domain.CONSENT_KINDS:
        wanted, current = bool(given.get(kind)), active.get(kind)
        if wanted and (current is None or current.doc_version != domain.CONSENT_VERSION):
            d.store.add(
                Consent(
                    user_id=user.id,
                    kind=kind,
                    doc_version=domain.CONSENT_VERSION,
                    granted_at=now,
                    ip=ip,
                    user_agent=(ua or "")[:200] or None,
                )
            )
            await d.audit.record("human", "consent.granted", {"user": user.id, "kind": kind})
        elif not wanted and current is not None:
            current.withdrawn_at = now
            await d.audit.record("human", "consent.withdrawn", {"user": user.id, "kind": kind})


@dataclass
class BeginAuthenticator:
    deps: Deps

    async def __call__(self, user: User) -> Outcome:
        d = self.deps
        _open(user, Step.AUTHENTICATOR)
        if user.totp_enabled_at is not None:
            raise IdentityError("totp_already_on", 409)
        secret = d.totp.new_secret()
        user.totp_secret_enc, user.totp_last_step = d.crypto.encrypt(secret), None
        uri = d.totp.provisioning_uri(secret, user.email)
        return Outcome(data={"secret": secret, "uri": uri, "qr_data_uri": d.totp.qr_data_uri(uri)})


@dataclass
class ConfirmAuthenticator:
    deps: Deps

    async def __call__(self, user: User, code: str) -> Outcome:
        d = self.deps
        _open(user, Step.AUTHENTICATOR)
        if user.totp_secret_enc is None or user.totp_enabled_at is not None:
            raise IdentityError("totp_not_started", 409)
        step = d.totp.match_step(d.crypto.decrypt(user.totp_secret_enc), code, None)
        if step is None:
            return Outcome(error=IdentityError("bad_code", 401))
        user.totp_enabled_at, user.totp_last_step = d.clock.now(), step
        codes = d.totp.new_recovery_codes()
        hashes = [await d.hasher.hash_secret(d.totp.normalise_recovery(c)) for c in codes]
        await d.store.replace_recovery_codes(user.id, hashes)
        await d.audit.record("human", "auth.totp_enabled", {"user": user.id})
        return Outcome(data={"recovery_codes": codes})  # shown once; the person must confirm they stored them


@dataclass
class ConfirmRecoveryStored:
    deps: Deps

    async def __call__(self, user: User, stored: bool) -> Outcome:
        _open(user, Step.AUTHENTICATOR)
        if user.totp_enabled_at is None:
            raise IdentityError("totp_not_started", 409)
        if not stored:
            raise IdentityError("recovery_not_stored")
        _advance(user, Step.AUTHENTICATOR)
        return Outcome(data={"step": user.onboarding_step})


@dataclass
class SkipTeam:
    """Step 7 for companies. Invitations arrive in phase C (ADR-0021); skipping is always possible."""

    deps: Deps

    async def __call__(self, user: User) -> Outcome:
        _open(user, Step.TEAM)
        if user.account_type != "company":
            raise IdentityError("account_type_invalid")
        _advance(user, Step.TEAM)
        return Outcome(data={"step": user.onboarding_step})


@dataclass
class FinishOnboarding:
    deps: Deps

    async def __call__(self, user: User, session: UserSession) -> Outcome:
        d = self.deps
        missing = _missing(user, await d.store.consents(user.id))
        if missing:
            raise IdentityError("onboarding_incomplete", 409, missing=missing)
        user.onboarding_done_at = d.clock.now()
        user.onboarding_step = int(Step.DONE)
        token, _ = await d.store.rotate_session(session, "full", step_up=False)
        await d.audit.record("human", "onboarding.completed", {"user": user.id}, tenant_id=user.tenant_id)
        return Outcome(token=token, next="app")


def _missing(user: User, consents: list[Consent]) -> list[str]:
    active = {c.kind for c in consents if c.withdrawn_at is None}
    checks = {
        "profile": bool(user.first_name and user.last_name),
        "account_type": user.account_type is not None,
        "details": user.tenant_id is not None,
        "phone": user.phone_verified_at is not None,
        "consents": active >= domain.REQUIRED_CONSENTS,
        "authenticator": user.totp_enabled_at is not None,
        "step": user.onboarding_step >= Step.DONE,
    }
    return [name for name, ok in checks.items() if not ok]
