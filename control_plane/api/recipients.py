"""Who gets SMS and e-mail for which event (user request, ADR-0023 item 7). Events are data; recipients are
the company's own rows; every change is audited. Numbers and addresses are checked before they are stored."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlmodel import col, select

from control_plane import db, tenancy
from control_plane.audit import chain
from control_plane.errors import AppError
from control_plane.identity.domain import IdentityError, normalise_email, normalise_phone
from control_plane.models import NotificationEvent, NotificationRecipient
from control_plane.notify import rules
from control_plane.notify.notifier import mask_phone
from control_plane.security import CurrentPrincipal, Operator, Principal

router = APIRouter(tags=["notifications"], dependencies=[Operator])
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
MAX_PER_EVENT = 10


class RecipientIn(BaseModel):
    event: str = Field(min_length=1, max_length=60)
    channel: str = Field(pattern="^(sms|email)$")
    address: str = Field(min_length=3, max_length=254)
    label: str | None = Field(default=None, max_length=60)


def _address(channel: str, raw: str) -> str:
    try:
        if channel == "sms":
            return normalise_phone(raw)
        email = normalise_email(raw)
    except IdentityError as exc:
        raise AppError(422, "bad_address", "not a valid phone number or address") from exc
    if not EMAIL.match(email):
        raise AppError(422, "bad_address", "not a valid e-mail address")
    return email


def _view(r: NotificationRecipient) -> dict[str, Any]:
    return {
        "id": r.id,
        "event": r.event,
        "channel": r.channel,
        "address": r.address,
        "label": r.label,
        "active": r.active,
    }


@router.get("/notifications/recipients")
async def list_recipients() -> dict[str, Any]:
    async with db.session_scope() as s:
        events = (await s.exec(select(NotificationEvent).order_by(col(NotificationEvent.sort)))).all()
        rows = (await s.exec(select(NotificationRecipient).order_by(col(NotificationRecipient.id)))).all()
    return {
        "events": [{"code": e.code, "label": {"ka": e.label_ka, "en": e.label_en}} for e in events],
        "recipients": [_view(r) for r in rows],
    }


@router.post("/notifications/recipients")
async def add_recipient(body: RecipientIn, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    address = _address(body.channel, body.address)
    async with db.session_scope() as s:
        if await s.get(NotificationEvent, body.event) is None:
            raise AppError(404, "unknown_event", "no such event")
        same = (
            await s.exec(select(NotificationRecipient).where(NotificationRecipient.event == body.event))
        ).all()
        if len(same) >= MAX_PER_EVENT:
            raise AppError(422, "too_many_recipients", "at most 10 recipients per event")
        if any(r.channel == body.channel and r.address == address for r in same):
            raise AppError(409, "already_added", "this recipient is already there")
        row = NotificationRecipient(
            tenant_id=tenancy.require(),
            event=body.event,
            channel=body.channel,
            address=address,
            label=(body.label or "").strip() or None,
            created_by=who.user_id,
        )
        s.add(row)
        await rules.include_channel(s, body.event, body.channel, who)  # a recipient on a channel wants it on
        shown = mask_phone(address) if body.channel == "sms" else address
        await chain.append(
            s, "human", "notify.recipient_added", {"event": body.event, "channel": body.channel, "to": shown}
        )
        await s.flush()
        return _view(row)


@router.delete("/notifications/recipients/{recipient_id}")
async def remove_recipient(recipient_id: int, who: Principal = CurrentPrincipal) -> dict[str, Any]:
    async with db.session_scope() as s:
        row = await s.get(NotificationRecipient, recipient_id)  # row-level security: only this company's
        if row is None:
            raise AppError(404, "not_found", "no such recipient")
        await s.delete(row)
        await chain.append(
            s,
            "human",
            "notify.recipient_removed",
            {"event": row.event, "channel": row.channel, "by": who.user_id},
        )
    return {"ok": True}
