"""Demo (ADR-0021 §3, spec v2.1 §2.2): each visitor gets a private copy of the demo companies (Dressup,
Extra.ge, Solana, Auto Import — the `demo_companies` rows), gone after 24 hours.

The account carries the demo flag, has no password and no authenticator: its second step accepts only the demo
code, and only while the server is in demo mode with test payments (domain.DemoRule).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from control_plane.identity.domain import IdentityError, Step
from control_plane.identity.ports import Deps
from control_plane.identity.use_cases.common import Outcome, new_user_id
from control_plane.models import DemoCompany, Membership, Tenant, User

DEMO_LIFETIME = timedelta(hours=24)
DEMO_PLAN = "pro"
DEMO_PERSON = ("Nino", "B.")


@dataclass
class StartDemo:
    deps: Deps

    async def __call__(self, lang: str, ip: str | None, ua: str | None) -> Outcome:
        d = self.deps
        if not (d.policy.demo_mode and d.policy.payments_are_test):
            raise IdentityError("not_found", 404)
        rows = await d.store.demo_companies()
        if not rows:
            raise IdentityError("not_found", 404)  # no demo companies configured: no demo (fail closed)
        now, tag = d.clock.now(), secrets.token_hex(5)
        tenants = [_tenant(row, tag, now) for row in rows]
        for tenant in tenants:
            d.store.add(tenant)
        await d.store.flush()
        user = User(
            id=new_user_id(),
            tenant_id=tenants[0].id,  # opens in the first company of the list
            email=f"demo-{tag}@demo.trustzenix.invalid",  # a reserved domain: no mail is ever sent
            email_verified_at=now,
            first_name=DEMO_PERSON[0],
            last_name=DEMO_PERSON[1],
            lang=lang if lang in ("ka", "en") else "ka",
            account_type="company",
            is_demo=True,
            onboarding_step=int(Step.DONE),
            onboarding_done_at=now,
            created_at=now,
        )
        d.store.add(user)
        await d.store.flush()
        for i, tenant in enumerate(tenants):  # the switcher keeps the list's order
            d.store.add(
                Membership(user_id=user.id, tenant_id=tenant.id, created_at=now + timedelta(microseconds=i))
            )
        token, _ = await d.store.new_session(
            user.id, "mfa", ip, ua
        )  # the second step is shown in the demo too
        await d.audit.record(
            "human", "auth.demo_started", {"user": user.id, "demo": True}, tenant_id=tenants[0].id
        )
        return Outcome(token=token, next="mfa", data={"tenant_ids": [t.id for t in tenants]})


def _tenant(row: DemoCompany, tag: str, now: datetime) -> Tenant:
    key = row.key.lower()
    return Tenant(
        id=f"tenant_demo_{tag}_{key}",
        slug=f"{key.replace('_', '-')}-{tag}",
        business=f"{row.business} (demo)",
        business_ka=f"{row.business_ka} (დემო)",
        person=" ".join(DEMO_PERSON),
        role="manager",
        plan_id=DEMO_PLAN,
        legal_form="llc",
        status="verified",
        kind="company",
        is_demo=True,
        expires_at=now + DEMO_LIFETIME,
        profile_code=row.profile_code,
        base_currency=row.base_currency,
        website=row.website,
        demo_key=row.key,
        created_at=now,
    )
