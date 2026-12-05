"""Account overview (ADR-0007): business, plan and card come from data; never without a session."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

from control_plane.seed import seed
from tests.harness import System, build_system
from tests.identity import demo_sign_in
from tests.journal.test_agent import _company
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


async def test_account_names_the_person_signed_in_not_the_company_contact(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _ = await _company(c, "FASHION_DISCOUNT")
        user = (await c.get("/account", headers=h)).json()["user"]
    assert user["demo"] is True
    assert user["email"] is None  # a demo visitor's generated address is never shown


async def test_an_operator_token_has_no_person(api: httpx.AsyncClient) -> None:
    assert (await api.get("/account")).json()["user"] is None


async def test_account_content_comes_from_the_database(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _ = await _company(c, "FASHION_DISCOUNT")
        body = (await c.get("/account/content", headers=h)).json()
    assert all(body["texts"]["ac.health.title"].values())
    assert body["settings"]["recent_items"] >= 1
    assert body["settings"]["password_max_age_days"] >= 1
    assert "director" in body["job_titles"]


async def test_account_content_fails_closed_without_its_settings(system: System) -> None:
    from sqlalchemy import text

    from control_plane import db, tenancy

    with tenancy.use(None):  # an admin removed the screen's settings
        async with db.session_scope() as s:
            await s.exec(text("DELETE FROM platform_settings WHERE key LIKE 'account.%'"))  # type: ignore[call-overload]
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _ = await _company(c, "FASHION_DISCOUNT")
        r = await c.get("/account/content", headers=h)
    assert (r.status_code, r.json()["code"]) == (503, "content_missing")


async def test_a_person_edits_their_own_profile_and_it_is_audited(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _ = await _company(c, "FASHION_DISCOUNT")
        body = {"first_name": "  Ana  ", "last_name": "Beridze", "job_title": "finance"}
        r = await c.put("/account/profile", json=body, headers=h)
        assert r.status_code == 200, r.text
        user = (await c.get("/account", headers=h)).json()["user"]
        mine = (await c.get("/activity", params={"mine": "true", "size": 3}, headers=h)).json()
    assert (user["first_name"], user["last_name"], user["job_title"]) == ("Ana", "Beridze", "finance")
    assert user["name"] == "Ana Beridze"
    assert mine["size"] == 3
    assert mine["items"][0]["event"] == "account.profile_changed"
    assert mine["items"][0]["who"] == "Ana Beridze"


async def test_a_profile_with_a_bad_field_is_refused_and_nothing_changes(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _ = await _company(c, "FASHION_DISCOUNT")
        before = (await c.get("/account", headers=h)).json()["user"]
        blank = await c.put("/account/profile", json={"first_name": "   ", "last_name": "B"}, headers=h)
        job = await c.put(
            "/account/profile", json={"first_name": "A", "last_name": "B", "job_title": "ceo"}, headers=h
        )
        extra = await c.put(
            "/account/profile", json={"first_name": "A", "last_name": "B", "email": "x@y.z"}, headers=h
        )
        after = (await c.get("/account", headers=h)).json()["user"]
    assert (blank.status_code, blank.json()["code"]) == (422, "first_name_invalid")
    assert (job.status_code, job.json()["code"]) == (422, "job_title_invalid")
    assert extra.status_code == 422  # the e-mail is the sign-in: not editable here
    assert after == before
