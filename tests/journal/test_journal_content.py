"""The journal list's content comes from the database (ADR-0026): texts, statuses, groups, settings."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from control_plane import db, tenancy
from control_plane.seed import seed
from tests.guard.test_guard_service import _nike
from tests.harness import System, build_system
from tests.identity import demo_sign_in
from tests.test_api import _client

pytestmark = pytest.mark.db


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:  # type: ignore[no-untyped-def]
    sys_ = build_system(tmp_path, migrated)
    await seed(sys_.ctx, sys_.enter_card)
    return sys_


async def test_the_journal_reads_its_statuses_groups_and_texts_from_the_database(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _, _, _ = await _nike(c)
        body = (await c.get("/journal/content", headers=h)).json()
        searching = next(s for s in body["statuses"] if s["code"] == "SEARCHING")
        assert (searching["tone"], searching["live"]) == ("gold", True)
        assert all(searching["hint"].values())
        attention = next(g for g in body["groups"] if g["code"] == "attention")
        assert attention["statuses"] == ["CANDIDATES_READY"]
        assert body["groups"][0]["statuses"] == []  # "all"
        assert all(body["texts"]["jl.title"].values())
        assert body["settings"]["page_size"] >= 1


async def test_the_journal_content_fails_closed_without_its_settings(system: System) -> None:
    with tenancy.use(None):  # an admin removed the screen's settings
        async with db.session_scope() as s:
            await s.exec(text("DELETE FROM platform_settings WHERE key = 'journal.page_size'"))  # type: ignore[call-overload]
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _, _, _ = await _nike(c)
        r = await c.get("/journal/content", headers=h)
        assert (r.status_code, r.json()["code"]) == (503, "content_missing")
        assert (await c.get("/journal", headers=h)).status_code == 200  # the data itself stays readable
