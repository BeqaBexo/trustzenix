"""Company isolation (ADR-0020 §1): Row-Level Security, per-company chains and switches, the resolver."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from sqlmodel import select

from control_plane import db, tenancy
from control_plane.audit import chain
from control_plane.errors import AppError
from control_plane.main import create_app
from control_plane.models import AuditLog, KillSwitch, Payment, Run, Tenant
from control_plane.security import secret
from control_plane.seed import DEMO_TENANT_ID, seed
from tests.harness import System, build_system

pytestmark = pytest.mark.db
OTHER = "tenant_other"


async def _other_company() -> None:
    with tenancy.use(None):
        async with db.session_scope() as s:
            s.add(
                Tenant(
                    id=OTHER, slug="other", business="Other LLC", person="Giorgi", role="owner", plan_id="pro"
                )
            )


async def _payment(pay_id: str) -> None:
    async with db.session_scope() as s:
        s.add(Payment(id=pay_id, provider="mock", merchant_payment_id=f"m-{pay_id}", status="Created"))


async def test_a_company_never_sees_another_companys_rows(pg: None) -> None:
    await _other_company()
    await _payment("pay_a")
    with tenancy.use(OTHER):
        await _payment("pay_b")
        async with db.session_scope() as s:
            assert await s.get(Payment, "pay_a") is None  # by id: hidden, not forbidden
            assert [p.id for p in (await s.exec(select(Payment))).all()] == ["pay_b"]
    async with db.session_scope() as s:
        assert [p.id for p in (await s.exec(select(Payment))).all()] == ["pay_a"]


async def test_writing_into_another_company_is_refused_by_the_database(pg: None) -> None:
    await _other_company()
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.session_scope() as s:
            s.add(
                Payment(
                    id="pay_x", tenant_id=OTHER, provider="mock", merchant_payment_id="m", status="Created"
                )
            )
    await _payment("pay_a")
    with tenancy.use(OTHER):  # moving a row away is refused too (it is not even visible)
        async with db.session_scope() as s:
            moved = await s.execute(text("UPDATE payments SET tenant_id = :t"), {"t": DEMO_TENANT_ID})
            assert moved.rowcount == 0  # type: ignore[attr-defined]


async def test_without_a_company_nothing_is_read_and_nothing_is_written(pg: None) -> None:
    await _payment("pay_a")
    with tenancy.use(None):
        async with db.session_scope() as s:
            assert (await s.exec(select(Payment))).all() == []
            assert (await s.exec(select(Run))).all() == []
        with pytest.raises(AppError, match="no company selected"):
            Payment(id="pay_z", provider="mock", merchant_payment_id="z", status="Created")


async def test_each_company_has_its_own_audit_chain_and_kill_switch(pg: None) -> None:
    await _other_company()
    async with db.session_scope() as s:
        s.add(KillSwitch(engaged=True))
        for i in range(3):
            await chain.append(s, "system", "a", {"i": i})
    with tenancy.use(OTHER):
        async with db.session_scope() as s:
            s.add(KillSwitch(engaged=False))
            entry = await chain.append(s, "system", "b", {})
            assert entry.seq == 1  # a fresh chain, not the 4th link of company A's
        async with db.session_scope() as s:
            assert await chain.verify(s) == {"valid": True, "length": 1, "broken_at": None}
            switch = await s.get(KillSwitch, OTHER)
            assert switch is not None
            assert switch.engaged is False
            assert await s.get(KillSwitch, DEMO_TENANT_ID) is None
    async with db.session_scope() as s:
        assert await chain.verify(s) == {"valid": True, "length": 3, "broken_at": None}
        assert {r.tenant_id for r in (await s.exec(select(AuditLog))).all()} == {DEMO_TENANT_ID}


async def test_the_resolver_names_only_the_company(pg: None) -> None:
    await _other_company()
    with tenancy.use(OTHER):
        await _payment("pay_b")
    assert await db.resolve_tenant("payment", "pay_b") == OTHER
    assert await db.resolve_tenant("payment", "m-pay_b") == OTHER
    assert await db.resolve_tenant("payment", "nope") is None
    with pytest.raises(ValueError, match="unknown reference kind"):
        await db.resolve_tenant("users", "x")


async def test_the_server_refuses_a_role_that_bypasses_rls(pg: None, owner_url: str) -> None:
    await db.check_role_is_safe()  # the tests' app role is fine
    db.configure(owner_url)
    try:
        with pytest.raises(RuntimeError, match="app role"):
            await db.check_role_is_safe()
    finally:
        await db.dispose()


async def test_the_app_role_cannot_touch_the_schema(pg: None, owner_url: str) -> None:
    with pytest.raises(DBAPIError, match="must be owner"):
        async with db.session_scope() as s:
            await s.execute(text("ALTER TABLE payments DISABLE ROW LEVEL SECURITY"))
    owner = create_async_engine(owner_url, poolclass=NullPool)
    async with owner.connect() as conn:
        force = (
            await conn.execute(text("SELECT relrowsecurity FROM pg_class WHERE relname = 'payments'"))
        ).scalar()
    await owner.dispose()
    assert force is True


# ── over HTTP: scripts name the company with X-Tenant ─────────────────────────────────────────────────────
@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:
    sys_ = build_system(tmp_path, migrated)
    await seed(sys_.ctx, sys_.enter_card)
    return sys_


@pytest.fixture
async def api(system: System) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(system.ctx, reconciler=False)
    token = secret(system.ctx.settings, "operator_token")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://cp",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        yield client


async def test_operator_calls_must_name_the_company_once_there_are_several(api: httpx.AsyncClient) -> None:
    assert (await api.get("/kill-switch")).status_code == 200  # one company: implied
    await _other_company()
    missing = await api.get("/kill-switch")
    assert missing.status_code == 400
    assert missing.json()["code"] == "tenant_required"
    assert (await api.get("/kill-switch", headers={"X-Tenant": "nobody"})).status_code == 404
    demo = (await api.get("/audit", headers={"X-Tenant": "sadarbazo"})).json()
    other = (await api.get("/audit", headers={"X-Tenant": "other"})).json()
    assert demo["items"]
    assert other["items"] == []
