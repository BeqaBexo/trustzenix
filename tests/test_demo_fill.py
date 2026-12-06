# ruff: noqa: F811 — the shared `system` fixture is imported
"""ADR-0032: a visitor's Auto Import demo company gets sample activity through the real services, so every
page has something to show: paid, refunded, waiting for approval (amount held), rejected (released),
waiting for the overall limit, and a request still watching the market."""

from __future__ import annotations

import pytest
from sqlmodel import select

from control_plane import db, tenancy
from control_plane.demo_data import fill
from control_plane.guard.models import PaymentTransaction
from control_plane.journal.models import Request
from control_plane.models import Mandate, NotificationRecipient, Tenant
from tests.guard.test_guard_service import system  # noqa: F401
from tests.harness import System
from tests.identity import demo_sign_in
from tests.journal.test_agent import _company
from tests.test_api import _client

pytestmark = pytest.mark.db


async def test_the_auto_demo_company_shows_every_state(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        _h, tid = await _company(c, "AUTO_AUCTION_AI")
    assert await fill.fill(system.ctx, tid, system.enter_card) == 6
    with tenancy.use(tid):
        async with db.session_scope() as s:
            requests = {r.id: r for r in (await s.exec(select(Request))).all()}
            txs = (await s.exec(select(PaymentTransaction))).all()
    by_title = {requests[t.request_id].title: (t.status, t.bank_status) for t in txs}
    assert by_title == {
        "Camry 2019 · clean title": (0, "Succeeded"),
        "Elantra · taxi fleet": (0, "Returned"),
        "BMW X5 2022 · for a client": (110, "WaitingConfirm"),
        "Camry 2017 · China": (313, "Released"),
        "Camry 2020 · China": (120, None),
    }, {requests[t.request_id].title: (t.status, t.bank_status, t.reason) for t in txs}
    watching = next(r for r in requests.values() if r.title.startswith("RAV4"))
    assert watching.status == "WATCHING"
    with tenancy.use(tid):
        async with db.session_scope() as s:
            to = {(r.event, r.channel) for r in (await s.exec(select(NotificationRecipient))).all()}
    assert ("approval_needed", "sms") in to
    with tenancy.use(tid):
        async with db.session_scope() as s:
            m = (await s.exec(select(Mandate).where(Mandate.status == "active"))).one()
    assert m.rec_id_enc is not None  # the card is bound on the (mock) bank page
    assert m.body_json["terms"]["limits"]["per_order_cap"] == "80000.00"
    assert len(to) == 4


async def test_only_an_industry_with_a_plan_and_a_demo_company_is_filled(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        _h, fashion = await _company(c, "FASHION_DISCOUNT")
        _h, auto = await _company(c, "AUTO_AUCTION_AI")
    assert await fill.fill(system.ctx, fashion) == 0  # no sample file for this industry yet
    with tenancy.use(None):
        async with db.session_scope() as s:
            t = await s.get(Tenant, auto)
            assert t is not None
            t.is_demo = False
    assert await fill.fill(system.ctx, auto) == 0  # a real company is never filled
