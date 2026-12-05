"""Home screen read model: what the agent does, what waits for a person, the 24-hour limits, what happened."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from control_plane import db, tenancy
from control_plane.seed import seed
from tests.guard.test_guard_service import _buy, _limit, _nike
from tests.harness import System, build_system
from tests.identity import demo_sign_in
from tests.journal.test_agent import _company
from tests.test_api import _client

pytestmark = pytest.mark.db


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:  # type: ignore[no-untyped-def]
    sys_ = build_system(tmp_path, migrated)
    await seed(sys_.ctx, sys_.enter_card)
    return sys_


async def test_home_shows_the_paid_purchase_and_the_approval_waiting(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _, _, cid = await _nike(c)
        assert (await _buy(c, h, cid)).json()["status"] == 0
        h2, _, _, cid2 = await _nike(c)  # a second request; the industry limit now asks for approval
        await _limit(c, h2, industry=150000)
        assert (await _buy(c, h2, cid2, key="buy-key-9")).json()["status"] == 110
        home = (await c.get("/home", headers=h)).json()
        assert home["company"]["industry"]["en"]
        assert home["agent"]["stopped"] is False
        assert home["agent"]["sources_on"] >= 2
        pay = home["payments"]
        assert (pay["paid_24h"], pay["paid_24h_minor"], pay["approvals_total"]) == (1, "137400", 1)
        assert pay["approvals"][0]["status"] == 110
        assert pay["approvals"][0]["expires_at"]
        assert pay["latest"]["status"] == 110
        assert home["limits"]["industries"][0]["limit_minor"] == "150000"
        assert home["requests"]["open"] >= 2
        assert home["recent"][0]["type"] == "purchase_needs_approval"


async def test_home_is_per_company_and_needs_a_sign_in(system: System) -> None:
    async with _client(system, auth=False) as c:
        assert (await c.get("/home")).status_code == 401
        await demo_sign_in(c)
        h, _, _, cid = await _nike(c)
        await _buy(c, h, cid)
        other, _ = await _company(c, "AUTO_AUCTION_AI")
        home = (await c.get("/home", headers=other)).json()
        assert (home["payments"]["paid_24h"], home["recent"], home["payments"]["latest"]) == (0, [], None)


async def test_home_content_comes_from_the_database(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _, _, _ = await _nike(c)
        body = (await c.get("/home/content", headers=h)).json()
        assert [s["code"] for s in body["pipeline"]][:2] == ["request", "agent"]
        approval = next(s for s in body["pipeline"] if s["code"] == "approval")
        assert (approval["active_on"], approval["optional"]) == ([110], True)
        assert all(body["texts"]["hm.inbox"].values())
        assert body["settings"]["approvals_shown"] >= 1


async def test_home_fails_closed_without_its_settings(system: System) -> None:
    with tenancy.use(None):  # an admin removed the screen's settings
        async with db.session_scope() as s:
            await s.exec(text("DELETE FROM platform_settings WHERE key LIKE 'home.%'"))  # type: ignore[call-overload]
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _, _, _ = await _nike(c)
        r = await c.get("/home", headers=h)
        assert (r.status_code, r.json()["code"]) == (503, "content_missing")
