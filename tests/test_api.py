"""HTTP API (spec §8): auth, idempotency, full cycle over HTTP, kill switch, callback allowlist (E4, E5)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlmodel import select

from control_plane import db
from control_plane.main import create_app
from control_plane.models import AuditLog, Payment
from control_plane.security import secret
from control_plane.seed import seed
from tests.harness import System, build_system
from tests.identity import demo_sign_in

pytestmark = pytest.mark.db


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:
    sys_ = build_system(tmp_path, migrated, mock_tbc_url="http://mock-tbc.invalid")
    assert (await seed(sys_.ctx, sys_.enter_card))["status"] == "active"
    return sys_


def _client(system: System, client_ip: str = "127.0.0.1", auth: bool = True) -> httpx.AsyncClient:
    app = create_app(system.ctx, reconciler=False)
    headers = {"Authorization": f"Bearer {secret(system.ctx.settings, 'operator_token')}"} if auth else {}
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(client_ip, 5555)),
        base_url="http://cp",
        headers=headers,
    )


@pytest.fixture
async def api(system: System) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(system) as c:
        yield c


async def _wait(api: httpx.AsyncClient, run_id: str, *statuses: str) -> dict:
    for _ in range(100):
        view = (await api.get(f"/runs/{run_id}")).json()
        if view["status"] in statuses:
            return view
        await asyncio.sleep(0.1)
    raise AssertionError(f"run stuck in {view['status']}")


async def test_requires_auth_and_returns_problem_json(system: System) -> None:
    async with _client(system, auth=False) as anon:
        r = await anon.get("/mandates/active")
        assert r.status_code == 401
        assert r.headers["content-type"].startswith("application/problem+json")
        assert r.json()["code"] == "unauthorized"


async def test_session_cookie_needs_the_csrf_token_for_writes(system: System) -> None:
    async with _client(system, auth=False) as browser:
        await demo_sign_in(browser)
        assert (await browser.get("/mandates/active")).status_code == 200
        r = await browser.post("/kill-switch", json={"engaged": False})
        assert r.json()["code"] == "csrf"
        wrong = await browser.post("/kill-switch", json={"engaged": False}, headers={"X-CSRF-Token": "guess"})
        assert wrong.json()["code"] == "csrf"
        token = (await browser.get("/auth/me")).json()["csrf_token"]
        ok = await browser.post("/kill-switch", json={"engaged": False}, headers={"X-CSRF-Token": token})
        assert ok.status_code == 200


async def test_full_cycle_over_http(api: httpx.AsyncClient) -> None:
    run_id = (
        await api.post("/runs", json={"request": "შეუკვეთე 500 ჭიქა და 2 კგ ყავა", "lang": "ka"})
    ).json()["run_id"]
    view = await _wait(api, run_id, "awaiting_approval")
    assert view["policy"]["decision"] == "needs_approval"
    assert view["comparison"][0]["chosen"]
    assert view["comparison"][0]["total"] == "340.00"
    assert view["budget"] == {"spent": "560.00", "cap": "900.00", "remaining": "340.00", "today_card": "0.00"}
    approval_id = view["approval"]["id"]

    no_key = await api.post(f"/approvals/{approval_id}/approve")
    assert no_key.json()["code"] == "idempotency_key_required"
    first = await api.post(f"/approvals/{approval_id}/approve", headers={"Idempotency-Key": "approve-0001"})
    again = await api.post(f"/approvals/{approval_id}/approve", headers={"Idempotency-Key": "approve-0001"})
    assert first.json()["payment"]["status"] == "WaitingConfirm"
    assert again.json()["idempotent_replay"] is True

    view = await _wait(api, run_id, "paid_hold")
    payment_id = view["payment"]["id"]
    sim = (await api.post(f"/payments/{payment_id}/simulate-delivery", json={"mode": "partial"})).json()
    done = await api.post(
        f"/payments/{payment_id}/delivery",
        headers={"Idempotency-Key": "deliver-0001"},
        json={"delivered": sim["delivered_lines"], "evidence": "photo"},
    )
    assert done.json()["captured_minor"] == 31120
    refund = await api.post(
        f"/payments/{payment_id}/refund",
        headers={"Idempotency-Key": "refund-00001"},
        json={"amount": "16.20", "reason": "damaged cups"},
    )
    assert refund.json()["status"] == "completed"
    receipt = (await api.get(f"/receipts/{run_id}")).json()
    assert receipt["payment"]["returned"] == "45.00"
    assert (await api.get("/audit/verify")).json()["valid"] is True


async def test_kill_switch_releases_holds_and_blocks_new_runs(api: httpx.AsyncClient) -> None:
    run_id = (await api.post("/runs", json={"request": "შეუკვეთე 500 ჭიქა და 2 კგ ყავა"})).json()["run_id"]
    view = await _wait(api, run_id, "awaiting_approval")
    await api.post(
        f"/approvals/{view['approval']['id']}/approve", headers={"Idempotency-Key": "approve-0002"}
    )
    await _wait(api, run_id, "paid_hold")
    r = (await api.post("/kill-switch", json={"engaged": True, "reason": "test"})).json()
    assert r["engaged"]
    assert r["effects"]["holds_cancelled"] == 1
    assert r["effects"]["cards_deleted"] == 1
    assert (await api.get(f"/runs/{run_id}")).json()["payment"]["status"] == "Returned"
    blocked = await api.post("/runs", json={"request": "კიდევ ყავა"})
    assert blocked.status_code == 409


async def test_fake_callback_from_other_ip_is_rejected(system: System, api: httpx.AsyncClient) -> None:
    r = await api.post("/tbc/callback", json={"PaymentId": "tpay_fake"})
    assert r.status_code == 403
    async with db.session_scope() as s:
        assert (
            await s.exec(select(AuditLog).where(AuditLog.event == "callback_rejected"))
        ).first() is not None


async def test_callback_from_tbc_ip_rereads_status_and_is_idempotent(system: System) -> None:
    async with _client(system) as api:
        run_id = (await api.post("/runs", json={"request": "შეუკვეთე 500 ჭიქა და 2 კგ ყავა"})).json()[
            "run_id"
        ]
        view = await _wait(api, run_id, "awaiting_approval")
        await api.post(
            f"/approvals/{view['approval']['id']}/approve", headers={"Idempotency-Key": "approve-0003"}
        )
    async with db.session_scope() as s:
        pay_id = (await s.exec(select(Payment).where(Payment.run_id == run_id))).one().pay_id
    async with _client(system, client_ip="193.104.20.44") as bank:
        for _ in range(2):  # E4: duplicate callback is only logged
            assert (await bank.post("/tbc/callback", json={"PaymentId": pay_id})).status_code == 200
    async with db.session_scope() as s:
        events = (await s.exec(select(AuditLog.event).where(AuditLog.run_id == run_id))).all()
    assert events.count("payment.status_unchanged") == 2


async def test_attack_lab_endpoint(api: httpx.AsyncClient) -> None:
    r = (await api.post("/attacks/payee_swap/run")).json()
    assert (r["blocked"], r["blocked_by"], r["captured_amount"]) == (True, "merchant_allowed", 0)
    listing = (await api.get("/attacks")).json()["scenarios"]
    assert {s["scenario"] for s in listing} == {
        "hidden_instruction",
        "whisper",
        "price_swap",
        "payee_swap",
        "replay",
    }
