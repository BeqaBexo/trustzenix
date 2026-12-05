"""Connecting a company's live sources (ADR-0025), end to end on a real PostgreSQL: keys are encrypted and
write-only, a bad key saves nothing, offers come in for submitted requests and stay the company's own, and the
Guard asks the source again before paying."""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest
from sqlalchemy import text

from control_plane import db, tenancy
from control_plane.journal import agent
from control_plane.seed import seed
from control_plane.sources import service as sources
from tests.harness import System, build_system
from tests.identity import demo_sign_in
from tests.journal.test_agent import _company, _submit
from tests.sources.fakes import Shop, product
from tests.test_api import _client

pytestmark = pytest.mark.db
HEADER = {"title": "Summer", "need_by": "2027-05-01", "purchase_mode": "SHOW_ME"}
LINE = {
    "name": "Pegasus Runner",
    "brand": {"Nike": "must"},
    "category": "FOOTWEAR",
    "size_run": "40:1, 41:1",
    "condition": "NEW_ORIGINAL",
    "max_unit_price": "300",
}


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:  # type: ignore[no-untyped-def]
    sys_ = build_system(tmp_path, migrated)
    await seed(sys_.ctx, sys_.enter_card)
    return sys_


@pytest.fixture
def shop() -> Iterator[Shop]:
    fake = Shop([product(501, "Pegasus Runner", "249.00")])
    sources.transport = httpx.MockTransport(fake)
    yield fake
    sources.transport = None


def _source(view: dict, code: str) -> dict:
    return next(a for a in view["adapters"] if a["code"] == code)


async def test_connect_the_test_store_and_its_offers_become_candidates(system: System, shop: Shop) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "FASHION_DISCOUNT")
        before = _source((await c.get("/agent/settings", headers=h)).json(), "shopify_store")
        assert (before["live"], before["enabled"], before["connection"]["status"]) == (True, False, None)
        r = await c.put("/agent/adapters/shopify_store/connection", json={"environment": "test"}, headers=h)
        assert r.status_code == 200, r.text
        now = _source(r.json(), "shopify_store")
        assert (now["enabled"], now["connection"]["status"], now["connection"]["environment"]) == (
            True,
            "connected",
            "test",
        )
        rid = await _submit(c, h, HEADER, [LINE])
        with tenancy.use(tid):
            assert await sources.collect(system.ctx) == 1
            await agent.process_outbox()
        items = (await c.get(f"/requests/{rid}/candidates", headers=h)).json()["items"]
        live = [i for i in items if i["source"] == "shopify_store" and i["status"] == "NEW"]
        assert [i["external_ref"] for i in live] == ["SHOP-501"]
        other_h, other = await _company(c, "IMPORT_LANDED_COST")
        with tenancy.use(other):  # row-level security: another company never sees these offers
            async with db.session_scope() as s:
                seen = (
                    await s.exec(text("SELECT count(*) FROM source_offers WHERE tenant_id IS NOT NULL"))
                ).one()
        assert seen[0] == 0
        del other_h


async def test_keys_are_encrypted_write_only_and_a_bad_key_saves_nothing(system: System) -> None:
    answers = {"token": httpx.Response(401)}

    def ebay(r: httpx.Request) -> httpx.Response:
        return answers["token"]

    sources.transport = httpx.MockTransport(ebay)
    try:
        async with _client(system, auth=False) as c:
            await demo_sign_in(c)
            h, tid = await _company(c, "IMPORT_LANDED_COST")
            body = {
                "environment": "sandbox",
                "values": {
                    "client_id": "SBX-id-0001",
                    "client_secret": "SBX-secret-9876",
                    "marketplace": "EBAY_US",
                },
            }
            bad = await c.put("/agent/adapters/ebay_market/connection", json=body, headers=h)
            assert (bad.status_code, bad.json()["code"]) == (502, "source_unauthorized")
            with tenancy.use(tid):
                async with db.session_scope() as s:
                    rows = (await s.exec(text("SELECT count(*) FROM company_source_credentials"))).one()
            assert rows[0] == 0
            answers["token"] = httpx.Response(200, json={"access_token": "t", "expires_in": 7200})
            ok = await c.put("/agent/adapters/ebay_market/connection", json=body, headers=h)
            assert ok.status_code == 200, ok.text
            assert "SBX-secret-9876" not in ok.text
            assert "SBX-id-0001" not in ok.text
            fields = {f["key"]: f for f in _source(ok.json(), "ebay_market")["connection"]["fields"]}
            assert (fields["client_secret"]["last4"], fields["client_secret"]["value"]) == ("9876", None)
            assert fields["marketplace"]["value"] == "EBAY_US"
            with tenancy.use(tid):
                async with db.session_scope() as s:
                    stored = (
                        await s.exec(
                            text(
                                "SELECT secret_enc FROM company_source_credentials "
                                "WHERE field_key = 'client_secret'"
                            )
                        )
                    ).one()
            assert "SBX-secret-9876" not in stored[0]
            audit = await c.get("/audit", headers=h)
            assert "SBX-secret-9876" not in audit.text
            gone = await c.delete("/agent/adapters/ebay_market/connection", headers=h)
            assert _source(gone.json(), "ebay_market")["enabled"] is False
    finally:
        sources.transport = None


async def test_a_live_source_cannot_be_switched_on_without_a_connection(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _ = await _company(c, "AUTO_AUCTION_AI")
        r = await c.put("/agent/adapters/autodev", json={"enabled": True}, headers=h)
        assert (r.status_code, r.json()["code"]) == (409, "needs_connection")
        bad = await c.put(
            "/agent/adapters/autodev/connection",
            json={"environment": "live", "values": {"host": "x"}},
            headers=h,
        )
        assert (bad.status_code, bad.json()["code"]) == (422, "source_invalid_settings")


async def test_the_guard_asks_the_source_again_and_a_sold_item_is_never_paid(
    system: System, shop: Shop
) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid = await _company(c, "FASHION_DISCOUNT")
        await c.put("/agent/adapters/shopify_store/connection", json={"environment": "test"}, headers=h)
        rid = await _submit(c, h, HEADER, [LINE])
        with tenancy.use(tid):
            await sources.collect(system.ctx)
            await agent.process_outbox()
        items = (await c.get(f"/requests/{rid}/candidates", headers=h)).json()["items"]
        cid = next(i["id"] for i in items if i["external_ref"] == "SHOP-501")
        shop.gone.add("gid://shopify/Product/501")  # sold meanwhile
        r = await c.post(
            "/guard/evaluate", json={"candidate_id": cid}, headers=h | {"Idempotency-Key": "live-buy-1"}
        )
        assert r.status_code == 200, r.text
        assert (r.json()["status"], r.json()["reason"]) == (313, "lot_closed")
