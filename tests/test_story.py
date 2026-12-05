# ruff: noqa: F811 — the shared `system` fixture is imported
"""ADR-0028 §E: the demo story runs the real flow and shows every payment path on a demo company: 0 paid
at once · 110 the amount held · 120 waiting · reject → 313 + the hold released · the waiting one pays."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import httpx
import pytest
from sqlmodel import select

from control_plane import clock, db, tenancy
from control_plane.guard import service as guard
from control_plane.guard import worker
from control_plane.guard.models import PaymentTransaction
from control_plane.journal import agent
from control_plane.sources import service as sources
from tests.guard.test_guard_service import system  # noqa: F401
from tests.harness import System
from tests.identity import demo_sign_in
from tests.journal.test_agent import _company
from tests.test_api import _client

pytestmark = pytest.mark.db


def _shoe(pid: int, title: str, brand: str, price: str, stock: int, rating: float, minimum: int) -> dict:
    policies = {
        "warrantyInformation": "1 year warranty",
        "returnPolicy": "30 days return policy",
        "shippingInformation": "Ships in 1 week",
    }
    facts = {"stock": stock, "rating": rating, "minimumOrderQuantity": minimum, "category": "mens-shoes"}
    return {"id": pid, "title": title, "brand": brand, "price": price} | facts | policies


SHOES = [  # DummyJSON's men's shoes as of 2026-12 (prices in USD)
    _shoe(88, "Nike Air Jordan 1 Red And Black", "Nike", "149.99", 7, 4.77, 1),
    _shoe(89, "Nike Baseball Cleats", "Nike", "79.99", 12, 3.88, 3),
    _shoe(90, "Puma Future Rider Trainers", "Puma", "89.99", 90, 4.9, 10),
    _shoe(91, "Sports Sneakers Off White & Red", "Off White", "119.99", 17, 4.77, 5),
    _shoe(92, "Sports Sneakers Off White Red", "Off White", "109.99", 62, 4.69, 3),
]


def _catalogue(r: httpx.Request) -> httpx.Response:
    if r.url.host != "dummyjson.com":
        return httpx.Response(404)
    if r.url.path.endswith("/category/mens-shoes"):
        return httpx.Response(200, json={"products": SHOES})
    if "/category/" in r.url.path:
        return httpx.Response(200, json={"products": []})
    shoe = next((x for x in SHOES if str(x["id"]) == r.url.path.rsplit("/", 1)[-1]), None)
    return httpx.Response(200, json=shoe) if shoe else httpx.Response(404)


@pytest.fixture
def catalogue() -> Iterator[None]:
    sources.transport = httpx.MockTransport(_catalogue)
    yield
    sources.transport = None


async def _txs(tid: str) -> dict[int, PaymentTransaction]:
    with tenancy.use(tid):
        async with db.session_scope() as s:
            return {t.line_no: t for t in (await s.exec(select(PaymentTransaction))).all()}


async def test_the_story_shows_every_payment_path(system: System, catalogue: None) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "FASHION_DISCOUNT")
        assert (await c.get("/story", headers=h)).json()["available"] is True
        r = await c.post("/story/start", headers=h | {"Idempotency-Key": "story-start-1"})
        assert r.status_code == 200, r.text
        with tenancy.use(tid):
            await sources.collect(system.ctx)
            await agent.process_outbox()
            await worker.auto_buy(system.ctx)
        txs = await _txs(tid)
        assert {n: t.status for n, t in txs.items()} == {1: 0, 2: 110, 3: 120}, {
            n: (t.status, t.amount_minor, t.reason) for n, t in txs.items()
        }
        assert txs[2].bank_status == "WaitingConfirm"
        no = await c.post(
            f"/guard/transactions/{txs[2].id}/reject", headers=h | {"Idempotency-Key": "story-reject-1"}
        )
        assert no.json()["status"] == 313
        clock.freeze(clock.now() + timedelta(minutes=2))  # the worker's next look at the waiting one
        with tenancy.use(tid):
            await guard.retry_waiting(system.ctx)
        clock.freeze(None)
        after = await _txs(tid)
        assert (after[2].bank_status, after[3].status) == ("Released", 0)
        assert (await c.get("/story", headers=h)).json()["requests"]


async def test_only_a_demo_company_runs_the_story(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "FASHION_DISCOUNT")
        with tenancy.use(None):
            async with db.session_scope() as s:
                from control_plane.models import Tenant

                t = await s.get(Tenant, tid)
                assert t is not None
                t.is_demo = False
        r = await c.post("/story/start", headers=h | {"Idempotency-Key": "story-start-2"})
        assert (r.status_code, r.json()["code"]) == (403, "demo_only")
