"""Account overview (ADR-0007): business, plan and card come from data; never without a session."""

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
    assert (await seed(sys_.ctx, sys_.enter_card))["status"] == "active"
    return sys_


@pytest.fixture
async def api(system: System) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(system) as c:
        yield c


async def test_account_reads_business_plan_and_card_from_data(api: httpx.AsyncClient) -> None:
    body = (await api.get("/account")).json()
    assert body["business"] == {
        "name_en": "Café “Sadarbazo”",
        "name_ka": "კაფე „სადარბაზო“",
        "person": "Nino B.",
        "role": "manager",
    }
    assert body["plan"]["id"] == "pro"
    assert "sms" in body["plan"]["limits"]["approval_channels"]
    assert body["card"]["mask"] == "•••• 4417"
    assert body["card"]["mandate_version"] == 1
    assert body["card"]["bound_until"]
    assert "rec_id" not in str(body)  # the saved-card token never leaves the server


async def test_account_needs_a_session(system: System) -> None:
    async with _client(system, auth=False) as anon:
        r = await anon.get("/account")
    assert r.status_code == 401
    assert r.headers["content-type"].startswith("application/problem+json")
