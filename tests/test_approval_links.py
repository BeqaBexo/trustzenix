"""SMS approval links and step-up OTP (spec §13.3): single-use, open-only, 3 wrong attempts block."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import db, tenancy
from control_plane.approvals import service as approvals
from control_plane.models import Approval, AuditLog, PolicyDecision, Run
from control_plane.seed import seed
from tests.harness import System, build_system
from tests.test_api import _client, _wait

pytestmark = pytest.mark.db


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:
    sys_ = build_system(tmp_path, migrated, public_base_url="https://demo.example")
    assert (await seed(sys_.ctx, sys_.enter_card))["status"] == "active"
    return sys_


@pytest.fixture
async def api(system: System) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(system) as c:
        yield c


@pytest.fixture
def codes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Capture the link code the SMS would carry (only its SHA-256 is stored)."""
    seen: list[str] = []
    original = approvals.new_link

    def spy(s: AsyncSession, approval: Approval) -> str:
        seen.append(original(s, approval))
        return seen[-1]

    monkeypatch.setattr(approvals, "new_link", spy)
    return seen


async def _pending(api: httpx.AsyncClient) -> dict:
    run_id = (
        await api.post("/runs", json={"request": "შეუკვეთე 500 ჭიქა და 2 კგ ყავა", "lang": "ka"})
    ).json()["run_id"]
    return await _wait(api, run_id, "awaiting_approval")


async def _events(name: str) -> list[AuditLog]:
    async with db.session_scope() as s:
        return list((await s.exec(select(AuditLog).where(AuditLog.event == name))).all())


async def test_link_opens_the_card_once_and_never_approves(api: httpx.AsyncClient, codes: list[str]) -> None:
    view = await _pending(api)
    opened = await api.get(f"/a/{codes[0]}")
    assert opened.status_code == 200
    assert opened.json() == {
        "approval_id": view["approval"]["id"],
        "next": f"/approve/{view['approval']['id']}",
    }
    card = (await api.get(f"/approvals/{view['approval']['id']}")).json()
    assert card["status"] == "pending"  # opening is not approving
    assert card["otp_required"] is False  # risk below 60: no step-up

    again = await api.get(f"/a/{codes[0]}")
    assert again.status_code == 404
    assert again.json()["code"] == "approval_link_invalid"
    assert len(await _events("approval_link.invalid")) == 1


async def test_unknown_codes_alert_but_never_lock_an_approval(
    api: httpx.AsyncClient, codes: list[str]
) -> None:
    """Guesses cannot be tied to an approval, so they must not let anyone lock Nino out (ADR-0006)."""
    view = await _pending(api)
    for guess in ("aaaaaa", "bbbbbb", "cccccc"):
        assert (await api.get(f"/a/{guess}")).status_code == 404
    with tenancy.use(None):  # unknown codes belong to no company: the platform chain records them
        assert len(await _events("approval_link.probing")) == 1
    assert await _events("approval_bruteforce") == []
    assert (await api.get(f"/a/{codes[0]}")).status_code == 200
    card = (await api.get(f"/approvals/{view['approval']['id']}")).json()
    assert card["status"] == "pending"


async def test_three_failures_on_one_link_block_its_approval(
    api: httpx.AsyncClient, codes: list[str]
) -> None:
    view = await _pending(api)
    assert (await api.get(f"/a/{codes[0]}")).status_code == 200
    for _ in range(3):  # re-using a spent link is tied to this approval
        assert (await api.get(f"/a/{codes[0]}")).status_code == 404
    async with db.session_scope() as s:
        approval = await s.get(Approval, view["approval"]["id"])
        run = await s.get(Run, view["run_id"])
        assert approval
        assert run
        assert (approval.status, approval.reason) == ("rejected", "approval_bruteforce")
        assert run.status == "cancelled"
    assert len(await _events("approval_bruteforce")) == 1
    late = await api.post(
        f"/approvals/{view['approval']['id']}/approve", headers={"Idempotency-Key": "late-0001"}
    )
    assert late.status_code == 409


async def test_risky_approval_needs_the_sms_otp(
    system: System, api: httpx.AsyncClient, codes: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    async def fake_send_otp(_s: AsyncSession, code: str) -> bool:
        sent.append(code)
        return True

    assert system.ctx.notifier
    monkeypatch.setattr(system.ctx.notifier, "send_otp", fake_send_otp)
    view = await _pending(api)
    approval_id = view["approval"]["id"]
    async with db.session_scope() as s:
        decision = (
            await s.exec(select(PolicyDecision).where(PolicyDecision.cart_id == view["cart"]["id"]))
        ).one()
        decision.risk_score = 75

    assert (await api.get(f"/a/{codes[0]}")).status_code == 200
    assert len(sent) == 1
    assert (await api.get(f"/approvals/{approval_id}")).json()["otp_required"] is True

    wrong = "0000" if sent[0] != "0000" else "1111"
    no_code = await api.post(f"/approvals/{approval_id}/approve", headers={"Idempotency-Key": "otp-0001"})
    assert (no_code.status_code, no_code.json()["code"]) == (403, "otp_invalid")
    bad = await api.post(
        f"/approvals/{approval_id}/approve", json={"otp": wrong}, headers={"Idempotency-Key": "otp-0002"}
    )
    assert bad.status_code == 403
    ok = await api.post(
        f"/approvals/{approval_id}/approve", json={"otp": sent[0]}, headers={"Idempotency-Key": "otp-0003"}
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "approved"
    assert len(await _events("approval_otp.invalid")) == 2
