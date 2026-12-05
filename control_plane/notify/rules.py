"""A company's notification rules (migration 0034): one per event — on/off, the channels, a minimum amount.
Events and their allowed channels are data; making a rule weaker (off, a channel removed, a higher minimum)
can hide an attack from the owner, so it needs a fresh second factor (ADR-0015 §6). Changes are audited."""

from __future__ import annotations

from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, tenancy
from control_plane.audit import chain
from control_plane.errors import AppError
from control_plane.models import NotificationEvent, NotificationGroup, NotificationRecipient, NotificationRule
from control_plane.security import Principal, ensure_step_up


async def events(s: AsyncSession) -> list[NotificationEvent]:
    return list((await s.exec(select(NotificationEvent).order_by(col(NotificationEvent.sort)))).all())


async def effective(s: AsyncSession) -> dict[str, dict[str, Any]]:
    """Every event's rule as it applies now: the company's own row, or the event's defaults."""
    rules = {r.event: r for r in (await s.exec(select(NotificationRule))).all()}
    out: dict[str, dict[str, Any]] = {}
    for e in await events(s):
        r = rules.get(e.code)
        out[e.code] = {
            "enabled": r.enabled if r else True,
            "channels": [c for c in (r.channels if r else e.default_channels) if c in e.channels],
            "min_amount_minor": r.min_amount_minor if r else None,
            "custom": r is not None,
        }
    return out


async def view(s: AsyncSession) -> dict[str, Any]:
    """The rules screen: groups, events with when/how they are sent, the rule and the recipients' count."""
    groups = (await s.exec(select(NotificationGroup).order_by(col(NotificationGroup.sort)))).all()
    counts: dict[tuple[str, str], int] = {}
    for r in (await s.exec(select(NotificationRecipient).where(NotificationRecipient.active))).all():
        counts[(r.event, r.channel)] = counts.get((r.event, r.channel), 0) + 1
    rules = await effective(s)
    return {
        "groups": [{"code": g.code, "name": {"ka": g.name_ka, "en": g.name_en}} for g in groups],
        "events": [
            {
                "code": e.code,
                "group": e.group_code,
                "label": {"ka": e.label_ka, "en": e.label_en},
                "desc": {"ka": e.desc_ka, "en": e.desc_en},
                "channels": e.channels,
                "urgent": e.urgent,
                "amount_based": e.amount_based,
                "rule": rules[e.code] | _major(rules[e.code]["min_amount_minor"]),
                "recipients": {c: counts.get((e.code, c), 0) for c in e.channels},
            }
            for e in await events(s)
        ],
    }


def _major(minor: int | None) -> dict[str, str | None]:
    return {"min_amount": None if minor is None else f"{minor // 100}.{minor % 100:02d}"}


async def save(
    s: AsyncSession,
    event: str,
    who: Principal,
    *,
    enabled: bool,
    channels: list[str],
    min_amount_minor: int | None,
) -> dict[str, Any]:
    definition = await s.get(NotificationEvent, event)
    if definition is None:
        raise AppError(404, "unknown_event", "no such event")
    if not set(channels) <= set(definition.channels):
        raise AppError(422, "channel_not_allowed", "this event cannot use that channel")
    if min_amount_minor is not None and (not definition.amount_based or min_amount_minor < 0):
        raise AppError(422, "min_amount_not_allowed", "this event has no amount")
    before = (await effective(s))[event]
    if _weaker(before, enabled, channels, min_amount_minor):
        ensure_step_up(who)
    rule = await s.get(NotificationRule, (tenancy.require(), event))
    if rule is None:
        rule = NotificationRule(event=event)
        s.add(rule)
    rule.enabled, rule.channels, rule.min_amount_minor = enabled, sorted(set(channels)), min_amount_minor
    rule.updated_by, rule.updated_at = who.user_id, clock.now()
    await chain.append(
        s,
        "human",
        "notify.rule_changed",
        {
            "event": event,
            "enabled": enabled,
            "channels": rule.channels,
            "min": min_amount_minor,
            "by": who.user_id,
        },
    )
    return (await effective(s))[event]


def _weaker(before: dict[str, Any], enabled: bool, channels: list[str], minimum: int | None) -> bool:
    if before["enabled"] and not enabled:
        return True
    if set(before["channels"]) - set(channels):
        return True
    return (minimum or 0) > (before["min_amount_minor"] or 0)


async def include_channel(s: AsyncSession, event: str, channel: str, who: Principal) -> None:
    """Adding a recipient for a channel turns that channel on for the event (stronger, so no step-up)."""
    now = (await effective(s)).get(event)
    if now is None or (now["enabled"] and channel in now["channels"]):
        return
    await save(
        s,
        event,
        who,
        enabled=True,
        channels=[*now["channels"], channel],
        min_amount_minor=now["min_amount_minor"],
    )


def legacy_events(rules: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    """The old screen's shape: event → channels incl. "web" when on, [] when off."""
    return {code: (["web", *r["channels"]] if r["enabled"] else []) for code, r in rules.items()}
