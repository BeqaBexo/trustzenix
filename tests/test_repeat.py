"""US-16 Human-Not-Present repeat purchases: schedule, autonomous payment up to the cap, owner asked above."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlmodel import select

from control_plane import clock, db
from control_plane.errors import AppError
from control_plane.mandates import service as mandates
from control_plane.mandates.schema import Limits, MandateTerms
from control_plane.models import (
    Approval,
    KillSwitch,
    Mandate,
    Payment,
    PaymentToken,
    PolicyDecision,
    RepeatOrder,
    Run,
)
from control_plane.repeat import service as repeat
from control_plane.seed import DEMO_TENANT_ID as TENANT_ID
from control_plane.seed import demo_terms, seed
from tests.harness import System, build_system

pytestmark = pytest.mark.db
TASK = "შეუკვეთე 500 ჭიქა და 2 კგ ყავა"  # the replayed agent builds a 340 ₾ cart


def test_next_slot_is_the_next_selected_weekday_in_tbilisi() -> None:
    monday_10 = datetime(2026, 12, 7, 10, 0, tzinfo=clock.TBILISI)
    assert repeat.next_slot([0], "09:00", monday_10) == datetime(2026, 12, 14, 9, 0, tzinfo=clock.TBILISI)
    assert repeat.next_slot([0, 3], "09:00", monday_10) == datetime(2026, 12, 10, 9, 0, tzinfo=clock.TBILISI)
    assert repeat.next_slot([0], "11:30", monday_10) == datetime(2026, 12, 7, 11, 30, tzinfo=clock.TBILISI)


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:
    sys_ = build_system(tmp_path, migrated)
    assert (await seed(sys_.ctx, sys_.enter_card))["status"] == "active"
    terms = MandateTerms.model_validate(
        demo_terms().model_dump()
        | {
            "limits": Limits(
                monthly_cap=Decimal("900"), per_order_cap=Decimal("600"), approval_threshold=Decimal("400")
            )
        }
    )
    async with db.session_scope() as s:
        m, url = await mandates.create_and_bind(sys_.ctx, s, terms)
        pk = m.pk
    if url:
        await sys_.enter_card(url)
    async with db.session_scope() as s:
        m = await s.get(Mandate, pk)
        assert m is not None
        await mandates.finalize_binding(sys_.ctx, s, m)
    return sys_


async def _order(cap: str) -> str:
    async with db.session_scope() as s:
        order = await repeat.create(s, TASK, "ka", [0, 1, 2, 3, 4, 5, 6], "09:00", int(Decimal(cap) * 100))
        return order.id


async def _make_due(order_id: str) -> None:
    """The slot is now (merchant quotes are signed on real time, so the clock is not moved)."""
    async with db.session_scope() as s:
        order = await s.get(RepeatOrder, order_id)
        assert order is not None
        order.next_run_at = clock.now() - timedelta(seconds=1)


async def _due(system: System, order_id: str) -> str:
    await _make_due(order_id)
    started = await repeat.run_due(system.ctx, wait=True)
    assert len(started) == 1
    return started[0]


async def test_cap_cannot_exceed_the_approval_threshold(system: System) -> None:
    with pytest.raises(AppError) as refused:
        await _order("400.01")
    assert refused.value.code == "repeat_cap_over_threshold"


async def test_within_the_cap_the_agent_pays_without_the_owner(system: System) -> None:
    order_id = await _order("350")
    run_id = await _due(system, order_id)
    async with db.session_scope() as s:
        run = await s.get(Run, run_id)
        assert run is not None
        assert (run.mode, run.repeat_id, run.status) == ("hnp", order_id, "paid_hold")
        assert not (await s.exec(select(Approval).where(Approval.run_id == run_id))).first()
        p = (await s.exec(select(Payment).where(Payment.run_id == run_id))).one()
        token = await s.get(PaymentToken, p.token_id)
        assert token is not None
        assert token.body_json["human_present"] is False  # AP2 v0.2 Human-Not-Present
        order = await s.get(RepeatOrder, order_id)
        assert order is not None
        assert order.last_run_id == run_id
        assert order.next_run_at is not None
        assert order.next_run_at > clock.now()


async def test_above_the_cap_the_owner_is_asked(system: System) -> None:
    order_id = await _order("200")
    run_id = await _due(system, order_id)
    async with db.session_scope() as s:
        run = await s.get(Run, run_id)
        assert run is not None
        assert run.status == "awaiting_approval"
        decision = (await s.exec(select(PolicyDecision))).all()[-1]
        asks = [c["code"] for c in decision.checks_json if c["status"] == "needs_approval"]
        assert "over_repeat_cap" in asks
        assert not (await s.exec(select(Payment).where(Payment.run_id == run_id))).first()


async def test_slot_is_skipped_while_the_previous_run_is_open_or_kill_switch(system: System) -> None:
    order_id = await _order("200")
    await _due(system, order_id)  # leaves an approval pending
    await _make_due(order_id)
    assert await repeat.run_due(system.ctx, wait=True) == []
    async with db.session_scope() as s:
        ks = await s.get(KillSwitch, TENANT_ID)
        assert ks is not None
        ks.engaged = True
        order = await s.get(RepeatOrder, order_id)
        assert order is not None
        order.last_run_id = None
    await _make_due(order_id)
    assert await repeat.run_due(system.ctx, wait=True) == []
    async with db.session_scope() as s:
        from control_plane.models import AuditLog

        reasons = [
            a.payload_json["reason"]
            for a in (await s.exec(select(AuditLog).where(AuditLog.event == "repeat.skipped"))).all()
        ]
        assert reasons == ["previous_run_open", "kill_switch"]


async def test_paused_order_never_runs(system: System) -> None:
    order_id = await _order("350")
    async with db.session_scope() as s:
        await repeat.set_active(s, order_id, False)
    clock.freeze(clock.now() + timedelta(days=8))
    assert await repeat.run_due(system.ctx, wait=True) == []


async def test_plan_without_human_not_present_cannot_create(system: System) -> None:
    from control_plane.models import Tenant
    from control_plane.seed import DEMO_TENANT_ID as TENANT_ID

    async with db.session_scope() as s:
        tenant = await s.get(Tenant, TENANT_ID)
        assert tenant is not None
        tenant.plan_id = "basic"
    with pytest.raises(AppError) as refused:
        await _order("100")
    assert refused.value.code == "plan_feature"
