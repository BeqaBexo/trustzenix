"""J1–J2 through the API: draft → edit → submit → cancel; every change is a journal event and an audit entry;
another company never sees the request."""

from __future__ import annotations

import httpx
import pytest
from sqlmodel import select

from control_plane import db, tenancy
from control_plane.journal.models import RequestEventRow
from control_plane.models import AuditLog, Tenant
from control_plane.seed import seed
from tests.harness import System, build_system
from tests.identity import csrf, demo_sign_in
from tests.test_api import _client

pytestmark = pytest.mark.db

CAR = {
    "title": "Camry A-112",
    "make": "Toyota",
    "models": ["Camry"],
    "market": ["US_COPART"],
    "year": {"from": 2017, "to": 2020},
    "budget_basis": "BID",
    "budget": {"to": "12000"},
    "currency": "USD",
    "run_condition": {"RUN_AND_DRIVE": "must"},
    "primary_damage": {"FLOOD": "exclude", "FIRE": "exclude"},
    "colors": {"WHITE": "prefer"},
    "quantity": 1,
    "watch_until": "2026-12-19",
    "purchase_mode": "SHOW_ME",
}


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:  # type: ignore[no-untyped-def]
    sys_ = build_system(tmp_path, migrated)
    await seed(sys_.ctx, sys_.enter_card)
    return sys_


async def _auto(c: httpx.AsyncClient) -> dict[str, str]:
    slug = next(
        x["slug"]
        for x in (await c.get("/companies")).json()["companies"]
        if x["profile"] == "AUTO_AUCTION_AI"
    )
    return await csrf(c) | {"X-Tenant": slug}


async def test_a_request_from_draft_to_submitted_with_its_journal(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h = await _auto(c)
        schema = (await c.get("/journal/schema", headers=h)).json()
        assert {"make", "year", "run_condition"} <= {f["key"] for f in schema["fields"]}
        assert any(o["code"] == "Toyota" for o in schema["options"]["make"])
        draft = await c.post(
            "/requests", json={"fields": CAR | {"year": {"from": 2021, "to": 2017}}}, headers=h
        )
        assert draft.status_code == 200, draft.text
        rid, number = draft.json()["id"], draft.json()["number"]
        assert number.startswith("A-")
        bad = await c.post(f"/requests/{rid}/submit", headers=h | {"Idempotency-Key": "submit-1-bad"})
        assert bad.status_code == 422
        assert bad.json()["errors"]["request"]["year"] == "from_above_to"
        fixed = await c.patch(f"/requests/{rid}", json={"fields": CAR}, headers=h)
        assert fixed.json()["status"] == "DRAFT"
        ok = await c.post(f"/requests/{rid}/submit", headers=h | {"Idempotency-Key": "submit-1-good"})
        assert ok.status_code == 200, ok.text
        assert ok.json()["status"] == "SUBMITTED"
        again = await c.post(f"/requests/{rid}/submit", headers=h | {"Idempotency-Key": "submit-1-good"})
        replay = again.json()
        assert replay.pop("idempotent_replay") is True
        assert replay == ok.json()  # the same key replays, nothing happens twice
        listed = (await c.get("/journal", headers=h)).json()["items"]
        assert [r["number"] for r in listed] == [number]
        events = [e["type"] for e in (await c.get(f"/requests/{rid}/events", headers=h)).json()["items"]]
        assert events == ["request_created", "field_changed", "request_submitted"]
        cancelled = await c.post(
            f"/requests/{rid}/cancel", json={"reason": "client changed their mind"}, headers=h
        )
        assert cancelled.json()["status"] == "CANCELLED"
        assert (await c.post(f"/requests/{rid}/cancel", json={}, headers=h)).status_code == 409  # final
        slug = h["X-Tenant"]
    with tenancy.use(None):
        async with db.session_scope() as s:
            tenant = (await s.exec(select(Tenant).where(Tenant.slug == slug))).one()
    with tenancy.use(tenant.id):
        async with db.session_scope() as s:
            journal = (await s.exec(select(RequestEventRow))).all()
            audit = (await s.exec(select(AuditLog).where(AuditLog.event.startswith("journal.")))).all()  # type: ignore[attr-defined]
    assert len(journal) == len(audit) == 4  # every change: one journal event and one audit entry


async def test_another_company_never_sees_the_request(system: System) -> None:
    async with _client(system, auth=False) as one, _client(system, auth=False) as two:
        await demo_sign_in(one)
        await demo_sign_in(two)
        h1, h2 = await _auto(one), await _auto(two)
        rid = (await one.post("/requests", json={"fields": CAR}, headers=h1)).json()["id"]
        assert (await two.get(f"/requests/{rid}", headers=h2)).status_code == 404
        assert (await two.get("/journal", headers=h2)).json()["items"] == []
