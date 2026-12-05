"""Notifier (spec §13.3): web is always on; SMS and Telegram only when system config, plan and user prefs
all allow it. Telegram messages are queued in the outbox (ADR-0012) and sent by a worker, never inline.

SMS never carries card numbers, IBANs or personal data. Providers: console (dev) — smsoffice/smsto are
interface-ready and fall back to console until keys are configured.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from functools import cache
from pathlib import Path
from typing import Any

from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, tenancy
from control_plane.config import Settings
from control_plane.models import Notification, NotificationPrefs, Plan, Tenant

log = logging.getLogger("notify")
ALWAYS_IN_QUIET_HOURS = {"attack_blocked", "kill_switch"}
SMS_PER_HOUR, SMS_PER_DAY = 10, 50
DEFAULT_EVENTS = {
    "approval_needed": ["web", "sms"],
    "payment_captured": ["web"],
    "payment_failed": ["web", "sms"],
    "attack_blocked": ["web", "sms"],
    "delivery_partial": ["web"],
    "budget_80_percent": ["web", "sms"],
    "kill_switch": ["web", "sms"],
}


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
        since = clock.now() - timedelta(hours=1)
        sent = (
            await s.exec(
                select(func.count())
                .select_from(Notification)
                .where(Notification.channel == "sms", col(Notification.created_at) >= since)
            )
        ).one()
        return sent < SMS_PER_HOUR

    async def _sms_allowed(self, s: AsyncSession, event: str, prefs: NotificationPrefs | None) -> bool:
        if not prefs or "sms" not in prefs.events_json.get(event, []):
            return False
        if event not in ALWAYS_IN_QUIET_HOURS and _in_quiet_hours(prefs.quiet_hours_json):
            return False
        return await self._sms_channel_ok(s, prefs)

    def _send_sms(self, s: AsyncSession, event: str, phone: str, text: str) -> None:
        log.info("[SMS console → %s] %s", mask_phone(phone), text[:300])
        s.add(
            Notification(
                event=event,
                channel="sms",
                status="sent",
                destination_masked=mask_phone(phone),
                provider_msg_id=f"console-{clock.now().timestamp():.0f}",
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

    async def _telegram_allowed(self, s: AsyncSession, event: str, prefs: NotificationPrefs | None) -> bool:
        if not (self.telegram_configured() and prefs and "telegram" in prefs.events_json.get(event, [])):
            return False
        return await self._plan_allows(s, "telegram")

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
        self, s: AsyncSession, event: str, text: str, *, telegram: dict[str, Any] | None = None
    ) -> list[str]:
        """Record a web notification and, if allowed, an SMS and a queued Telegram message.

        `telegram` overrides the Telegram payload (an approval card with buttons); default = the same text.
        Returns the channels used.
        """
        s.add(Notification(event=event, channel="web", status="delivered"))
        channels = ["web"]
        prefs = await s.get(NotificationPrefs, tenancy.require())
        if await self._sms_allowed(s, event, prefs):
            assert prefs is not None
            assert prefs.phone
            self._send_sms(s, event, prefs.phone, text)
            channels.append("sms")
        if await self._telegram_allowed(s, event, prefs):
            assert prefs is not None
            quiet = event not in ALWAYS_IN_QUIET_HOURS and _in_quiet_hours(prefs.quiet_hours_json)
            self._queue_telegram(s, event, (telegram or {"text": text}) | {"silent": quiet})
            channels.append("telegram")
        return channels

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
