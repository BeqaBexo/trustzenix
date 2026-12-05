"""Guard Service (ADR-0024, the user's payment spec): a journal candidate is bought only through the Guard.

0 within limits · 110 above the industry limit (confirm / reject / timeout) · 120 above the overall limit
(waits, re-checked) · 313 final with a reason. Same key → same transaction; an unknown bank state is never
paid.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from sqlmodel import select

from control_plane import clock, db, tenancy
from control_plane.guard import service as guard
from control_plane.guard import worker
from control_plane.guard.models import LedgerEntry
from control_plane.journal import agent
from control_plane.models import Notification
from control_plane.payments.base import PaymentRejected, PaymentUnknown
from control_plane.seed import seed
from tests.harness import System, build_system
from tests.identity import demo_sign_in
from tests.journal.test_agent import _company, _submit
from tests.test_api import _client

pytestmark = pytest.mark.db
HEADER = {"title": "Spring", "need_by": "2027-02-15", "purchase_mode": "SHOW_ME"}
NIKE = {  # 6 pairs × 229.00 = 1 374.00 ₾ (SUP-A-901)
    "name": "Nike Air Max 90",
    "brand": {"Nike": "must"},
    "category": "FOOTWEAR",
    "size_run": "40:3, 41:3",
    "condition": "NEW_ORIGINAL",
    "max_unit_price": "250",
}
PUMA = {
    "name": "Puma Suede",
    "brand": {"Puma": "must"},
    "category": "FOOTWEAR",
    "size_run": "42:2",
    "condition": "NEW_ORIGINAL",
    "max_unit_price": "100",
}


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:  # type: ignore[no-untyped-def]
    sys_ = build_system(tmp_path, migrated)
    await seed(sys_.ctx, sys_.enter_card)
    return sys_


async def _nike(c: httpx.AsyncClient, mode: str = "SHOW_ME") -> tuple[dict[str, str], str, int, int]:
    """A fashion company's two-line request with candidates.

    Returns headers, company, request and the Nike candidate."""
    h, tid = await _company(c, "FASHION_DISCOUNT")
    rid = await _submit(c, h, HEADER | {"purchase_mode": mode}, [NIKE, PUMA])
    with tenancy.use(tid):
        await agent.process_outbox()
    items = (await c.get(f"/requests/{rid}/candidates", headers=h)).json()["items"]
    cid = next(i["id"] for i in items if i["external_ref"] == "SUP-A-901" and i["line_no"] == 1)
    return h, tid, rid, cid


async def _buy(c: httpx.AsyncClient, h: dict[str, str], cid: int, key: str = "buy-key-1") -> httpx.Response:
    return await c.post("/guard/evaluate", json={"candidate_id": cid}, headers=h | {"Idempotency-Key": key})


async def _limit(
    c: httpx.AsyncClient, h: dict[str, str], industry: int | None = None, overall: int | None = None
) -> None:
    if industry is not None:
        changes = {"industry_24h_limit": industry, "max_order_amount": industry}  # an order fits in a day
        r = await c.put("/industry/settings", json={"changes": changes}, headers=h)
        assert r.status_code == 200, r.text
    if overall is not None:
        r = await c.put("/agent/settings", json={"changes": {"global_24h_limit": overall}}, headers=h)
        assert r.status_code == 200, r.text


async def _ledger(tid: str) -> list[str]:
    with tenancy.use(tid):
        async with db.session_scope() as s:
            return [e.kind for e in (await s.exec(select(LedgerEntry).order_by(LedgerEntry.id))).all()]


async def test_within_limits_it_pays_at_once_and_the_line_is_bought(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid, rid, cid = await _nike(c)
        r = await _buy(c, h, cid)
        assert r.status_code == 200, r.text
        tx = r.json()
        assert (tx["status"], tx["amount_minor"], tx["qty"], tx["initiated_by"]) == (0, "137400", 6, "user")
        assert [x["event"] for x in tx["log"]] == ["requested", "paying", "paid"]
        assert {chk["scope"] for chk in tx["checks"]} == {"GLOBAL", "INDUSTRY"}
        again = await _buy(c, h, cid)  # same key: the same answer, never a second payment
        assert again.json()["id"] == tx["id"]
        other = await _buy(c, h, cid, key="buy-key-2")
        assert (other.status_code, other.json()["code"]) == (409, "not_buyable")
        req = (await c.get(f"/requests/{rid}", headers=h)).json()
        assert req["status"] == "PARTIALLY_FULFILLED"  # Puma is still open (one payment per line)
        items = (await c.get(f"/requests/{rid}/candidates", headers=h)).json()["items"]
        assert next(i for i in items if i["id"] == cid)["status"] == "BOUGHT"
        events = [e["type"] for e in (await c.get(f"/requests/{rid}/events", headers=h)).json()["items"]]
        assert {"purchase_started", "purchase_paid"} <= set(events)
        used = (await c.get("/guard/limits", headers=h)).json()
        assert used["industries"][0]["used_minor"] == "137400"
    assert await _ledger(tid) == ["RESERVE", "SETTLE"]


async def test_above_the_industry_limit_it_asks_and_a_confirm_pays(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid, _rid, cid = await _nike(c)
        await _limit(c, h, industry=100000)  # 1 000 ₾ < 1 374 ₾
        tx = (await _buy(c, h, cid)).json()
        assert tx["status"] == 110
        assert tx["expires_at"] is not None
        with tenancy.use(tid):
            async with db.session_scope() as s:
                mails = (await s.exec(select(Notification).where(Notification.channel == "email"))).all()
        assert any("დასტური" in (m.payload_json or {}).get("text", "") for m in mails)  # the starter is told
        ok = await c.post(
            f"/guard/transactions/{tx['id']}/confirm", headers=h | {"Idempotency-Key": "confirm-1"}
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["status"] == 0
        assert ok.json()["id"] == tx["id"]  # the same transaction id from 110 to 0
    assert await _ledger(tid) == ["RESERVE", "SETTLE"]


async def test_a_rejected_or_expired_approval_ends_in_313_and_frees_the_limit(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid, rid, cid = await _nike(c)
        await _limit(c, h, industry=100000)
        tx = (await _buy(c, h, cid)).json()
        no = await c.post(
            f"/guard/transactions/{tx['id']}/reject", headers=h | {"Idempotency-Key": "reject-1"}
        )
        assert (no.json()["status"], no.json()["reason"]) == (313, "rejected_by_user")
        assert (await c.get(f"/requests/{rid}", headers=h)).json()["status"] == "CANDIDATES_READY"
        assert (await c.get("/guard/limits", headers=h)).json()["global"]["used_minor"] == "0"
        tx2 = (await _buy(c, h, cid, key="buy-key-2")).json()  # the candidate can be bought again
        assert tx2["status"] == 110
        clock.freeze(clock.now() + timedelta(minutes=11))
        with tenancy.use(tid):
            assert await guard.expire_overdue() == 1
        late = (await c.get(f"/guard/transactions/{tx2['id']}", headers=h)).json()
        assert (late["status"], late["reason"]) == (313, "approval_expired")
    assert await _ledger(tid) == ["RESERVE", "RELEASE", "RESERVE", "RELEASE"]


async def test_above_the_overall_limit_it_waits_and_pays_when_there_is_room(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid, _rid, cid = await _nike(c)
        await _limit(c, h, overall=100000)
        tx = (await _buy(c, h, cid)).json()
        assert tx["status"] == 120
        with tenancy.use(tid):
            assert await guard.retry_waiting(system.ctx) == 0  # not yet time to look
        await _limit(c, h, overall=5000000)
        clock.freeze(clock.now() + timedelta(minutes=1))
        with tenancy.use(tid):
            await guard.retry_waiting(system.ctx)
        done = (await c.get(f"/guard/transactions/{tx['id']}", headers=h)).json()
        assert done["status"] == 0
        assert [x["event"] for x in done["log"]] == ["requested", "waiting_global_limit", "paying", "paid"]


async def test_a_raised_price_is_never_paid(system: System, owner_url: str) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid, _rid, cid = await _nike(c)
        await _set_offer(owner_url, price=22900 * 2)
        raised = (await _buy(c, h, cid)).json()
        assert (raised["status"], raised["reason"]) == (313, "revalidation_failed")
        again = await _buy(c, h, cid, key="buy-key-2")  # that offer is gone for good
        assert (again.status_code, again.json()["code"]) == (409, "not_buyable")
    assert await _ledger(tid) == []


async def test_a_closed_lot_is_never_paid(system: System, owner_url: str) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _tid, _rid, cid = await _nike(c)
        await _set_offer(owner_url, price=22900, active=False)
        closed = (await _buy(c, h, cid)).json()
        assert (closed["status"], closed["reason"]) == (313, "lot_closed")


async def test_a_lot_gone_while_waiting_for_approval_cancels(system: System, owner_url: str) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _tid, _rid, cid = await _nike(c)
        await _limit(c, h, industry=100000)
        tx = (await _buy(c, h, cid)).json()
        await _set_offer(owner_url, price=22900, active=False)
        ok = await c.post(
            f"/guard/transactions/{tx['id']}/confirm", headers=h | {"Idempotency-Key": "confirm-1"}
        )
        assert (ok.json()["status"], ok.json()["reason"]) == (313, "lot_closed")


async def test_the_bank_declining_releases_and_an_unknown_state_is_never_paid(
    system: System, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def declined(*_a: Any, **_k: Any) -> None:
        raise PaymentRejected(400, "Bad Request", "card declined", "Declined")

    async def unknown(*_a: Any, **_k: Any) -> None:
        raise PaymentUnknown("timeout")

    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid, _rid, cid = await _nike(c)
        monkeypatch.setattr(system.ctx.payments, "execute", declined)
        tx = (await _buy(c, h, cid)).json()
        assert (tx["status"], tx["reason"]) == (313, "payment_declined")
        monkeypatch.setattr(system.ctx.payments, "execute", unknown)
        tx2 = (await _buy(c, h, cid, key="buy-key-2")).json()
        assert tx2["status"] == -1  # neither paid nor failed: the reservation stays
        assert (await c.get("/guard/limits", headers=h)).json()["global"]["used_minor"] == "137400"
        with tenancy.use(tid):
            assert await guard.stalled(system.ctx) == 0  # already sent once: never sent again
    assert await _ledger(tid) == ["RESERVE", "RELEASE", "RESERVE"]


async def test_the_agent_buys_by_itself_only_when_the_company_allows_it(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid, _rid, _cid = await _nike(c, mode="AUTO_BUY")
        with tenancy.use(tid):
            assert await worker.auto_buy(system.ctx) == 0  # automatic purchase is off by default
        r = await c.put(
            "/agent/settings",
            json={"changes": {"auto_buy_enabled": True, "auto_buy_max_amount": 200000}},
            headers=h,
        )
        assert r.status_code == 200, r.text
        rid2 = await _submit(c, h, HEADER | {"purchase_mode": "AUTO_BUY"}, [NIKE])
        with tenancy.use(tid):
            await agent.process_outbox()
            assert await worker.auto_buy(system.ctx) == 1
        bought = (await c.get(f"/guard/transactions?request_id={rid2}", headers=h)).json()["items"]
        assert [(t["status"], t["initiated_by"]) for t in bought] == [(0, "agent")]
        assert (await c.get(f"/requests/{rid2}", headers=h)).json()["status"] == "FULFILLED"


async def test_another_company_cannot_see_or_answer_a_transaction(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _tid, _rid, cid = await _nike(c)
        tx = (await _buy(c, h, cid)).json()
        h2, _ = await _company(c, "AUTO_AUCTION_AI")
        assert (await c.get(f"/guard/transactions/{tx['id']}", headers=h2)).status_code == 404
        no = await c.post(
            f"/guard/transactions/{tx['id']}/reject", headers=h2 | {"Idempotency-Key": "reject-other"}
        )
        assert no.status_code == 404


async def _set_offer(owner_url: str, price: int, active: bool = True) -> None:
    """Demo feeds are platform data: changed as the owner, like a source would change a lot."""
    engine = create_async_engine(owner_url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE source_offers SET price_minor = :p, active = :a WHERE external_ref = 'SUP-A-901'"),
            {"p": price, "a": active},
        )
    await engine.dispose()
