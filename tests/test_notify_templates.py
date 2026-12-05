# ruff: noqa: F811 — the shared `system` fixture is imported
"""SMS / e-mail texts are data (ADR-0028 amendment): one platform default per event in content_texts; a
company may reword its own (step-up, audited) within safe rules;
the message sent uses the company's wording."""

from __future__ import annotations

import pytest
from sqlmodel import select

from control_plane import db, tenancy
from control_plane.models import AuditLog, NotificationEvent
from control_plane.notify import templates
from control_plane.notify.templates import TemplateError, check
from tests.guard.test_guard_service import _nike, system  # noqa: F401
from tests.harness import System
from tests.identity import demo_sign_in
from tests.test_api import _client

DEFAULT = "[TrustZenix] {number}: {title} — {amount}. Approve: {link}"


def test_a_safe_rewording_passes() -> None:
    check(DEFAULT, "{number} · {amount} — დაადასტურე: {link}", 480)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("", "empty"),
        ("x" * 481, "too_long"),
        ("{number} {amount}", "link_required"),
        ("{number} {card} {link}", "unknown_placeholder"),
        ("{number.__class__} {link}", "bad_placeholder"),
        ("{amount:>99999} {link}", "bad_placeholder"),
        ("{link} {", "bad_placeholder"),
        ("pay at https://evil.example {link}", "no_links"),
        ("see tbc-pay.ge {link}", "no_links"),
    ],
)
def test_unsafe_texts_are_refused(text: str, code: str) -> None:
    with pytest.raises(TemplateError) as err:
        check(DEFAULT, text, 480)
    assert err.value.code == code


@pytest.mark.db
async def test_every_event_has_a_template_and_a_company_rewords_one(system: System) -> None:
    async with _client(system, auth=False) as c:
        await demo_sign_in(c)
        h, tid, _rid, _cid = await _nike(c)
        items = (await c.get("/settings/notifications/templates", headers=h)).json()["items"]
        async with db.session_scope() as s:
            events = {e.code for e in (await s.exec(select(NotificationEvent))).all()}
        assert {i["code"] for i in items} == events
        bad = await c.put(
            "/settings/notifications/templates/approval_needed",
            json={"ka": "{number} {amount}", "en": "{number} {amount} {link}"}, headers=h,
        )  # fmt: skip
        assert (bad.status_code, bad.json()["code"]) == (422, "template_link_required")
        mine = {"ka": "დასტური გვჭირდება: {title}, {amount} — {link}", "en": "Approve {title}: {link}"}
        ok = await c.put("/settings/notifications/templates/approval_needed", json=mine, headers=h)
        assert ok.status_code == 200, ok.text
        row = next(i for i in ok.json()["items"] if i["code"] == "approval_needed")
        assert (row["custom"], row["text"]["ka"]) == (True, mine["ka"])
        with tenancy.use(tid):
            async with db.session_scope() as s:
                assert await templates.message(s, "approval_needed") == mine["ka"]
                assert "notify.template_saved" in (await s.exec(select(AuditLog.event))).all()
        back = await c.delete("/settings/notifications/templates/approval_needed", headers=h)
        assert next(i for i in back.json()["items"] if i["code"] == "approval_needed")["custom"] is False
