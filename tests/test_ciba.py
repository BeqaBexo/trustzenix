"""US-17 TBC ID CIBA approval (ADR-0017): the owner decides in the (simulated) bank app; code applies it."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from sqlmodel import select

import mock_tbc.app as mock
from control_plane import db
from control_plane.approvals import ciba
from control_plane.models import Approval, AuditLog, NotificationPrefs, Payment, Run, Tenant
from control_plane.seed import DEMO_TENANT_ID as TENANT_ID
from control_plane.seed import seed
from tests.harness import System, build_system
from tests.test_api import _client, _wait

pytestmark = pytest.mark.db


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:
    mock.state.ciba.clear()
    sys_ = build_system(tmp_path, migrated)
    assert (await seed(sys_.ctx, sys_.enter_card))["status"] == "active"
    async with db.session_scope() as s:
        tenant = await s.get(Tenant, TENANT_ID)
        assert tenant is not None
        tenant.plan_id = "business"  # the plan with the ciba_mock channel
        prefs = await s.get(NotificationPrefs, TENANT_ID)
        assert prefs is not None
        prefs.phone, prefs.phone_verified = "+995555123456", True
    return sys_


@pytest.fixture
async def api(system: System) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(system) as c:
        yield c


async def _pending(api: httpx.AsyncClient) -> tuple[str, str]:
    run_id = (
        await api.post("/runs", json={"request": "შეუკვეთე 500 ჭიქა და 2 კგ ყავა", "lang": "ka"})
    ).json()["run_id"]
    view = await _wait(api, run_id, "awaiting_approval")
    return run_id, view["approval"]["id"]


async def _bank_app(system: System, decision: str) -> str:
    """The owner taps a button in the simulated TBC app."""
    (req,) = [r for r in mock.state.ciba.values() if r.status == "pending"]
    r = await system.browser.post(f"/mock/ciba/{req.auth_req_id}/decide", data={"decision": decision})
    assert r.status_code == 303
    return req.binding_message


async def _poll(api: httpx.AsyncClient, approval_id: str) -> dict:
    async with db.session_scope() as s:  # the bank asks for `interval` seconds between polls
        a = await s.get(Approval, approval_id)
        assert a is not None
        a.ciba_next_poll_at = None
    return (await api.get(f"/approvals/{approval_id}/ciba")).json()


async def test_approved_in_the_bank_app_pays(system: System, api: httpx.AsyncClient) -> None:
    run_id, approval_id = await _pending(api)
    card = (await api.get(f"/approvals/{approval_id}")).json()
    assert card["ciba"]["sent"] is False
    sent = (await api.post(f"/approvals/{approval_id}/ciba")).json()
    assert sent["sent"] is True
    again = await api.post(f"/approvals/{approval_id}/ciba")  # idempotent while live
    assert again.json()["sent"] is True
    assert len(mock.state.ciba) == 1
    assert (await _poll(api, approval_id))["status"] == "pending"  # authorization_pending
    message = await _bank_app(system, "approve")
    assert card["ciba"]["code"] in message  # the owner can match the two screens
    assert (await _poll(api, approval_id))["status"] == "approved"
    await _wait(api, run_id, "paid_hold")
    async with db.session_scope() as s:
        a = await s.get(Approval, approval_id)
        assert a is not None
        assert a.signature
        assert a.channel == "ciba_mock"  # the receipt names where the owner decided
        events = [e.event for e in (await s.exec(select(AuditLog).where(AuditLog.run_id == run_id))).all()]
        assert {"approval.ciba_sent", "approval.ciba_confirmed", "approval.approved"} <= set(events)
        assert (await s.exec(select(Payment).where(Payment.run_id == run_id))).one()


async def test_rejected_in_the_bank_app_cancels(system: System, api: httpx.AsyncClient) -> None:
    run_id, approval_id = await _pending(api)
    await api.post(f"/approvals/{approval_id}/ciba")
    await _bank_app(system, "reject")
    assert (await _poll(api, approval_id))["status"] == "rejected"
    async with db.session_scope() as s:
        run = await s.get(Run, run_id)
        assert run is not None
        assert run.status == "cancelled"
        assert not (await s.exec(select(Payment).where(Payment.run_id == run_id))).first()


async def test_bank_down_fails_closed_and_web_still_works(system: System, api: httpx.AsyncClient) -> None:
    _, approval_id = await _pending(api)
    assert system.ctx.ciba is not None

    async def down(*_: object) -> ciba.Started:
        raise ciba.CibaUnavailable("connect timeout")

    system.ctx.ciba.authorize = down  # type: ignore[method-assign]
    r = await api.post(f"/approvals/{approval_id}/ciba")
    assert r.status_code == 503
    assert r.json()["code"] == "ciba_unavailable"
    async with db.session_scope() as s:
        a = await s.get(Approval, approval_id)
        assert a is not None
        assert a.status == "pending"  # nothing decided


async def test_plan_without_the_channel_refuses(system: System, api: httpx.AsyncClient) -> None:
    _, approval_id = await _pending(api)
    async with db.session_scope() as s:
        tenant = await s.get(Tenant, TENANT_ID)
        assert tenant is not None
        tenant.plan_id = "pro"
    r = await api.post(f"/approvals/{approval_id}/ciba")
    assert r.status_code == 403
    assert (await api.get(f"/approvals/{approval_id}")).json()["ciba"] is None


async def test_token_is_issued_once() -> None:
    transport = httpx.ASGITransport(app=mock.app)
    client = ciba.CibaClient(base_url="http://mock", client_id=mock.CLIENT_ID, transport=transport)
    started = await client.authorize({"msisdn": "+995555123456"}, "test", "ka")
    mock.state.ciba[started.auth_req_id].status = "approved"
    assert (await client.poll(started.auth_req_id))[0] == "approved"
    with pytest.raises(ciba.CibaUnavailable):  # invalid_grant: a replayed auth_req_id never approves again
        await client.poll(started.auth_req_id)
    with pytest.raises(ciba.CibaUnavailable):
        await client.authorize({"msisdn": "555"}, "bad hint", "ka")
