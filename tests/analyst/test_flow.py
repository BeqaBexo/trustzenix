"""ADR-0028 end to end on a real database: a configured catalogue → search → analysis → automatic purchase;
the model may only make things safer; a changed offer is checked again; the kill switch stops everything."""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest
from sqlalchemy import text
from sqlmodel import select

from control_plane import db, tenancy
from control_plane.analyst import service as analyst
from control_plane.analyst.domain import Assessment, Brief, Recommendation
from control_plane.guard import worker
from control_plane.journal import agent
from control_plane.journal.models import Candidate, CandidateAssessment, JournalOutbox
from control_plane.models import KillSwitch
from control_plane.seed import seed
from control_plane.sources import service as sources
from tests.harness import System, build_system
from tests.identity import demo_sign_in
from tests.journal.test_agent import _company, _submit
from tests.test_api import _client

pytestmark = pytest.mark.db
DODGE = {
    "title": "Dodge for a client",
    "make": "Dodge",
    "market": ["US_DEALER"],
    "year": {"from": 2022, "to": 2025},
    "budget_basis": "BID",
    "budget": {"to": "35000"},
    "currency": "USD",
    "run_condition": {"RUN_AND_DRIVE": "must"},
    "quantity": 1,
    "watch_until": "2026-12-19",
    "purchase_mode": "AUTO_BUY",
}


def _car(pid: int, title: str, price: str, rating: float, stock: int = 30) -> dict:
    return {"id": pid, "title": title, "brand": "Dodge", "price": price, "category": "vehicle",
            "stock": stock, "rating": rating, "discountPercentage": 12, "minimumOrderQuantity": 1,
            "warrantyInformation": "1 year warranty", "returnPolicy": "30 days return policy"}  # fmt: skip


class Catalogue:
    def __init__(self) -> None:
        self.cars = {
            168: _car(168, "Charger SXT RWD", "32999.99", 1.6),
            169: _car(169, "Hornet GT", "24999.99", 4.7),
        }

    def __call__(self, r: httpx.Request) -> httpx.Response:
        if r.url.host != "dummyjson.com":
            return httpx.Response(404)
        if "/category/" in r.url.path:
            return httpx.Response(200, json={"products": list(self.cars.values())})
        car = self.cars.get(int(r.url.path.rsplit("/", 1)[-1]))
        return httpx.Response(200, json=car) if car else httpx.Response(404)


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:  # type: ignore[no-untyped-def]
    sys_ = build_system(tmp_path, migrated)
    await seed(sys_.ctx, sys_.enter_card)
    return sys_


@pytest.fixture
def catalogue() -> Iterator[Catalogue]:
    fake = Catalogue()
    sources.transport = httpx.MockTransport(fake)
    yield fake
    sources.transport = None


async def _auto_company(c: httpx.AsyncClient) -> tuple[dict[str, str], str]:
    h, tid = await _company(c, "AUTO_AUCTION_AI")
    r = await c.put(
        "/agent/settings",
        json={"changes": {"auto_buy_enabled": True, "auto_buy_max_amount": 9_000_000}},
        headers=h,
    )
    assert r.status_code == 200, r.text
    return h, tid


async def _round(system: System, tid: str) -> None:
    with tenancy.use(tid):
        await sources.collect(system.ctx)
        await agent.process_outbox()


async def _assessments(tid: str) -> dict[str, CandidateAssessment]:
    with tenancy.use(tid):
        async with db.session_scope() as s:
            cands = {c.id: c.external_ref for c in (await s.exec(select(Candidate))).all()}
            found = await analyst.latest(s, list(cands))
            return {cands[k]: v for k, v in found.items()}


async def _auto_buys(tid: str) -> list[int]:
    with tenancy.use(tid):
        async with db.session_scope() as s:
            rows = (await s.exec(select(JournalOutbox).where(JournalOutbox.topic == "guard.auto_buy"))).all()
            ids = [int(r.payload_json["candidate_id"]) for r in rows]
            refs = {c.id: c.external_ref for c in (await s.exec(select(Candidate))).all()}
            return [refs[i] for i in ids]  # type: ignore[misc]


async def test_catalogue_search_analysis_and_a_vetoed_auto_buy(system: System, catalogue: Catalogue) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _auto_company(c)
        rid = await _submit(c, h, DODGE)
        await _round(system, tid)
        req = (await c.get(f"/requests/{rid}", headers=h)).json()
        assert req["status"] == "CANDIDATES_READY"
        seen = await _assessments(tid)
        assert seen["DJ-168"].recommendation == "SKIP"  # rated 1.6/5: the rules say skip
        assert seen["DJ-169"].mode == "rules"
        assert seen["DJ-169"].recommendation != "SKIP"
        assert await _auto_buys(tid) == ["DJ-169"]  # the skipped car is never sent to the Guard
        with tenancy.use(tid):
            assert await worker.auto_buy(system.ctx) == 1
        events = [e["type"] for e in (await c.get(f"/requests/{rid}/events", headers=h)).json()["items"]]
        assert "analysis_ready" in events


class EagerModel:
    """A model that wants to buy everything; the safety rule must hold it back."""

    def __init__(self) -> None:
        self.briefs: list[Brief] = []

    async def assess(self, brief: Brief) -> Assessment:
        self.briefs.append(brief)
        return Assessment(
            "llm", Recommendation.BUY, 97, 90, {"text": {"ka": "იყიდე", "en": "buy it"}}, model="fake"
        )


async def test_the_model_can_only_make_it_safer(system: System, catalogue: Catalogue) -> None:
    model = EagerModel()
    system.ctx.analyst = model
    try:
        async with _client(system, auth=False) as c:
            await demo_sign_in(c)
            h, tid = await _auto_company(c)
            await _submit(c, h, DODGE)
            await _round(system, tid)
            assert await _auto_buys(tid) == []  # waits for the model
            with tenancy.use(tid):
                assert await analyst.process_outbox(model) == 1
            seen = await _assessments(tid)
            assert seen["DJ-168"].mode == "llm"
            assert seen["DJ-168"].recommendation == "SKIP"  # the model said BUY; the rules' SKIP stands
            assert {b.title for b in model.briefs} >= {"Charger SXT RWD", "Hornet GT"}
            assert all("reviews" not in str(b.attrs) for b in model.briefs)
            assert await _auto_buys(tid) == ["DJ-169"]
    finally:
        system.ctx.analyst = None


async def test_a_price_rise_above_the_budget_is_seen_and_excluded(
    system: System, catalogue: Catalogue
) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "AUTO_AUCTION_AI")
        rid = await _submit(c, h, DODGE | {"purchase_mode": "SHOW_ME"})
        await _round(system, tid)
        catalogue.cars[169]["price"] = "36999.99"
        with tenancy.use(tid):
            async with db.session_scope() as s:  # the source is asked again on its interval; force it now
                await s.exec(text("UPDATE company_adapters SET last_fetch_at = NULL"))
            await sources.collect(system.ctx)
            assert await agent.process_changes() >= 1
        items = (await c.get(f"/requests/{rid}/candidates", headers=h)).json()["items"]
        hornet = next(i for i in items if i["external_ref"] == "DJ-169")
        assert (hornet["status"], hornet["reason"]) == ("EXCLUDED", "budget")
        events = [e["type"] for e in (await c.get(f"/requests/{rid}/events", headers=h)).json()["items"]]
        assert "offer_changed" in events


async def test_the_kill_switch_stops_every_agent_path(system: System, catalogue: Catalogue) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _auto_company(c)
        await _submit(c, h, DODGE)
        with tenancy.use(tid):
            async with db.session_scope() as s:
                row = await s.get(KillSwitch, tid) or KillSwitch(tenant_id=tid)
                row.engaged = True
                s.add(row)
            assert await sources.collect(system.ctx) == 0
            assert await agent.process_outbox() == 0
            assert await agent.process_changes() == 0
            assert await analyst.process_outbox(None) == 0
            async with db.session_scope() as s:
                waiting = (
                    await s.exec(select(JournalOutbox).where(JournalOutbox.topic == "request_submitted"))
                ).all()
                assert [w.processed_at for w in waiting] == [None]  # untouched, resumes later
                (await s.get(KillSwitch, tid)).engaged = False  # type: ignore[union-attr]
        await _round(system, tid)
        assert await _auto_buys(tid) == ["DJ-169"]
        with tenancy.use(tid):
            async with db.session_scope() as s:
                (await s.get(KillSwitch, tid)).engaged = True  # type: ignore[union-attr]
            assert await worker.auto_buy(system.ctx) == 0  # claimed and cancelled, nothing started
            async with db.session_scope() as s:
                rows = (
                    await s.exec(select(JournalOutbox).where(JournalOutbox.topic == "guard.auto_buy"))
                ).all()
                assert all(r.processed_at is not None for r in rows)
                audit = await s.exec(
                    text("SELECT count(*) FROM audit_log WHERE event = 'guard.auto_buy_cancelled'")
                )
                assert audit.one()[0] == 1
        bought = (await c.get("/guard/transactions", headers=h)).json()["items"]
        assert bought == []
