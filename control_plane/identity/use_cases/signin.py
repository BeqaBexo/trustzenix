"""Sign-in (ADR-0021 §2): password, then the authenticator (mandatory), or the onboarding step left open."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from control_plane.identity import settings as conf
from control_plane.identity.domain import DEMO_CODE, DemoRule, IdentityError, normalise_email
from control_plane.identity.ports import Deps
from control_plane.identity.use_cases.common import Outcome, new_user_id, resume_step, stage_after_factor
from control_plane.models import User, UserSession

BAD_CREDENTIALS = IdentityError("bad_credentials", 401)
BAD_CODE = IdentityError("bad_code", 401)


def _hashed(prefix: str, value: str) -> str:
    return f"{prefix}:" + hashlib.sha256(value.encode()).hexdigest()[:40]


def throttle_keys(email: str, ip: str | None) -> list[str]:
    """Hashed keys: the throttle table never holds a raw email or IP."""
    return [_hashed("acct", email)] + ([_hashed("ip", ip)] if ip else [])


def first_stage(user: User) -> str:
    """After the first factor: the second step if a factor exists (the demo has 999999), else onboarding."""
    return "mfa" if user.totp_enabled_at is not None or user.is_demo else "onboarding"


@dataclass
class SignInWithPassword:
    deps: Deps

    async def __call__(self, email: str, password: str, ip: str | None, ua: str | None) -> Outcome:
        d = self.deps
        try:
            address = normalise_email(email)
        except IdentityError:
            return Outcome(error=BAD_CREDENTIALS)
        keys = throttle_keys(address, ip)
        if await d.store.locked(keys):
            await d.audit.record("firewall", "auth.locked_attempt", {"key": keys[0][:13]})
            raise IdentityError("login_locked", 429)
        user = await d.store.user_by_email(address)
        ok, new_hash = await d.hasher.verify(user.password_hash if user else None, password)
        if not ok or user is None:
            started = await d.store.fail(keys)
            await d.audit.record("system", "auth.failed", {"key": keys[0][:13], "lockout": started})
            return Outcome(error=BAD_CREDENTIALS)
        if new_hash:
            user.password_hash = new_hash
        await d.store.clear(keys[0])
        if user.status == "frozen":
            raise IdentityError("account_frozen", 403)
        if user.email_verified_at is None:
            return Outcome(next="verify_email")  # the page offers "send again"
        stage = first_stage(user)
        token, _ = await d.store.new_session(user.id, stage, ip, ua)
        await d.audit.record("human", "auth.password_ok", {"user": user.id, "next": stage})
        return Outcome(token=token, next=stage, data={"step": int(resume_step(user))})


@dataclass
class CheckSecondFactor:
    """Authenticator code, recovery code, or 999999 (demo only). 5 misses lock it 15 min."""

    deps: Deps

    async def __call__(self, session: UserSession, code: str) -> Outcome:
        d = self.deps
        user = await d.store.user_by_id(session.user_id)
        assert user is not None
        keys = [_hashed("mfa", user.id)]
        if await d.store.locked(keys):
            raise IdentityError("mfa_locked", 429)
        kind = await self._match(user, code)
        if kind is None:
            if await d.store.fail(keys):
                self._warn_locked(user)
            await d.audit.record("system", "auth.mfa_failed", {"user": user.id})
            return Outcome(error=BAD_CODE)
        await d.store.clear(keys[0])
        token, _ = await d.store.rotate_session(session, stage_after_factor(user), step_up=True)
        await d.audit.record(
            "human", "auth.signed_in", {"user": user.id, "factor": kind, "demo": user.is_demo}
        )
        return Outcome(
            token=token,
            next="app" if user.onboarding_done_at else "onboarding",
            data={"recovery_used": kind == "recovery", "step": int(resume_step(user))},
        )

    async def _match(self, user: User, code: str) -> str | None:
        d = self.deps
        demo_code = conf.code((await d.store.settings("auth.demo_code")).get("auth.demo_code", DEMO_CODE))
        rule = DemoRule(d.policy.demo_mode, user.is_demo, d.policy.payments_are_test, demo_code)
        if rule.allows(code):
            return "demo"
        if user.is_demo or user.totp_secret_enc is None or user.totp_enabled_at is None:
            return None  # a demo account has no other factor; 999999 never opens a real one
        step = d.totp.match_step(d.crypto.decrypt(user.totp_secret_enc), code, user.totp_last_step)
        if step is not None:
            user.totp_last_step = step
            return "totp"
        wanted = d.totp.normalise_recovery(code)
        if len(wanted) == 11 and await d.store.use_recovery_code(
            user.id, lambda stored: d.hasher.verify_secret(stored, wanted)
        ):
            await d.audit.record("human", "auth.recovery_code_used", {"user": user.id})
            return "recovery"
        return None

    def _warn_locked(self, user: User) -> None:
        d = self.deps
        d.outbox.email(user.email, "mfa_locked", user.lang)
        if user.phone_e164 and user.phone_verified_at and not user.is_demo:
            d.outbox.sms(user.phone_e164, "mfa_locked", user.lang)


@dataclass
class SignInWithGoogle:
    """Google proves the email; never our second factor, never merged into a password account."""

    deps: Deps

    async def __call__(
        self, sub: str, email: str, given: str, family: str, ip: str | None, ua: str | None
    ) -> Outcome:
        d = self.deps
        if not sub:
            raise IdentityError("google_denied", 401)  # no stable Google id: never fall back to the email
        address = normalise_email(email)
        user = await d.store.user_by_google(sub) or await d.store.user_by_email(address)
        if user is not None and user.google_sub not in (None, sub):
            return Outcome(error=IdentityError("google_link_required", 409))
        if user is not None and user.google_sub is None and user.password_hash is not None:
            await d.audit.record("firewall", "auth.google_merge_refused", {"user": user.id})
            return Outcome(error=IdentityError("google_link_required", 409))  # link it in Settings instead
        if user is None:
            user = User(
                id=new_user_id(),
                email=address,
                email_verified_at=d.clock.now(),
                first_name=given[:80] or None,
                last_name=family[:80] or None,
                created_at=d.clock.now(),
            )
            d.store.add(user)
            await d.store.flush()
            await d.audit.record("human", "auth.google_signup", {"user": user.id})
        user.email_verified_at = user.email_verified_at or d.clock.now()
        user.google_sub = sub
        if user.status == "frozen":
            raise IdentityError("account_frozen", 403)
        stage = first_stage(user)
        token, _ = await d.store.new_session(user.id, stage, ip, ua)
        await d.audit.record("human", "auth.google_ok", {"user": user.id, "next": stage})
        return Outcome(token=token, next=stage, data={"step": int(resume_step(user))})
