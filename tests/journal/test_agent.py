"""J4–J5 (Journal spec §11, §14.1): submit → outbox → search → candidates with explanations; nothing fits →
WATCHING → a new lot wakes it up; past its date → EXPIRED. The four demo scenarios, against the demo feeds."""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import select

from control_plane import clock, db, tenancy
from control_plane.journal import agent
from control_plane.models import Tenant
from control_plane.seed import seed
from tests.harness import System, build_system
from tests.identity import csrf, demo_sign_in
from tests.test_api import _client

pytestmark = pytest.mark.db
CAMRY = {
    "title": "Camry A-112",
    "make": "Toyota",
    "models": ["Camry"],
    "market": ["US_COPART", "CHINA_MARKET"],
    "year": {"from": 2017, "to": 2020},
    "budget_basis": "BID",
    "budget": {"to": "12000"},
    "currency": "USD",
    "run_condition": {"RUN_AND_DRIVE": "must"},
    "primary_damage": {"FLOOD": "exclude", "FIRE": "exclude"},
    "colors": {"WHITE": "prefer", "RED": "exclude"},
    "quantity": 1,
    "watch_until": "2026-12-19",
    "purchase_mode": "SHOW_ME",
}


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:  # type: ignore[no-untyped-def]
    sys_ = build_system(tmp_path, migrated)
    await seed(sys_.ctx, sys_.enter_card)
    return sys_


async def _company(c: httpx.AsyncClient, profile: str) -> tuple[dict[str, str], str]:
    slug = next(x["slug"] for x in (await c.get("/companies")).json()["companies"] if x["profile"] == profile)
    with tenancy.use(None):
        async with db.session_scope() as s:
            tenant_id = (await s.exec(select(Tenant).where(Tenant.slug == slug))).one().id
    return await csrf(c) | {"X-Tenant": slug}, tenant_id


async def _submit(c: httpx.AsyncClient, h: dict[str, str], fields: dict, lines: list | None = None) -> int:
    rid = (await c.post("/requests", json={"fields": fields, "lines": lines or []}, headers=h)).json()["id"]
    ok = await c.post(f"/requests/{rid}/submit", headers=h | {"Idempotency-Key": f"submit-{rid}-x"})
    assert ok.status_code == 200, ok.text
    return rid


async def _run(tenant_id: str) -> None:
    with tenancy.use(tenant_id):
        await agent.process_outbox()


async def test_scenario_1_camry_candidates_with_explanations(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "AUTO_AUCTION_AI")
        rid = await _submit(c, h, CAMRY)
        await _run(tid)
        req = (await c.get(f"/requests/{rid}", headers=h)).json()
        assert req["status"] == "CANDIDATES_READY"
        items = (await c.get(f"/requests/{rid}/candidates", headers=h)).json()["items"]
        new = [i for i in items if i["status"] == "NEW"]
        assert [i["external_ref"] for i in new][:1] == ["COPART-48152"]  # white, clean, within budget: first
        assert {i["external_ref"] for i in new} >= {"COPART-48151", "CN-77013"}
        flood = next(i for i in items if i["external_ref"] == "COPART-48153")
        assert (flood["status"], flood["reason"]) == (
            "EXCLUDED",
            "primary_damage",
        )  # seen, and why not offered
        red = next(i for i in items if i["external_ref"] == "CN-77012")
        assert red["reason"] == "colors"
        marks = {chk["field"]: chk["mark"] for chk in new[0]["checks"]}
        assert marks["colors"] == "☆"
        assert marks["run_condition"] == "✓"
        events = [e["type"] for e in (await c.get(f"/requests/{rid}/events", headers=h)).json()["items"]]
        assert events[-4:] == ["search_started", "source_result", "candidates_ready", "analysis_ready"]
        chosen = await c.post(f"/candidates/{new[0]['id']}/select", headers=h)
        assert chosen.json()["status"] == "SELECTED"


async def test_scenario_2_watching_then_a_new_lot_wakes_it_up(system: System, owner_url: str) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "AUTO_AUCTION_AI")
        x5 = CAMRY | {
            "title": "BMW X5",
            "make": "BMW",
            "models": ["X5"],
            "year": {"from": 2022, "to": 2022},
            "budget": {"to": "8000"},
        }
        rid = await _submit(c, h, x5)
        await _run(tid)
        assert (await c.get(f"/requests/{rid}", headers=h)).json()["status"] == "WATCHING"
        owner = create_async_engine(
            owner_url.replace("postgresql://", "postgresql+psycopg://").replace(
                "+psycopg+psycopg", "+psycopg"
            )
        )
        lot = (
            '{"make": "BMW", "models": "X5", "year": 2022, "budget": 7600, "run_condition": "RUN_AND_DRIVE", '
            '"primary_damage": "FRONT_END", "colors": "BLACK", "market": "US_COPART"}'
        )
        insert = text(
            "INSERT INTO source_offers (profile_code, source, external_ref, title, price_minor, currency, "
            "attrs_json) VALUES ('AUTO_AUCTION_AI', 'copart', 'COPART-60001', 'BMW X5 2022', 760000, 'USD', "
            "CAST(:a AS jsonb))"
        )
        async with owner.begin() as conn:  # a new lot appears in the feed
            await conn.execute(insert, {"a": lot})
        await owner.dispose()
        with tenancy.use(tid):
            assert await agent.process_watching() == 0  # the company looks again every 30 minutes (data)
            clock.freeze(clock.now() + timedelta(minutes=31))
            await agent.process_watching()
            clock.freeze(None)  # back to now, so the signed-in session is still fresh
        assert (await c.get(f"/requests/{rid}", headers=h)).json()["status"] == "CANDIDATES_READY"
        events = [e["type"] for e in (await c.get(f"/requests/{rid}/events", headers=h)).json()["items"]]
        assert "watch_hit" in events


async def test_a_watch_expires_after_its_date(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "AUTO_AUCTION_AI")
        rid = await _submit(c, h, CAMRY | {"make": "BMW", "models": ["X5"], "budget": {"to": "100"}})
        await _run(tid)
        clock.freeze(clock.now() + timedelta(days=30))
        try:
            with tenancy.use(tid):
                await agent.process_watching()
        finally:
            clock.freeze(None)
        assert (await c.get(f"/requests/{rid}", headers=h)).json()["status"] == "EXPIRED"


async def test_scenario_3_4_lines_are_searched_one_by_one(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "FASHION_DISCOUNT")
        header = {"title": "Spring", "need_by": "2027-02-15", "purchase_mode": "SHOW_ME"}
        lines = [
            {
                "name": "Nike Air Max 90",
                "brand": {"Nike": "must"},
                "category": "FOOTWEAR",
                "size_run": "40:3, 41:3",
                "condition": "NEW_ORIGINAL",
                "max_unit_price": "250",
            },
            {
                "name": "Puma Suede",
                "brand": {"Puma": "must"},
                "category": "FOOTWEAR",
                "size_run": "42:2",
                "condition": "NEW_ORIGINAL",
                "max_unit_price": "100",
            },
        ]
        rid = await _submit(c, h, header, lines)
        await _run(tid)
        items = (await c.get(f"/requests/{rid}/candidates", headers=h)).json()["items"]
        line1 = [i for i in items if i["line_no"] == 1 and i["status"] == "NEW"]
        assert [i["external_ref"] for i in line1] == ["SUP-A-901"]  # sizes 40–41 only there
        puma = [i for i in items if i["line_no"] == 2]
        assert {i["reason"] for i in puma if i["external_ref"] == "SUP-B-551"} == {
            "max_unit_price"
        }  # 159 > 100
        assert (await c.get(f"/requests/{rid}", headers=h)).json()["status"] == "CANDIDATES_READY"


async def test_the_overview_counts_what_the_agent_does(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "AUTO_AUCTION_AI")
        await _submit(c, h, CAMRY)
        await _run(tid)
        o = (await c.get("/journal/overview", headers=h)).json()
        assert o["requests"] == {"CANDIDATES_READY": 1}
        assert o["candidates"]["NEW"] == 3
        assert o["candidates"]["EXCLUDED"] >= 2
        assert o["open_budgets"] == [{"currency": "USD", "amount": "12000.00"}]
        assert [r["type"] for r in o["recent"][:2]] == ["analysis_ready", "candidates_ready"]
        assert o["active"][0]["title"] == "Camry A-112"


async def test_agent_settings_change_what_the_agent_does(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "AUTO_AUCTION_AI")
        conf = (await c.get("/agent/settings", headers=h)).json()
        codes = {a["code"] for a in conf["adapters"]}
        assert codes == {"copart", "china_market", "autodev", "dummyjson_auto"}
        live = next(a for a in conf["adapters"] if a["code"] == "autodev")
        assert (live["live"], live["enabled"]) == (True, False)  # off until connected (ADR-0025)
        off = await c.put("/agent/adapters/china_market", json={"enabled": False}, headers=h)
        assert next(a for a in off.json()["adapters"] if a["code"] == "china_market")["enabled"] is False
        bad = await c.put("/agent/settings", json={"changes": {"weight_price": 50}}, headers=h)
        assert bad.json()["errors"] == [{"field": None, "code": "weights_not_100"}]
        locked = await c.put("/agent/settings", json={"changes": {"notes_are_hints": False}}, headers=h)
        assert locked.json()["errors"] == [{"field": "notes_are_hints", "code": "not_editable"}]
        ok = await c.put(
            "/agent/settings",
            json={"changes": {"top_n": 1, "weight_price": 50, "weight_quality": 20}},
            headers=h,
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["version"] == 2
        rid = await _submit(c, h, CAMRY)
        await _run(tid)
        items = (await c.get(f"/requests/{rid}/candidates", headers=h)).json()["items"]
        assert [i["external_ref"] for i in items if i["status"] == "NEW"] == [
            "COPART-48152"
        ]  # top 1, Copart only
        assert all(i["source"] == "copart" for i in items)


async def test_recipients_per_event_get_the_agents_news(system: System) -> None:
    from control_plane.models import Notification

    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "AUTO_AUCTION_AI")
        listed = (await c.get("/notifications/recipients", headers=h)).json()
        assert "candidates_ready" in {e["code"] for e in listed["events"]}
        sms = await c.post(
            "/notifications/recipients",
            json={"event": "candidates_ready", "channel": "sms", "address": "555 12 34 56"},
            headers=h,
        )
        assert sms.json()["address"] == "+995555123456"
        mail = await c.post(
            "/notifications/recipients",
            json={"event": "candidates_ready", "channel": "email", "address": "Buyer@Kalaki.ge"},
            headers=h,
        )
        assert mail.json()["address"] == "buyer@kalaki.ge"
        bad = await c.post(
            "/notifications/recipients",
            json={"event": "candidates_ready", "channel": "sms", "address": "123 456"},
            headers=h,
        )
        assert bad.json()["code"] == "bad_address"
        dup = await c.post(
            "/notifications/recipients",
            json={"event": "candidates_ready", "channel": "sms", "address": "+995555123456"},
            headers=h,
        )
        assert dup.status_code == 409
        await _submit(c, h, CAMRY)
        await _run(tid)
    with tenancy.use(tid):
        async with db.session_scope() as s:
            sent = (await s.exec(select(Notification).where(Notification.event == "candidates_ready"))).all()
    assert {(n.channel, n.status) for n in sent} >= {("email", "queued"), ("web", "delivered")}


async def test_the_activity_log_says_who_did_what(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _tid = await _company(c, "AUTO_AUCTION_AI")
        await _submit(c, h, CAMRY)
        await c.put("/agent/adapters/china_market", json={"enabled": False}, headers=h)
        log = (await c.get("/activity", headers=h)).json()
        events = [i["event"] for i in log["items"]]
        assert events[0] == "agent.adapter_changed"
        assert "journal.request_submitted" in events
        mine = next(i for i in log["items"] if i["event"] == "journal.request_created")
        assert mine["who"] == "Nino B."
        only_settings = (await c.get("/activity?group=settings", headers=h)).json()["items"]
        assert {i["event"] for i in only_settings} == {"agent.adapter_changed"}
