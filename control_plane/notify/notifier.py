"""Notifier (spec §13.3): web is always on; SMS, e-mail and Telegram only when system config, plan and the
company's rule for the event all allow it (migration 0034: on/off, channels, minimum amount; the event's
`urgent` flag lets it through quiet hours). The decision is the pure `channels_for`; limits are data.
Telegram and e-mail are queued in the outbox (ADR-0012) and sent by a worker, never inline.

SMS never carries card numbers, IBANs or personal data. Providers: console (dev) — smsoffice/smsto are
interface-ready and fall back to console until keys are configured.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from functools import cache
from pathlib import Path
from typing import Any

from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, tenancy
from control_plane.config import Settings
from control_plane.models import (
    Notification,
    NotificationEvent,
    NotificationPrefs,
    NotificationRecipient,
    NotificationRule,
    Plan,
    PlatformSetting,
    Tenant,
)

log = logging.getLogger("notify")
LINK = re.compile(r"https?://\S+")
DEFAULT_EVENTS = {  # the first notification_prefs of a seeded company; the rules (migration 0034) decide
    "approval_needed": ["web", "sms"],
    "payment_captured": ["web"],
    "payment_failed": ["web", "sms"],
    "attack_blocked": ["web", "sms"],
    "delivery_partial": ["web"],
    "budget_80_percent": ["web", "sms"],
    "kill_switch": ["web", "sms"],
}


def channels_for(
    event: NotificationEvent | None, rule: NotificationRule | None, amount_minor: int | None, quiet: bool
) -> set[str]:
    """Which outside channels an event may use now. Unknown event or a rule turned off → none (web only);
    no rule yet → the event's defaults; below the company's minimum amount → none; in quiet hours SMS waits
    unless the event is urgent (e-mail and a silent Telegram still go)."""
    if event is None:
        return set()
    enabled = rule.enabled if rule else True
    chosen = set(rule.channels if rule else event.default_channels) & set(event.channels)
    if not enabled:
        return set()
    minimum = rule.min_amount_minor if rule else None
    if event.amount_based and minimum and amount_minor is not None and amount_minor < minimum:
        return set()
    if quiet and not event.urgent:
        chosen.discard("sms")
    return chosen


def preview(text: str) -> str:
    """What the log shows of a message: links hidden (an approval link must not be reusable from the log)."""
    return LINK.sub("[link]", text)[:300]


async def _number(s: AsyncSession, key: str, default: int) -> int:
    row = await s.get(PlatformSetting, key)
    try:
        return int(row.value) if row and row.value.strip() else default
    except ValueError:
        return default


def mask_phone(phone: str) -> str:
    return phone[:6] + "••••" + phone[-2:] if len(phone) > 8 else "••••"


class Notifier:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def _sms_channel_ok(self, s: AsyncSession, prefs: NotificationPrefs | None) -> bool:
        """System config, verified phone, plan entitlement and the hourly rate limit."""
        if not (self.settings.sms_enabled and prefs and prefs.phone and prefs.phone_verified):
            return False
        if not await self._plan_allows(s, "sms"):
            return False
        return await self._sms_budget_left(s)

    async def _sms_budget_left(self, s: AsyncSession) -> bool:
        """The company's SMS per hour and per day (platform_settings notify.sms_per_hour / sms_per_day)."""
        now = clock.now()
        for key, hours in (("notify.sms_per_hour", 1), ("notify.sms_per_day", 24)):
            sent = (
                await s.exec(
                    select(func.count())
                    .select_from(Notification)
                    .where(
                        Notification.channel == "sms",
                        col(Notification.created_at) >= now - timedelta(hours=hours),
                    )
                )
            ).one()
            if sent >= await _number(s, key, 0):  # a missing limit sends nothing (fail closed)
                return False
        return True

    def _send_sms(self, s: AsyncSession, event: str, phone: str, text: str) -> None:
        log.info("[SMS console → %s] %s", mask_phone(phone), text[:300])
        s.add(
            Notification(
                event=event,
                channel="sms",
                status="sent",
                destination_masked=mask_phone(phone),
                provider_msg_id=f"console-{clock.now().timestamp():.0f}",
                payload_json={"preview": preview(text)},
            )
        )

    def telegram_configured(self) -> bool:
        return bool(
            self.settings.telegram_bot_token.get_secret_value() and self.settings.telegram_owner_chat_id
        )

    async def _plan_allows(self, s: AsyncSession, channel: str) -> bool:
        tenant = await s.get(Tenant, tenancy.require())
        plan = await s.get(Plan, tenant.plan_id) if tenant else None
        return bool(plan and channel in plan.limits_json.get("approval_channels", []))

    async def _telegram_allowed(self, s: AsyncSession) -> bool:
        return self.telegram_configured() and await self._plan_allows(s, "telegram")

    def _queue_telegram(self, s: AsyncSession, event: str, payload: dict[str, Any]) -> None:
        s.add(
            Notification(
                event=event,
                channel="telegram",
                status="queued",
                destination_masked=mask_chat(self.settings.telegram_owner_chat_id),
                payload_json=payload,
                approval_id=payload.get("approval_id"),
                next_attempt_at=clock.now(),
            )
        )

    async def notify(
        self,
        s: AsyncSession,
        event: str,
        text: str,
        *,
        telegram: dict[str, Any] | None = None,
        amount_minor: int | None = None,
    ) -> list[str]:
        """Record the web notification and send what the company's rule for the event allows: the company's
        own verified number, the listed recipients (SMS and e-mail; e-mail is queued and sent after the
        transaction) and Telegram (queued). `telegram` overrides the Telegram payload (an approval card with
        buttons). `amount_minor` lets a minimum-amount rule apply. Returns the channels used."""
        s.add(
            Notification(
                event=event, channel="web", status="delivered", payload_json={"preview": preview(text)}
            )
        )
        tenant_id = tenancy.require()
        prefs = await s.get(NotificationPrefs, tenant_id)
        quiet = bool(prefs and _in_quiet_hours(prefs.quiet_hours_json))
        definition = await s.get(NotificationEvent, event)
        allowed = channels_for(
            definition, await s.get(NotificationRule, (tenant_id, event)), amount_minor, quiet
        )
        used = ["web"]
        if "sms" in allowed and await self._sms_channel_ok(s, prefs):
            assert prefs is not None
            assert prefs.phone
            self._send_sms(s, event, prefs.phone, text)
            used.append("sms")
        used += await self._recipients(s, event, text, allowed)
        if "telegram" in allowed and await self._telegram_allowed(s):
            self._queue_telegram(s, event, (telegram or {"text": text}) | {"silent": quiet})
            used.append("telegram")
        return sorted(set(used), key=used.index)

    async def _recipients(self, s: AsyncSession, event: str, text: str, allowed: set[str]) -> list[str]:
        """The company's own recipients of this event (ADR-0023 item 7), on the channels the rule allows: SMS
        within the same plan and rate limits as the main number, e-mail queued for the worker."""
        rows = (
            await s.exec(
                select(NotificationRecipient).where(
                    NotificationRecipient.event == event, NotificationRecipient.active
                )
            )
        ).all()
        used: list[str] = []
        for r in rows:
            if r.channel not in allowed:
                continue
            if r.channel == "sms":
                if (
                    self.settings.sms_enabled
                    and await self._plan_allows(s, "sms")
                    and await self._sms_budget_left(s)
                ):
                    self._send_sms(s, event, r.address, text)
                    used.append("sms")
            elif r.channel == "email":
                s.add(
                    Notification(
                        event=event,
                        channel="email",
                        status="queued",
                        destination_masked=r.address,
                        payload_json={"to": r.address, "text": text, "preview": preview(text)},
                        next_attempt_at=clock.now(),
                    )
                )
                used.append("email")
        return sorted(set(used))

    async def _recipient_sms_ok(self, s: AsyncSession) -> bool:
        return (
            self.settings.sms_enabled and await self._plan_allows(s, "sms") and await self._sms_budget_left(s)
        )

    async def send_otp(self, s: AsyncSession, code: str) -> bool:
        """Step-up OTP (§13.3): a separate SMS to the verified number, outside event prefs and quiet hours.

        Returns False when SMS is unavailable; the approval then stays locked (fail closed) until it expires.
        """
        prefs = await s.get(NotificationPrefs, tenancy.require())
        if not await self._sms_channel_ok(s, prefs):
            return False
        assert prefs is not None
        assert prefs.phone
        self._send_sms(s, "approval_otp", prefs.phone, f"[TrustZenix] approval code: {code} · 5 min")
        return True


def mask_chat(chat_id: str) -> str:
    return "tg:••••" + chat_id[-3:] if len(chat_id) > 3 else "tg:••••"


@cache
def _texts() -> dict[str, dict[str, str]]:
    return json.loads((Path(__file__).with_name("telegram_texts.json")).read_text(encoding="utf-8"))


def tg_text(lang: str, key: str, **values: object) -> str:
    """Telegram strings are data (ka + en), like the web locales."""
    table = _texts().get(lang) or _texts()["en"]
    return table[key].format(**values)


def _in_quiet_hours(quiet: dict) -> bool:
    if not quiet:
        return False
    now = clock.local(clock.now()).strftime("%H:%M")
    start, end = quiet.get("from", "22:00"), quiet.get("to", "08:00")
    return (start <= now or now < end) if start > end else (start <= now < end)
