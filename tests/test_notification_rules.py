"""Notification rules and log (migration 0034): when an event is sent, by which channel, from which amount;
what was sent, where and with which result — masked, without usable links."""

from __future__ import annotations

import pytest

from control_plane.models import NotificationEvent, NotificationRule
from control_plane.notify.notifier import channels_for, preview
from control_plane.notify.rules import _weaker
from control_plane.seed import seed
from tests.guard.test_guard_service import _buy, _limit, _nike
from tests.harness import System, build_system
from tests.identity import demo_sign_in
from tests.test_api import _client

EVENT = NotificationEvent(
    code="approval_needed",
    label_ka="",
    label_en="",
    channels=["sms", "email"],
    default_channels=["sms"],
    urgent=False,
    amount_based=True,
)


def _rule(**kw: object) -> NotificationRule:
    return NotificationRule(tenant_id="t", event="approval_needed", **kw)


def test_the_rule_decides_the_channels() -> None:
    assert channels_for(EVENT, None, None, quiet=False) == {"sms"}  # no rule yet: the event's defaults
    assert channels_for(EVENT, _rule(enabled=False, channels=["sms"]), None, quiet=False) == set()
    on = _rule(enabled=True, channels=["sms", "email", "telegram"], min_amount_minor=50000)
    assert channels_for(EVENT, on, 60000, quiet=False) == {"sms", "email"}  # telegram is not allowed for it
    assert channels_for(EVENT, on, 40000, quiet=False) == set()  # below the company's minimum
    assert channels_for(EVENT, on, 60000, quiet=True) == {"email"}  # quiet hours: SMS waits
    urgent = EVENT.model_copy(update={"urgent": True})
    assert channels_for(urgent, on, 60000, quiet=True) == {"sms", "email"}
    assert channels_for(None, on, 60000, quiet=False) == set()  # unknown event: web only


def test_a_weaker_rule_is_recognised_and_links_never_reach_the_log() -> None:
    before = {"enabled": True, "channels": ["sms", "email"], "min_amount_minor": None}
    assert _weaker(before, False, ["sms", "email"], None)
    assert _weaker(before, True, ["sms"], None)
    assert _weaker(before, True, ["sms", "email"], 1000)
    assert not _weaker(before, True, ["sms", "email", "telegram"], None)
    assert preview("approve: https://app.trustzenix.ge/a/SECRET123 now") == "approve: [link] now"


@pytest.fixture
async def system(pg: None, migrated: str, tmp_path) -> System:  # type: ignore[no-untyped-def]
    sys_ = build_system(tmp_path, migrated)
    await seed(sys_.ctx, sys_.enter_card)
    return sys_


@pytest.mark.db
async def test_rules_screen_saves_a_rule_and_the_log_shows_what_was_sent(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _, _, cid = await _nike(c)
        screen = (await c.get("/settings/notifications/rules", headers=h)).json()
        approval = next(e for e in screen["events"] if e["code"] == "approval_needed")
        assert approval["desc"]["ka"]
        assert approval["amount_based"] is True
        saved = await c.put(
            "/settings/notifications/rules/payment_captured",
            json={"enabled": True, "channels": ["email"], "min_amount": "100.00"},
            headers=h,
        )
        assert saved.status_code == 200, saved.text
        paid = next(e for e in saved.json()["events"] if e["code"] == "payment_captured")
        assert (paid["rule"]["channels"], paid["rule"]["min_amount"]) == (["email"], "100.00")
        bad = await c.put(
            "/settings/notifications/rules/candidates_ready",
            json={"enabled": True, "channels": ["telegram"]},
            headers=h,
        )
        assert bad.json()["code"] == "channel_not_allowed"
        await c.post(
            "/notifications/recipients",
            json={"event": "payment_captured", "channel": "email", "address": "finance@dressup.ge"},
            headers=h,
        )
        await _limit(c, h, industry=500000)
        assert (await _buy(c, h, cid)).json()["status"] == 0  # 1 374 ₾ ≥ 100 ₾: the e-mail goes
        log = (await c.get("/notifications/log?channel=email", headers=h)).json()
        assert log["total"] == 1
        item = log["items"][0]
        assert (item["event"], item["to"], item["status"]) == (
            "payment_captured",
            "f•••@dressup.ge",
            "queued",
        )
        assert "http" not in (item["preview"] or "")
        assert item["event_label"]["en"]


@pytest.mark.db
async def test_below_the_minimum_only_the_web_notice_is_kept(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, _, _, cid = await _nike(c)
        await c.post(
            "/notifications/recipients",
            json={"event": "payment_captured", "channel": "email", "address": "finance@dressup.ge"},
            headers=h,
        )
        await c.put(
            "/settings/notifications/rules/payment_captured",
            json={"enabled": True, "channels": ["email"], "min_amount": "5000"},
            headers=h,
        )
        await _limit(c, h, industry=500000)
        assert (await _buy(c, h, cid)).json()["status"] == 0
        assert (await c.get("/notifications/log?channel=email", headers=h)).json()["total"] == 0
        web = (await c.get("/notifications/log?channel=web&event=payment_captured", headers=h)).json()
        assert web["total"] == 1


@pytest.mark.db
async def test_the_settings_menu_and_texts_come_from_the_database(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, *_ = await _nike(c)
        body = (await c.get("/settings/content", headers=h)).json()
        codes = [x["code"] for x in body["sections"]]
        assert codes[0] == "overview"
        assert {"notifications", "log", "sources", "payments"} <= set(codes)
        assert body["texts"]["st.title"]["ka"]
        assert body["lists"]["plan_limits"][0] == "active_mandates"
        assert "failed" in body["lists"]["log_bad_statuses"]


@pytest.mark.db
async def test_the_log_offers_only_the_filters_the_database_lists(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, *_ = await _nike(c)
        ok = (await c.get("/notifications/log?status=failed", headers=h)).json()
        bad = await c.get("/notifications/log?channel=pigeon", headers=h)
    assert ok["filters"]["channels"] == ["web", "sms", "email", "telegram"]
    assert (bad.status_code, bad.json()["code"]) == (422, "bad_filter")
