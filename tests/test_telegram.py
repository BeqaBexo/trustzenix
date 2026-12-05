"""US-15 Telegram approvals (ADR-0012): outbox, signed buttons, owner-only, step-up stays in the app."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlmodel import select

from control_plane import db
from control_plane.models import (
    Approval,
    AuditLog,
    Notification,
    NotificationPrefs,
    NotificationRule,
    PolicyDecision,
    Run,
)
from control_plane.notify import telegram_worker as worker
from control_plane.notify.telegram import TelegramClient, sign_callback, verify_callback
from control_plane.seed import DEMO_TENANT_ID as TENANT_ID
from control_plane.seed import seed
from tests.harness import System, build_system
from tests.test_api import _client, _wait

pytestmark = pytest.mark.db
TOKEN, OWNER, STRANGER = "123456:TEST-TOKEN", "4242", "999"


class FakeTelegram:
    """Bot API double: records every call, serves queued updates, can be told to fail."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.updates: list[dict[str, Any]] = []
        self.fail = False
        self._next_id = 100

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path.startswith(f"/bot{TOKEN}/")
        method, body = request.url.path.rsplit("/", 1)[1], json.loads(request.content)
        self.calls.append((method, body))
        if self.fail:
            return httpx.Response(502, json={"ok": False, "error_code": 502, "description": "Bad Gateway"})
        if method == "getUpdates":
            result: Any = [u for u in self.updates if u["update_id"] >= body["offset"]]
        elif method == "sendMessage":
            self._next_id += 1
            result = {"message_id": self._next_id}
        else:
            result = True
        return httpx.Response(200, json={"ok": True, "result": result})

    def sent(self, method: str) -> list[dict[str, Any]]:
        return [body for name, body in self.calls if name == method]


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:
    sys_ = build_system(tmp_path, migrated, telegram_bot_token=TOKEN, telegram_owner_chat_id=OWNER)
    assert (await seed(sys_.ctx, sys_.enter_card))["status"] == "active"
    async with db.session_scope() as s:
        prefs = await s.get(NotificationPrefs, TENANT_ID)
        assert prefs
        prefs.quiet_hours_json = {}
        s.add(NotificationRule(tenant_id=TENANT_ID, event="approval_needed", channels=["telegram"]))
    return sys_


@pytest.fixture
async def api(system: System) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(system) as c:
        yield c


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def client(tg: FakeTelegram) -> TelegramClient:
    return TelegramClient(TOKEN, transport=httpx.MockTransport(tg.handler))


async def _pending(api: httpx.AsyncClient) -> dict:
    run_id = (
        await api.post("/runs", json={"request": "შეუკვეთე 500 ჭიქა და 2 კგ ყავა", "lang": "ka"})
    ).json()["run_id"]
    return await _wait(api, run_id, "awaiting_approval")


def _press(update_id: int, user: str, data: str, message_id: int = 101) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb{update_id}",
            "from": {"id": int(user)},
            "data": data,
            "message": {"message_id": message_id, "chat": {"id": int(OWNER)}, "text": "card"},
        },
    }


async def _approval(approval_id: str) -> Approval:
    async with db.session_scope() as s:
        approval = await s.get(Approval, approval_id)
        assert approval
        return approval


async def _events(name: str) -> list[AuditLog]:
    async with db.session_scope() as s:
        return list((await s.exec(select(AuditLog).where(AuditLog.event == name))).all())


def test_callback_data_is_signed_and_fits_telegram() -> None:
    data = sign_callback(TOKEN, "a", "apv_0123456789")
    assert len(data.encode()) <= 64
    assert verify_callback(TOKEN, data) == ("a", "apv_0123456789")
    assert verify_callback(TOKEN, "r" + data[1:]) is None  # kind flipped, mac kept
    assert verify_callback("other:token", data) is None
    assert verify_callback(TOKEN, "a|apv_0123456789|forged") is None


async def test_approval_is_queued_then_sent_with_signed_buttons(
    system: System, api: httpx.AsyncClient, tg: FakeTelegram, client: TelegramClient
) -> None:
    view = await _pending(api)
    async with db.session_scope() as s:
        queued = (await s.exec(select(Notification).where(Notification.channel == "telegram"))).one()
        assert (queued.status, queued.approval_id) == ("queued", view["approval"]["id"])
    assert tg.calls == []  # the request path never calls Telegram (outbox)

    assert await worker.flush_outbox(system.ctx, client) == 1
    (message,) = tg.sent("sendMessage")
    assert message["chat_id"] == OWNER
    buttons = message["reply_markup"]["inline_keyboard"][0]
    assert [verify_callback(TOKEN, b["callback_data"]) for b in buttons] == [
        ("a", view["approval"]["id"]),
        ("r", view["approval"]["id"]),
    ]
    async with db.session_scope() as s:
        row = await s.get(Notification, queued.id)
        assert row
        assert (row.status, row.provider_msg_id) == ("sent", "101")
    assert await worker.flush_outbox(system.ctx, client) == 0  # sent once


async def test_owner_approves_with_one_press_and_payment_follows(
    system: System, api: httpx.AsyncClient, tg: FakeTelegram, client: TelegramClient
) -> None:
    view = await _pending(api)
    approval_id = view["approval"]["id"]
    tg.updates = [_press(1, OWNER, sign_callback(TOKEN, "a", approval_id))]
    assert await worker.poll_once(system.ctx, client, timeout_s=0) == 1

    assert (await _approval(approval_id)).status == "approved"
    (audit,) = await _events("approval.approved")
    assert audit.payload_json["channel"] == "telegram"
    await _wait(api, view["run_id"], "paid_hold")  # money held, same as the web approve
    assert tg.sent("answerCallbackQuery")
    edited = tg.sent("editMessageText")[0]
    assert edited["reply_markup"] == {"inline_keyboard": []}  # no live buttons after a decision

    # Telegram redelivers the same press: offset moved on, and a second decision is impossible anyway
    tg.updates.append(_press(2, OWNER, sign_callback(TOKEN, "a", approval_id)))
    assert await worker.poll_once(system.ctx, client, timeout_s=0) == 1
    assert len(await _events("approval.approved")) == 1


async def test_strangers_and_forged_buttons_change_nothing(
    system: System, api: httpx.AsyncClient, tg: FakeTelegram, client: TelegramClient
) -> None:
    view = await _pending(api)
    approval_id = view["approval"]["id"]
    tg.updates = [
        _press(1, STRANGER, sign_callback(TOKEN, "a", approval_id)),
        _press(2, OWNER, f"a|{approval_id}|AAAAAAAAAAAAAAAA"),
        _press(3, OWNER, sign_callback("999:OTHER", "a", approval_id)),
    ]
    assert await worker.poll_once(system.ctx, client, timeout_s=0) == 3
    assert (await _approval(approval_id)).status == "pending"
    assert len(await _events("telegram.foreign_user")) == 1
    assert len(await _events("telegram.bad_signature")) == 2
    assert tg.sent("editMessageText") == []


async def test_high_risk_has_no_approve_button_and_a_press_is_refused(
    system: System, api: httpx.AsyncClient, tg: FakeTelegram, client: TelegramClient
) -> None:
    view = await _pending(api)
    approval_id = view["approval"]["id"]
    async with db.session_scope() as s:
        decision = (
            await s.exec(select(PolicyDecision).where(PolicyDecision.cart_id == view["cart"]["id"]))
        ).one()
        decision.risk_score = 75
        row = (await s.exec(select(Notification).where(Notification.channel == "telegram"))).one()
        row.payload_json = (row.payload_json or {}) | {"approve_button": False}
    await worker.flush_outbox(system.ctx, client)
    buttons = tg.sent("sendMessage")[0]["reply_markup"]["inline_keyboard"][0]
    assert [verify_callback(TOKEN, b["callback_data"]) for b in buttons] == [("r", approval_id)]

    tg.updates = [_press(1, OWNER, sign_callback(TOKEN, "a", approval_id))]  # validly signed, still refused
    await worker.poll_once(system.ctx, client, timeout_s=0)
    assert (await _approval(approval_id)).status == "pending"
    assert len(await _events("approval.step_up_required")) == 1


async def test_reject_cancels_the_run(
    system: System, api: httpx.AsyncClient, tg: FakeTelegram, client: TelegramClient
) -> None:
    view = await _pending(api)
    tg.updates = [_press(1, OWNER, sign_callback(TOKEN, "r", view["approval"]["id"]))]
    await worker.poll_once(system.ctx, client, timeout_s=0)
    approval = await _approval(view["approval"]["id"])
    assert (approval.status, approval.reason) == ("rejected", "rejected_in_telegram")
    async with db.session_scope() as s:
        run = await s.get(Run, view["run_id"])
        assert run
        assert run.status == "cancelled"


async def test_failed_sends_retry_then_fail_and_decided_approvals_are_not_sent(
    system: System, api: httpx.AsyncClient, tg: FakeTelegram, client: TelegramClient
) -> None:
    view = await _pending(api)
    tg.fail = True
    assert await worker.flush_outbox(system.ctx, client) == 1
    async with db.session_scope() as s:
        row = (await s.exec(select(Notification).where(Notification.channel == "telegram"))).one()
        assert (row.status, row.attempts) == ("queued", 1)
        assert row.last_error
        assert TOKEN not in row.last_error
        row.attempts, row.next_attempt_at = worker.MAX_ATTEMPTS - 1, row.created_at
    await worker.flush_outbox(system.ctx, client)
    async with db.session_scope() as s:
        failed = await s.get(Notification, row.id)
        assert failed
        assert failed.status == "failed"
    assert len(await _events("notify.failed")) == 1

    # a second approval decided in the web app before the worker runs is cancelled, never sent
    tg.fail = False
    tg.calls.clear()
    await api.post(f"/approvals/{view['approval']['id']}/reject", json={"reason": "web"})
    async with db.session_scope() as s:
        s.add(
            Notification(
                event="approval_needed",
                channel="telegram",
                status="queued",
                approval_id=view["approval"]["id"],
                payload_json={"text": "x", "approval_id": view["approval"]["id"]},
                next_attempt_at=row.created_at,
            )
        )
    await worker.flush_outbox(system.ctx, client)
    assert tg.sent("sendMessage") == []
    async with db.session_scope() as s:
        statuses = {
            n.status for n in (await s.exec(select(Notification).where(Notification.channel == "telegram")))
        }
        assert statuses == {"failed", "cancelled"}


async def test_settings_report_the_bot_and_mask_the_chat(api: httpx.AsyncClient) -> None:
    body = (await api.get("/settings/notifications")).json()
    assert body["telegram"] == {"configured": True, "chat": "tg:••••242"}
