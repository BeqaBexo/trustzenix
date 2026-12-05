"""Pieces several use cases share: results, one-time codes, the session stage after a factor."""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from control_plane.identity import settings as conf
from control_plane.identity.domain import IdentityError, Step
from control_plane.identity.ports import Deps
from control_plane.models import OneTimeCode, User


@dataclass
class Outcome:
    """What a use case did. `error`: a failure that was recorded and is reported after commit."""

    token: str | None = None
    next: str | None = None  # verify_email | mfa | onboarding | app
    error: IdentityError | None = None
    data: dict[str, Any] = field(default_factory=dict)


def new_user_id() -> str:
    return "usr_" + secrets.token_hex(8)


async def issue_code(deps: Deps, user: User, purpose: str, target: str | None = None) -> str | None:
    """A fresh code (older ones stop working), or None when this hour's sends are used up."""
    rule = conf.code_rule(purpose, await deps.store.settings("auth."))
    now = deps.clock.now()
    if await deps.store.codes_sent_since(user.id, purpose, now - timedelta(hours=1)) >= rule.per_hour:
        return None
    previous = await deps.store.latest_code(user.id, purpose)
    if previous is not None and previous.used_at is None:
        previous.used_at = now  # superseded
    code = deps.crypto.new_code()
    deps.store.add(
        OneTimeCode(
            user_id=user.id,
            purpose=purpose,
            code_hmac=deps.crypto.code_mac(purpose, user.id, code),
            target=target,
            expires_at=now + rule.ttl,
            created_at=now,
        )
    )
    return code


async def check_code(deps: Deps, user: User, purpose: str, code: str) -> OneTimeCode | None:
    """The matching live code (now spent), or None after counting the attempt."""
    values = await deps.store.settings("auth.")
    attempts = conf.code_rule(purpose, values).attempts
    row = await deps.store.latest_code(user.id, purpose)
    now = deps.clock.now()
    if row is None or row.used_at is not None or now > row.expires_at or row.attempts >= attempts:
        return None
    if test_code_accepted(deps, values, code):
        row.used_at = now
        return row
    if not secrets.compare_digest(row.code_hmac, deps.crypto.code_mac(purpose, user.id, code.strip())):
        row.attempts += 1
        return None
    row.used_at = now
    return row


def test_code_accepted(deps: Deps, values: dict[str, str], code: str) -> bool:
    """`auth.test_code` (999999 by default) stands for any emailed/SMS code, but only on a test installation
    (ADR-0021 amendment): demo mode on AND payments not live. Empty setting = off."""
    if not (deps.policy.demo_mode and deps.policy.payments_are_test):
        return False
    expected = conf.code(values.get("auth.test_code"))
    return bool(expected) and secrets.compare_digest(expected, code.strip())


def stage_after_factor(user: User) -> str:
    return "full" if user.onboarding_done_at is not None else "onboarding"


def resume_step(user: User) -> Step:
    return Step(min(max(user.onboarding_step, Step.PROFILE), Step.DONE))
