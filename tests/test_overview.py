"""Home overview (ADR-0010): budget, latest purchase and month stats from the DB; needs a session."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

from control_plane.seed import seed
from tests.harness import System, build_system
from tests.test_api import _client

pytestmark = pytest.mark.db


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:
    sys_ = build_system(tmp_path, migrated)
    await seed(sys_.ctx, sys_.enter_card)
    return sys_


@pytest.fixture
async def api(system: System) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(system) as c:
        yield c


async def test_overview_on_a_fresh_business(api: httpx.AsyncClient) -> None:
    body = (await api.get("/overview")).json()
    assert body["budget"]["cap"] == "900.00"
    assert body["latest_run"] is None
    assert body["month"] == {"purchases": 0, "completed": 0, "blocked": 0, "attacks_stopped": 0}
    assert body["pending_approvals"] == []
    assert body["alerts"] == []  # fresh business, valid mandate, budget untouched
    assert "rec_id" not in str(body)


async def test_overview_needs_a_session(system: System) -> None:
    async with _client(system, auth=False) as anon:
        assert (await anon.get("/overview")).status_code == 401


async def test_stats_by_year_and_by_date_range(api: httpx.AsyncClient) -> None:
    year = (await api.get("/overview/stats", params={"period": "year"})).json()
    assert year["purchases"] == 0
    assert year["from"].endswith("-01-01")
    r = await api.get("/overview/stats", params={"period": "range", "from": "2026-11-01", "to": "2026-11-30"})
    assert r.json()["to"] == "2026-11-30"


async def test_stats_reject_a_backwards_or_missing_range(api: httpx.AsyncClient) -> None:
    bad = {"period": "range", "from": "2026-12-01", "to": "2026-11-01"}
    assert (await api.get("/overview/stats", params=bad)).status_code == 422
    assert (await api.get("/overview/stats", params={"period": "range"})).status_code == 422


async def test_alerts_rank_act_now_first_and_link_to_the_fix(api: httpx.AsyncClient) -> None:
    await api.post("/kill-switch", json={"engaged": True, "reason": "test"})
    first = (await api.get("/overview")).json()["alerts"][0]
    assert (first["kind"], first["severity"], first["route"]) == ("agent_stopped", 1, "/")
