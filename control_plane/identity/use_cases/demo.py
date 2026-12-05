"""Demo (ADR-0021 §3): every visitor gets a separate temporary company, gone after 24 hours.

The account carries the demo flag, has no password and no authenticator: its second step accepts only
999999, and only while the server is in demo mode with test payments (domain.DemoRule).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from control_plane.identity.domain import IdentityError, Step
from control_plane.identity.ports import Deps
from control_plane.identity.use_cases.common import Outcome, new_user_id
from control_plane.models import Membership, Tenant, User

DEMO_LIFETIME = timedelta(hours=24)
DEMO_PLAN = "pro"


@dataclass
class StartDemo:
    deps: Deps

    async def __call__(self, lang: str, ip: str | None, ua: str | None) -> Outcome:
        d = self.deps
        if not (d.policy.demo_mode and d.policy.payments_are_test):
            raise IdentityError("not_found", 404)
        now, tag = d.clock.now(), secrets.token_hex(5)
        tenant = Tenant(
            id=f"tenant_demo_{tag}",
            slug=f"demo-{tag}",
            business="Café “Sadarbazo” (demo)",
            business_ka="კაფე „სადარბაზო“ (დემო)",
            person="Nino B.",
            role="manager",
            plan_id=DEMO_PLAN,
            legal_form="llc",
            status="verified",
            kind="company",
            is_demo=True,
            expires_at=now + DEMO_LIFETIME,
            created_at=now,
        )
        user = User(
            id=new_user_id(),
            tenant_id=tenant.id,
            email=f"demo-{tag}@demo.trustzenix.invalid",  # a reserved domain: no mail is ever sent
            email_verified_at=now,
            first_name="Nino",
            last_name="B.",
            lang=lang if lang in ("ka", "en") else "ka",
            account_type="company",
            is_demo=True,
            onboarding_step=int(Step.DONE),
            onboarding_done_at=now,
            created_at=now,
        )
        d.store.add(tenant)
        d.store.add(user)
        await d.store.flush()
        d.store.add(Membership(user_id=user.id, tenant_id=tenant.id, created_at=now))
        extra = await self._industry_companies(user, tag, now)
        token, _ = await d.store.new_session(
            user.id, "mfa", ip, ua
        )  # the second step is shown in the demo too
        await d.audit.record(
            "human", "auth.demo_started", {"user": user.id, "demo": True}, tenant_id=tenant.id
        )
        return Outcome(token=token, next="mfa", data={"tenant_id": tenant.id, "industry_tenants": extra})

    async def _industry_companies(self, user: User, tag: str, now: datetime) -> list[str]:
        """The visitor's private copy of every active demo company (spec v2.1 §2.2), in the list's order;
        each lives and is purged with the visitor's demo."""
        d, ids = self.deps, []
        for i, row in enumerate(await d.store.demo_companies(), start=1):
            key = row.key.lower()
            tenant = Tenant(
                id=f"tenant_demo_{tag}_{key}",
                slug=f"{key.replace('_', '-')}-{tag}",
                business=f"{row.business} (demo)",
                business_ka=f"{row.business_ka} (დემო)",
                person="Nino B.",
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
            d.store.add(tenant)
            await d.store.flush()
            # the café stays first in the switcher; the industries follow in the list's order
            d.store.add(
                Membership(user_id=user.id, tenant_id=tenant.id, created_at=now + timedelta(microseconds=i))
            )
            ids.append(tenant.id)
        return ids
