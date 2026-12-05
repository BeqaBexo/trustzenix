"""One person, several companies (ADR-0020 §3, ADR-0021 §6): add, switch, X-Tenant, isolation."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from sqlmodel import select

from control_plane import db, tenancy
from control_plane.models import AuditLog, IndustryParameterValue, Tenant
from control_plane.seed import seed
from tests.harness import System, build_system
from tests.identity import csrf, demo_sign_in, onboard, sign_in
from tests.test_api import _client

pytestmark = pytest.mark.db
EMAIL, PASSWORD = "nino@sadarbazo.example", "correct horse battery staple"
SECOND = {
    "id_code": "405987654",
    "name": "შპს კალაკი",
    "legal_form": "llc",
    "legal_address": "ბათუმი, რუსთაველის 5",
    "job_title": "owner",
    "industry": "retail",
    "size_band": "1-10",
    "representative": True,
}


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:
    sys_ = build_system(tmp_path, migrated, owner_password=PASSWORD)
    assert (await seed(sys_.ctx, sys_.enter_card))["status"] == "active"
    return sys_


@pytest.fixture
async def owner(system: System) -> AsyncIterator[httpx.AsyncClient]:
    secret = await onboard(system.ctx, EMAIL)
    async with _client(system, auth=False) as c:
        assert (await sign_in(c, EMAIL, PASSWORD, secret)).status_code == 200
        yield c


async def test_a_second_company_is_separate_and_switchable(owner: httpx.AsyncClient) -> None:
    added = await owner.post("/companies", json=SECOND, headers=await csrf(owner))
    assert added.status_code == 200, added.text
    slug = added.json()["company"]["slug"]
    assert slug.startswith("kalaki-")
    me = (await owner.get("/auth/me")).json()["user"]
    assert [c["slug"] for c in me["companies"]] == ["sadarbazo", slug]
    assert me["company"]["slug"] == slug  # the new company is the current one
    assert me["company"]["verified"] is False

    # The URL's company decides; each company has its own mandate and kill switch.
    old = {"X-Tenant": "sadarbazo"}
    new = {"X-Tenant": slug}
    assert (await owner.get("/mandates/active", headers=old)).json()["mandate"] is not None
    assert (await owner.get("/mandates/active", headers=new)).json()["mandate"] is None
    stop = await owner.post("/kill-switch", json={"engaged": True}, headers=new | await csrf(owner))
    assert stop.status_code == 200
    assert (await owner.get("/kill-switch", headers=new)).json()["engaged"] is True
    assert (await owner.get("/kill-switch", headers=old)).json()["engaged"] is False

    switched = await owner.post("/companies/switch", json={"slug": "sadarbazo"}, headers=await csrf(owner))
    assert switched.json()["company"]["current"] is True
    assert (await owner.get("/auth/me")).json()["user"]["company"]["slug"] == "sadarbazo"


async def test_someone_elses_company_looks_like_no_company(system: System, owner: httpx.AsyncClient) -> None:
    async with _client(system, auth=False) as visitor:
        await demo_sign_in(visitor)
        demo_slug = (await visitor.get("/auth/me")).json()["user"]["company"]["slug"]
        theirs = await visitor.get("/mandates/active", headers={"X-Tenant": "sadarbazo"})
        assert (theirs.status_code, theirs.json()["code"]) == (404, "tenant_not_found")
        refused = await visitor.post("/companies", json=SECOND, headers=await csrf(visitor))
        assert refused.json()["code"] == "demo_restricted"
    mine = await owner.get("/mandates/active", headers={"X-Tenant": demo_slug})
    assert mine.status_code == 404
    switch = await owner.post("/companies/switch", json={"slug": demo_slug}, headers=await csrf(owner))
    assert switch.status_code == 404


async def test_adding_a_company_needs_the_csrf_token_and_valid_details(owner: httpx.AsyncClient) -> None:
    assert (await owner.post("/companies", json=SECOND)).json()["code"] == "csrf"
    bad = await owner.post("/companies", json=SECOND | {"id_code": "12"}, headers=await csrf(owner))
    assert bad.json()["code"] == "id_code_invalid"
    unconfirmed = await owner.post(
        "/companies", json=SECOND | {"representative": False}, headers=await csrf(owner)
    )
    assert unconfirmed.json()["code"] == "representative_required"


async def test_the_organization_page_shows_only_your_own_company(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        listed = (await c.get("/companies")).json()["companies"]
        dressup = (await c.get(f"/companies/{listed[0]['slug']}")).json()["company"]
        assert dressup["profile"]["code"] == "FASHION_DISCOUNT"
        assert dressup["base_currency"] == "GEL"
        assert (dressup["timezone"], dressup["members"]) == ("Asia/Tbilisi", 1)
        assert (await c.get("/companies/sadarbazo")).json()["code"] == "tenant_not_found"  # not a member


async def test_the_industry_page_follows_the_company_in_the_url(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        listed = (await c.get("/companies")).json()["companies"]
        crypto = await c.get("/industry", headers={"X-Tenant": listed[2]["slug"]})
        assert crypto.json()["profile"]["code"] == "CRYPTO_DIP_REVERSAL"
        fields = {f["key"]: f for f in crypto.json()["template"]["fields"]}
        assert fields["min_drop_pct"]["value"] == "5"
        assert crypto.json()["template"]["limit_24h_minor"] == 300_000
        assert (
            await c.get("/industry", headers={"X-Tenant": "sadarbazo"})
        ).status_code == 404  # not a member


async def test_industry_settings_are_edited_validated_versioned_and_audited(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        dressup = (await c.get("/companies")).json()["companies"][0]["slug"]
        h = await csrf(c) | {"X-Tenant": dressup}
        before = (await c.get("/industry", headers=h)).json()
        assert before["profile"]["version"] == 1
        saved = await c.put("/industry/settings", json={"changes": {"min_discount_pct": "30"}}, headers=h)
        assert saved.status_code == 200, saved.text
        fields = {f["key"]: f for f in saved.json()["template"]["fields"]}
        assert (saved.json()["profile"]["version"], fields["min_discount_pct"]["value"]) == (2, "30")
        bad = await c.put("/industry/settings", json={"changes": {"default_qty": 9}}, headers=h)
        assert bad.status_code == 422
        assert bad.json()["errors"] == [{"field": None, "code": "default_qty_above_max_per_sku"}]
        locked = await c.put(
            "/industry/settings", json={"changes": {"recheck_price_before_pay": True, "nope": 1}}, headers=h
        )
        assert locked.json()["errors"] == [{"field": "nope", "code": "not_editable"}]
    with tenancy.use(None):
        async with db.session_scope() as s:
            tenant = (await s.exec(select(Tenant).where(Tenant.slug == dressup))).one()
    with tenancy.use(tenant.id):  # the entry is in Dressup's own chain (RLS)
        async with db.session_scope() as s:
            rows = (await s.exec(select(AuditLog).where(AuditLog.event == "industry.settings_changed"))).all()
    assert len(rows) == 1
    assert rows[0].payload_json["diff"] == {"min_discount_pct": {"from": "25", "to": "30"}}
    with tenancy.use(tenant.id):  # stored as key → value, version 2
        async with db.session_scope() as s:
            values = (await s.exec(select(IndustryParameterValue))).all()
    assert [(v.parameter_key, v.value, v.version) for v in values] == [("min_discount_pct", "30", 2)]
