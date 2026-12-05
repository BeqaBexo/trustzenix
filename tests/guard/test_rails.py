# ruff: noqa: F811 — the shared `system` fixture is imported
"""ADR-0028 §D: every payment path on both card rails.

110 holds the amount on the card → approve captures it, reject releases it at once, a timeout releases it on
the next round. A paid purchase can be refunded (second factor, Idempotency-Key, audited) and frees the
limit. The company's rail is data (`payment_rail`)."""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from sqlmodel import select

from control_plane import clock, db, tenancy
from control_plane.guard import service as guard
from control_plane.guard.models import PaymentTransaction
from control_plane.models import AuditLog, PlatformSetting
from mock_tbc import flitt as flitt_double
from tests.guard.test_guard_service import _buy, _ledger, _limit, _nike, system  # noqa: F401
from tests.harness import System
from tests.identity import demo_sign_in
from tests.test_api import _client

pytestmark = pytest.mark.db


async def _tx(tid: str, tx_id: str) -> PaymentTransaction:
    with tenancy.use(tid):
        async with db.session_scope() as s:
            tx = await s.get(PaymentTransaction, tx_id)
            assert tx is not None
            return tx


async def _rail(c: httpx.AsyncClient, h: dict[str, str], rail: str) -> None:
    r = await c.put("/agent/settings", json={"changes": {"payment_rail": rail}}, headers=h)
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("rail", ["TBC", "FLITT"])
async def test_110_holds_the_amount_and_approve_captures_it(system: System, rail: str) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid, _rid, cid = await _nike(c)
        await _rail(c, h, rail)
        await _limit(c, h, industry=100000)
        tx = (await _buy(c, h, cid)).json()
        held = await _tx(tid, tx["id"])
        assert (held.status, held.bank_status, held.rail) == (110, "WaitingConfirm", rail.lower().replace(
            "tbc", "mock"))  # fmt: skip
        ok = await c.post(
            f"/guard/transactions/{tx['id']}/confirm", headers=h | {"Idempotency-Key": "confirm-key-1"}
        )
        assert ok.json()["status"] == 0, ok.text
        assert "amount_held" in [x["event"] for x in ok.json()["log"]]
        assert (await _tx(tid, tx["id"])).bank_status == "Succeeded"
    if rail == "FLITT":
        order = flitt_double.state.orders[held.bank_pay_id or ""]
        assert (order.preauth, order.captured) == (True, True)


async def test_reject_releases_the_hold_at_once_and_a_timeout_on_the_next_round(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid, _rid, cid = await _nike(c)
        await _rail(c, h, "FLITT")
        await _limit(c, h, industry=100000)
        tx = (await _buy(c, h, cid)).json()
        no = await c.post(
            f"/guard/transactions/{tx['id']}/reject", headers=h | {"Idempotency-Key": "reject-key-1"}
        )
        assert no.json()["status"] == 313
        first = await _tx(tid, tx["id"])
        assert first.bank_status == "Released"
        assert flitt_double.state.orders[first.bank_pay_id or ""].reversed_amount == first.amount_minor
        tx2 = (await _buy(c, h, cid, key="buy-key-2")).json()
        clock.freeze(clock.now() + timedelta(minutes=11))
        with tenancy.use(tid):
            assert await guard.expire_overdue() == 1
            assert await guard.release_holds(system.ctx) == 1
        clock.freeze(None)
        assert (await _tx(tid, tx2["id"])).bank_status == "Released"
    assert await _ledger(tid) == ["RESERVE", "RELEASE", "RESERVE", "RELEASE"]


@pytest.mark.parametrize("rail", ["TBC", "FLITT"])
async def test_a_paid_purchase_is_refunded_once_and_frees_the_limit(system: System, rail: str) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid, _rid, cid = await _nike(c)
        await _rail(c, h, rail)
        tx = (await _buy(c, h, cid)).json()
        assert tx["status"] == 0
        url, key = f"/guard/transactions/{tx['id']}/refund", h | {"Idempotency-Key": "refund-1"}
        r = await c.post(url, headers=key)
        assert r.status_code == 200, r.text
        assert "refunded" in [x["event"] for x in r.json()["log"]]
        assert (await c.post(url, headers=key)).json()["id"] == tx["id"]  # the same key: no second refund
        again = await c.post(url, headers=h | {"Idempotency-Key": "refund-2"})
        assert (again.status_code, again.json()["code"]) == (409, "not_refundable")
        assert (await c.get("/guard/limits", headers=h)).json()["global"]["used_minor"] == "0"
    assert (await _tx(tid, tx["id"])).bank_status == "Returned"
    assert await _ledger(tid) == ["RESERVE", "SETTLE", "ADJUST"]
    with tenancy.use(tid):
        async with db.session_scope() as s:
            kinds = (await s.exec(select(AuditLog.event))).all()
    assert "guard.refunded" in kinds


async def test_a_refused_hold_ends_the_purchase_and_moves_no_money(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid, _rid, cid = await _nike(c)
        await _rail(c, h, "FLITT")
        await _limit(c, h, industry=100000)
        with tenancy.use(None):
            async with db.session_scope() as s:  # a card token the rail does not know
                row = await s.get(PlatformSetting, "payments.flitt_test_rectoken")
                assert row is not None
                row.value = "unknown-token"
        tx = (await _buy(c, h, cid)).json()
        assert (tx["status"], tx["reason"]) == (313, "payment_declined")
    assert flitt_double.state.orders == {}
    assert await _ledger(tid) == ["RESERVE", "RELEASE"]


async def test_the_kill_switch_ends_the_agents_open_purchases_and_releases_holds(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid, _rid, cid = await _nike(c)
        await _rail(c, h, "FLITT")
        await _limit(c, h, industry=100000)
        with tenancy.use(tid):
            tx_id = await guard.start(system.ctx, cid, key="agent-key-1", by="agent", user_id=None)
        assert (await _tx(tid, tx_id)).bank_status == "WaitingConfirm"
        r = await c.post("/kill-switch", json={"engaged": True, "reason": "panic"}, headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["effects"]["agent_purchases_stopped"] == 1
        after = await _tx(tid, tx_id)
        assert (after.status, after.reason, after.bank_status) == (313, "kill_switch", "Released")
    assert await _ledger(tid) == ["RESERVE", "RELEASE"]
