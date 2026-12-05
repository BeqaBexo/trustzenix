"""Sign-up by email (ADR-0021 §4): the same answer whether or not the email exists; a 6-digit email code."""

from __future__ import annotations

from dataclasses import dataclass

from control_plane.identity.domain import IdentityError, normalise_email
from control_plane.identity.ports import Deps
from control_plane.identity.use_cases.common import Outcome, check_code, issue_code, new_user_id
from control_plane.models import User


@dataclass
class RegisterByEmail:
    deps: Deps

    async def __call__(self, email: str, password: str, honeypot: str, lang: str) -> Outcome:
        d = self.deps
        if honeypot:  # a field people never see: a bot filled it in
            await d.audit.record("firewall", "auth.signup_bot", {})
            return Outcome(next="verify_email")
        address = normalise_email(email)
        if error := d.hasher.policy_error(password, address):
            raise IdentityError(error)
        user = await d.store.user_by_email(address)
        if user is not None and user.email_verified_at is not None:
            d.outbox.email(user.email, "signup_attempt", user.lang)  # the real owner learns of it
            await d.audit.record("system", "auth.signup_existing", {"user": user.id})
            return Outcome(next="verify_email")
        if user is None:
            user = User(id=new_user_id(), email=address, lang=lang, created_at=d.clock.now())
            d.store.add(user)
            await d.store.flush()
        user.password_hash = await d.hasher.hash(password)  # an unverified sign-up can be taken over
        user.password_changed_at = d.clock.now()
        user.lang = lang
        code = await issue_code(d, user, "email_verify")
        if code is not None:
            d.outbox.email(user.email, "email_code", user.lang, code=code)
        await d.audit.record("human", "auth.signup", {"user": user.id})
        return Outcome(next="verify_email")


@dataclass
class ResendEmailCode:
    deps: Deps

    async def __call__(self, email: str) -> Outcome:
        d = self.deps
        user = await d.store.user_by_email(normalise_email(email))
        if user is not None and user.email_verified_at is None:
            code = await issue_code(d, user, "email_verify")
            if code is not None:
                d.outbox.email(user.email, "email_code", user.lang, code=code)
        return Outcome(next="verify_email")  # always the same answer


@dataclass
class VerifyEmail:
    deps: Deps

    async def __call__(self, email: str, code: str, ip: str | None, ua: str | None) -> Outcome:
        d = self.deps
        user = await d.store.user_by_email(normalise_email(email))
        if user is None or user.email_verified_at is not None:
            return Outcome(error=IdentityError("bad_code", 401))
        if await check_code(d, user, "email_verify", code) is None:
            await d.audit.record("system", "auth.email_code_failed", {"user": user.id})
            return Outcome(error=IdentityError("bad_code", 401))
        user.email_verified_at = d.clock.now()
        token, _ = await d.store.new_session(user.id, "onboarding", ip, ua)
        await d.audit.record("human", "auth.email_verified", {"user": user.id})
        return Outcome(token=token, next="onboarding")
