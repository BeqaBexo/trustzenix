"""Notification settings and history (settings screen): the rule of each event — when it is sent, to whom, by
which channel, from which amount — and the log of what was sent, where and with which result. Read and change
only this company's rows (row-level security); the log never shows a usable link or a full phone number."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import col, func, select

from control_plane import clock, db, money
from control_plane.content import service as content
from control_plane.errors import AppError
from control_plane.models import Notification, NotificationEvent, PlatformSetting
from control_plane.notify import rules, templates
from control_plane.security import CurrentPrincipal, Operator, Principal

router = APIRouter(tags=["notifications"], dependencies=[Operator])


class RuleIn(BaseModel):
    enabled: bool
    channels: list[Literal["sms", "email", "telegram"]] = Field(default_factory=list, max_length=3)
    min_amount: str | None = Field(default=None, pattern=r"^\d{1,9}(\.\d{1,2})?$")


@router.get("/settings/content")
async def settings_content() -> dict[str, Any]:
    """The settings hub's side menu and texts (ADR-0027); loaded once per visit."""
    async with db.session_scope() as s:
        sections = await content.sections(s)
        if not sections:  # fail closed: an unconfigured hub says so instead of guessing
            raise AppError(503, "content_missing", "settings sections are not in the database")
        return {
            "texts": await content.texts(s, "settings"),
            "sections": sections,
            "lists": await content.lists(s, "settings"),
        }


@router.get("/settings/notifications/rules")
async def get_rules() -> dict[str, Any]:
    async with db.session_scope() as s:
        return await rules.view(s)


@router.put("/settings/notifications/rules/{event}")
async def put_rule(event: str, body: RuleIn, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    minimum = _minor(body.min_amount)
    async with db.session_scope() as s:
        await rules.save(
            s, event, who, enabled=body.enabled, channels=list(body.channels), min_amount_minor=minimum
        )
    async with db.session_scope() as s:
        return await rules.view(s)


class TemplateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ka: str = Field(min_length=1, max_length=1000)
    en: str = Field(min_length=1, max_length=1000)


@router.get("/settings/notifications/templates")
async def get_templates() -> dict[str, Any]:
    async with db.session_scope() as s:
        return await templates.view(s)


@router.put("/settings/notifications/templates/{code}")
async def put_template(code: str, body: TemplateIn, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    async with db.session_scope() as s:
        await templates.save(s, code, body.ka, body.en, who)
    async with db.session_scope() as s:
        return await templates.view(s)


@router.delete("/settings/notifications/templates/{code}")
async def reset_template(code: str, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    async with db.session_scope() as s:
        await templates.reset(s, code, who)
    async with db.session_scope() as s:
        return await templates.view(s)


def _minor(value: str | None) -> int | None:
    if value is None or value == "":
        return None
    try:
        return money.to_minor(Decimal(value))
    except (InvalidOperation, ValueError) as exc:
        raise AppError(422, "bad_amount", "not an amount") from exc


def _mask(channel: str, to: str | None) -> str | None:
    """E-mail addresses are kept whole for the sender; the log shows only their first letter and domain."""
    if channel != "email" or not to or "@" not in to:
        return to
    name, domain = to.split("@", 1)
    return f"{name[:1]}•••@{domain}"


async def _setting(s: Any, key: str) -> int:
    row = await s.get(PlatformSetting, key)
    try:
        return int(row.value) if row else 0
    except ValueError:
        return 0


@router.get("/notifications/log")
async def notification_log(
    channel: str | None = Query(default=None, max_length=20),
    status: str | None = Query(default=None, max_length=20),
    event: str | None = Query(default=None, max_length=60),
    page: int = Query(default=1, ge=1, le=1000),
) -> dict[str, Any]:
    """What was sent: when, which event, where to (masked), which channel, the text (no links), the result."""
    async with db.session_scope() as s:
        size, days = await _setting(s, "notify.log_page_size"), await _setting(s, "notify.log_days")
        allowed = await content.lists(s, "settings")
        if size <= 0 or days <= 0 or not allowed.get("log_channels"):  # fail closed: unconfigured log
            raise AppError(503, "content_missing", "notification log settings are not in the database")
        if (channel and channel not in allowed["log_channels"]) or (
            status and status not in allowed.get("log_statuses", [])
        ):
            raise AppError(422, "bad_filter", "this filter is not offered")
        where = [col(Notification.created_at) >= clock.now() - timedelta(days=days)]
        if channel:
            where.append(col(Notification.channel) == channel)
        if status:
            where.append(col(Notification.status) == status)
        if event:
            where.append(col(Notification.event) == event)
        total = (await s.exec(select(func.count()).select_from(Notification).where(*where))).one()
        rows = (
            await s.exec(
                select(Notification)
                .where(*where)
                .order_by(col(Notification.created_at).desc(), col(Notification.id).desc())
                .offset((page - 1) * size)
                .limit(size)
            )
        ).all()
        labels = {
            e.code: {"ka": e.label_ka, "en": e.label_en}
            for e in (await s.exec(select(NotificationEvent))).all()
        }
    return {
        "page": page,
        "size": size,
        "total": total,
        "days": days,
        "filters": {"channels": allowed["log_channels"], "statuses": allowed.get("log_statuses", [])},
        "items": [
            {
                "id": n.id,
                "at": n.created_at,
                "event": n.event,
                "event_label": labels.get(n.event),
                "channel": n.channel,
                "to": _mask(n.channel, n.destination_masked),
                "status": n.status,
                "preview": (n.payload_json or {}).get("preview"),
                "error": n.last_error,
                "attempts": n.attempts,
                "sent_at": n.sent_at,
            }
            for n in rows
        ],
    }
