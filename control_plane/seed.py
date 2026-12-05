"""Demo data (spec §14.2 `make seed`): plans, the café, merchant registry, a signed mandate with the card
bound through MockTBC, and 560 GEL already spent this month.
Idempotent; `reset` wipes and re-seeds (demo only).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import yaml
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, db, tenancy
from control_plane.auth import passwords
from control_plane.auth.service import normalise_email
from control_plane.content import seed as content_seed
from control_plane.context import AppContext
from control_plane.ids import new_id
from control_plane.industries import catalog, paths
from control_plane.journal import seed as journal_seed
from control_plane.mandates import service as mandates
from control_plane.mandates.schema import Constraints, Limits, MandateTerms
from control_plane.models import (
    DemoCompany,
    IndustryParameter,
    IndustryProfile,
    KillSwitch,
    Mandate,
    Membership,
    Merchant,
    NotificationPrefs,
    Payment,
    Plan,
    Tenant,
    User,
)
from control_plane.notify.notifier import DEFAULT_EVENTS

MERCHANTS_DIR = Path(__file__).resolve().parents[1] / "merchants"
SOURCE_TEXT = (
    "თვეში 900 ლარამდე, ყავა, ჭიქები, სახურავები და რძე, მხოლოდ ნაცნობი მომწოდებლები. "
    "300 ლარზე მეტი — მკითხე."
)
PLANS = {
    "basic": {
        "active_mandates": 1,
        "approval_channels": ["web"],
        "sms_per_month": 0,
        "merchants": 2,
        "csv_import": False,
        "human_not_present": False,
        "dispute_pack": False,
    },
    "pro": {
        "active_mandates": 3,
        "approval_channels": ["web", "telegram", "sms"],
        "sms_per_month": 100,
        "merchants": 10,
        "csv_import": True,
        "human_not_present": True,
        "dispute_pack": True,
    },
    "business": {
        "active_mandates": None,
        "approval_channels": ["web", "telegram", "sms", "ciba_mock"],
        "sms_per_month": 1000,
        "merchants": None,
        "csv_import": True,
        "human_not_present": True,
        "dispute_pack": True,
    },
}
EnterCard = Callable[[str], Awaitable[None]]
log = logging.getLogger("seed")
DEMO_TENANT_ID = "tenant_sadarbazo"


def demo_terms() -> MandateTerms:
    now = clock.now()
    local = clock.local(now)
    return MandateTerms(
        source_text=SOURCE_TEXT,
        limits=Limits(
            monthly_cap=Decimal("900.00"),
            per_order_cap=Decimal("600.00"),
            approval_threshold=Decimal("300.00"),
        ),
        allowed_categories=["coffee_beans", "cups", "lids", "milk"],
        allowed_merchants=["merchant_kava", "merchant_marcvali"],
        constraints=Constraints(max_delivery_days=3, min_quality_score=70),
        valid_from=local.replace(day=1, hour=0, minute=0, second=0, microsecond=0),
        valid_until=now + timedelta(days=60),
    )


async def _owner(ctx: AppContext, s: AsyncSession) -> None:
    """The tenant owner's account (ADR-0015). A password only when OWNER_PASSWORD is set (never a default)."""
    email = normalise_email(ctx.settings.owner_email)
    if (await s.exec(select(User).where(User.email == email))).first():
        return
    user_id = new_id("usr")
    password = ctx.settings.owner_password.get_secret_value()
    if password and (error := passwords.policy_error(password, email)):
        raise ValueError(f"OWNER_PASSWORD rejected: {error}")
    s.add(
        User(
            id=user_id,
            tenant_id=DEMO_TENANT_ID,
            email=email,
            role="owner",
            account_type="company",
            password_hash=await passwords.hash_password(password) if password else None,
            password_changed_at=clock.now() if password else None,
            email_verified_at=clock.now(),
        )
    )
    await s.flush()
    s.add(Membership(user_id=user_id, tenant_id=DEMO_TENANT_ID))  # onboarding (ADR-0021 §5) still to do


async def _platform(ctx: AppContext) -> None:
    """Platform rows (no company): plans, the demo company itself and the shared merchant registry."""
    async with db.session_scope() as s:
        for plan_id, limits in PLANS.items():
            plan = await s.get(Plan, plan_id)
            if plan is None:
                s.add(Plan(id=plan_id, name=plan_id.title(), limits_json=limits))
            else:  # plans are data: keep the stored entitlements in step with this file
                plan.limits_json = limits
        await s.flush()
        await _industries(s)
        await journal_seed.shared(s)
        await content_seed.shared(s)
        if not await s.get(Tenant, DEMO_TENANT_ID):
            s.add(
                Tenant(
                    id=DEMO_TENANT_ID,
                    business="Café “Sadarbazo”",
                    business_ka="კაფე „სადარბაზო“",
                    person="Nino B.",
                    role="manager",
                    plan_id="pro",
                    slug="sadarbazo",
                    legal_form="llc",
                    status="verified",
                )
            )
        await s.flush()
        await _owner(ctx, s)
        await _merchants(ctx, s)


async def _industries(s: AsyncSession) -> None:
    """Industry profiles and the demo-company list from industries/catalog.json (data, kept in step)."""
    data = catalog.load()
    columns = ("code", "lifecycle", "name_ka", "name_en", "template_json")
    for full in data["profiles"]:
        row = {k: full[k] for k in columns} | {"default_settings_json": full["default_settings"]}
        profile = await s.get(IndustryProfile, row["code"]) or IndustryProfile(**row)
        for k, v in row.items():
            setattr(profile, k, v)
        s.add(profile)
    await s.flush()
    for full in data["profiles"]:  # the parameter dictionary of each industry type
        for p in full["parameters"]:
            existing = (
                await s.exec(
                    select(IndustryParameter).where(
                        IndustryParameter.profile_code == full["code"], IndustryParameter.key == p["key"]
                    )
                )
            ).first()
            param = existing or IndustryParameter(profile_code=full["code"], **p)
            for k, v in p.items():
                setattr(param, k, v)
            param.default_value = paths.read(full["default_settings"], p["path"])
            s.add(param)
    await s.flush()
    for row in data["demo_companies"]:
        company = await s.get(DemoCompany, row["key"]) or DemoCompany(**row)
        for k, v in row.items():
            setattr(company, k, v)
        s.add(company)
    await s.flush()


async def _company(ctx: AppContext, tenant_id: str = DEMO_TENANT_ID) -> None:
    """A company's own default settings (run inside its context)."""
    async with db.session_scope() as s:
        if not await s.get(NotificationPrefs, tenant_id):
            s.add(
                NotificationPrefs(
                    quiet_hours_json={"from": "22:00", "to": "08:00", "tz": "Asia/Tbilisi"},
                    events_json=DEFAULT_EVENTS,
                )
            )
        if not await s.get(KillSwitch, tenant_id):
            s.add(KillSwitch(engaged=False))


async def _merchants(ctx: AppContext, s: AsyncSession) -> None:
    """Shared (platform) merchants from merchants/*/merchant.yaml."""
    for meta_file in sorted(MERCHANTS_DIR.glob("*/merchant.yaml")):
        meta = yaml.safe_load(meta_file.read_text(encoding="utf-8"))
        public = (
            ctx.keys.public_b64(meta["id"])
            if ctx.keys.exists(meta["id"])
            else __import__("control_plane.mandates.signer", fromlist=["public_key_b64"]).public_key_b64(
                ctx.keys.generate(meta["id"])
            )
        )
        url = {
            "merchant_kava": ctx.settings.merchant_kava_url,
            "merchant_marcvali": ctx.settings.merchant_marcvali_url,
            "merchant_mshenebeli": ctx.settings.merchant_mshenebeli_url,
        }.get(meta["id"], "")
        row = await s.get(Merchant, meta["id"])
        if row is None:
            s.add(
                Merchant(
                    id=meta["id"],
                    name_ka=meta["name_ka"],
                    name_en=meta["name_en"],
                    url=url,
                    public_key_b64=public,
                    payee=meta["payee"],
                    trust=int(meta["trust"]),
                    accepted_rails=list(meta.get("accepted_rails", ["tbc"])),
                    solana_wallet=meta.get("solana_wallet"),
                )
            )
        else:  # the registry follows merchant.yaml (payee wallet only from here, R3)
            row.public_key_b64 = public
            row.accepted_rails = list(meta.get("accepted_rails", ["tbc"]))
            row.solana_wallet = meta.get("solana_wallet")


async def seed(ctx: AppContext, enter_card: EnterCard | None = None) -> dict[str, str]:
    """Create everything once. `enter_card(url)` plays the owner on the bank's card page (mock only)."""
    with tenancy.use(None):
        await _platform(ctx)
    with tenancy.use(DEMO_TENANT_ID):
        await _company(ctx)
        return await _demo_mandate(ctx, enter_card)


async def _demo_mandate(ctx: AppContext, enter_card: EnterCard | None) -> dict[str, str]:
    async with db.session_scope() as s:
        if await mandates.active(s):
            return {"status": "already_seeded"}
        m, approval_url = await mandates.create_and_bind(ctx, s, demo_terms())
        pk = m.pk
        local = clock.local(clock.now())
        s.add(
            Payment(
                id=new_id("pay"),
                purpose="seed",
                provider="seed",
                merchant_payment_id="seed-history",
                status="Succeeded",
                amount_minor=56000,
                confirmed_minor=56000,
                created_at=local.replace(day=1, hour=9, minute=0, second=0, microsecond=0),
            )
        )
    if approval_url and enter_card:
        await enter_card(approval_url)
        async with db.session_scope() as s:
            m = await s.get(Mandate, pk)
            assert m is not None
            await mandates.finalize_binding(ctx, s, m)
    async with db.session_scope() as s:
        m = await s.get(Mandate, pk)
        return {"status": m.status if m else "missing", "approval_url": approval_url or ""}


async def company_defaults(ctx: AppContext, tenant_id: str) -> None:
    """A new company's own rows (notification settings, kill switch); safe to call again."""
    with tenancy.use(tenant_id):
        await _company(ctx, tenant_id)


async def populate_demo_company(ctx: AppContext, tenant_id: str) -> None:
    """A visitor's demo company (ADR-0021 §3): default settings and its sample mandate,
    its card entered on the mock bank page. On failure the demo stays empty but usable (logged)."""
    with tenancy.use(tenant_id):
        await _company(ctx, tenant_id)
        try:
            enter = http_enter_card if ctx.settings.payment_provider == "mock" else None
            await _demo_mandate(ctx, enter)
        except Exception:
            log.exception("demo company %s: sample mandate not created", tenant_id)


async def reset(ctx: AppContext, enter_card: EnterCard | None = None) -> dict[str, str]:
    """DEMO only: wipe every table (audit chain restarts) and seed again, as the schema owner."""
    if not ctx.settings.demo_mode:
        raise RuntimeError("reset is only available in demo mode")
    owner_url = ctx.settings.database_owner_url.get_secret_value()
    if not owner_url:
        raise RuntimeError("reset needs DATABASE_OWNER_URL (the app role cannot truncate)")
    owner = create_async_engine(owner_url, poolclass=NullPool)
    try:
        await _truncate_all(owner)
    finally:
        await owner.dispose()
    result = await seed(ctx, enter_card)
    from control_plane.merchant_import.service import load_hosted

    await load_hosted(ctx)  # imported merchants were wiped too: drop them from the gateway
    return result


async def _truncate_all(owner: AsyncEngine) -> None:
    async with owner.begin() as conn:
        tables = [
            r[0]
            for r in (
                await conn.execute(
                    text(
                        "SELECT tablename FROM pg_tables "
                        "WHERE schemaname='public' AND tablename <> 'alembic_version'"
                    )
                )
            ).all()
        ]
        await conn.execute(text("ALTER TABLE audit_log DISABLE TRIGGER USER"))
        await conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))
        await conn.execute(text("ALTER TABLE audit_log ENABLE TRIGGER USER"))


async def http_enter_card(approval_url: str) -> None:
    """Mock only: submit the MockTBC hosted card page like the owner would (via the internal mock URL)."""
    from urllib.parse import urlparse

    import httpx

    from control_plane.config import get_settings

    target = get_settings().mock_tbc_url.rstrip("/") + urlparse(approval_url).path
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
        await client.post(target, data={"card": "4417 1234 5678 4417"})
