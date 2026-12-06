"""Changing the bound card and binding a Flitt card (ADR-0031): the old card pays until the new one is
confirmed, then its token is deleted at the bank; a Flitt token is stored only after Flitt itself says the
card was approved."""

from __future__ import annotations

from collections.abc import AsyncIterator
from urllib.parse import urlparse

import httpx
import pytest
from sqlmodel import select

from control_plane import db
from control_plane.models import AuditLog, Mandate
from control_plane.seed import seed
from mock_tbc import app as mock
from mock_tbc import flitt as flitt_double
from tests.harness import System, build_system
from tests.test_api import _client

pytestmark = pytest.mark.db


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:  # type: ignore[no-untyped-def]
    sys_ = build_system(tmp_path, migrated)
    await seed(sys_.ctx, sys_.enter_card)
    return sys_


@pytest.fixture
async def api(system: System) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(system) as c:
        yield c


async def _mandates() -> list[Mandate]:
    async with db.session_scope() as s:
        return list((await s.exec(select(Mandate).order_by(Mandate.version))).all())


async def _events() -> list[str]:
    async with db.session_scope() as s:
        return [e.event for e in (await s.exec(select(AuditLog))).all()]


async def test_another_card_replaces_the_old_one_and_the_old_token_is_deleted(
    system: System, api: httpx.AsyncClient
) -> None:
    (first,) = await _mandates()
    old_token = system.ctx.decrypt(first.rec_id_enc or "")
    assert old_token in mock.state.cards
    r = await api.post("/mandates/card/change")
    assert r.status_code == 200, r.text
    url = r.json()["approval_url"]
    assert (await _mandates())[0].status == "active"  # the old card pays until the new one is confirmed
    await system.browser.post(urlparse(url).path, data={"card": "5555 4444 3333 2222"})
    new = (await _mandates())[-1]
    done = await api.post(f"/mandates/{new.pk}/binding/refresh")
    assert done.json()["mandate"]["card_mask"] == "•••• 2222", done.text
    old, new = await _mandates()
    assert (old.status, new.status) == ("superseded", "active")
    assert new.body_json["terms"] == old.body_json["terms"]  # same rules, only the card changed
    assert old.rec_id_enc is None
    assert old_token not in mock.state.cards
    assert "mandate.old_card_deleted" in await _events()


async def test_an_abandoned_card_change_keeps_the_old_card(system: System, api: httpx.AsyncClient) -> None:
    await api.post("/mandates/card/change")  # the person never enters the new card
    rows = await _mandates()
    assert [m.status for m in rows] == ["active", "pending_card"]
    assert rows[0].rec_id_enc is not None


async def test_a_flitt_card_is_bound_only_after_flitt_approves_it(
    system: System, api: httpx.AsyncClient
) -> None:
    r = await api.post("/mandates/card/flitt")
    assert r.status_code == 200, r.text
    url = r.json()["approval_url"]
    early = await api.post("/mandates/card/flitt/refresh")
    assert early.json()["state"] == "pending"  # returning without paying binds nothing
    assert (await _mandates())[0].flitt_token_enc is None
    await system.browser.post(urlparse(url).path, data={"card": "4444 5555 6666 7777"})
    done = await api.post("/mandates/card/flitt/refresh")
    assert done.json()["state"] == "bound", done.text
    (m,) = await _mandates()
    token = system.ctx.decrypt(m.flitt_token_enc or "")
    assert (m.flitt_card_mask, flitt_double.state.tokens[token]) == ("•••• 7777", "444455XXXXXX7777")
    view = (await api.get("/settings/payments")).json()["flitt"]
    assert (view["bound"], view["mask"]) == (True, "•••• 7777")
    order = next(o for o in flitt_double.state.orders.values() if o.wants_token)
    assert order.reversed_amount == order.amount  # the 0.10 GEL hold is released at once


async def test_a_declined_flitt_card_is_not_stored(system: System, api: httpx.AsyncClient) -> None:
    url = (await api.post("/mandates/card/flitt")).json()["approval_url"]
    order = flitt_double.state.orders[urlparse(url).path.rsplit("/", 1)[-1]]
    order.amount = 113  # the double declines amounts ending in 13
    await system.browser.post(urlparse(url).path, data={"card": "4444 5555 6666 7777"})
    assert (await api.post("/mandates/card/flitt/refresh")).json()["state"] == "failed"
    (m,) = await _mandates()
    assert (m.flitt_token_enc, m.flitt_binding_id) == (None, None)


async def test_a_tbc_card_change_keeps_the_flitt_card(system: System, api: httpx.AsyncClient) -> None:
    url = (await api.post("/mandates/card/flitt")).json()["approval_url"]
    await system.browser.post(urlparse(url).path, data={"card": "4444 5555 6666 7777"})
    await api.post("/mandates/card/flitt/refresh")
    url = (await api.post("/mandates/card/change")).json()["approval_url"]
    await system.browser.post(urlparse(url).path, data={"card": "5555 4444 3333 2222"})
    new = (await _mandates())[-1]
    await api.post(f"/mandates/{new.pk}/binding/refresh")
    assert (await _mandates())[-1].flitt_card_mask == "•••• 7777"
