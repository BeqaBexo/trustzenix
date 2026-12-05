"""Who hears about a payment (ADR-0024): the company's recipients per event (SMS / e-mail, ADR-0023 item
7) and, for a 110, the person who started it, by e-mail with a link into the app.
Texts are data (content_texts, screen `notify`)."""

from __future__ import annotations

import logging

from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock
from control_plane.guard.models import PaymentTransaction
from control_plane.journal.models import Request
from control_plane.models import Notification, Tenant, User
from control_plane.money import fmt_gel
from control_plane.notify import templates

log = logging.getLogger("guard.notices")


async def _values(s: AsyncSession, tx: PaymentTransaction) -> dict[str, str]:
    from control_plane.context import get_context

    req = await s.get(Request, tx.request_id)
    tenant = await s.get(Tenant, tx.tenant_id)
    base = get_context().settings.public_base_url.rstrip("/")
    return {
        "number": req.number if req else "",
        "title": tx.title,
        "amount": fmt_gel(tx.amount_minor),
        "link": f"{base}/c/{tenant.slug if tenant else ''}/transactions/{tx.id}",
        "reason": await templates.reason(s, tx.reason),
    }


async def _send(s: AsyncSession, event: str, tx: PaymentTransaction, **extra: str) -> str | None:
    from control_plane.context import get_context
    from control_plane.notify.notifier import Notifier

    try:
        values = await _values(s, tx) | extra
        text = (await templates.message(s, event, "{number}: {title} — {amount}")).format(**values)
        await Notifier(get_context().settings).notify(s, event, text, amount_minor=tx.amount_minor)
    except RuntimeError:  # no application context (unit tests of the Guard alone)
        log.debug("no context for notifications")
        return None
    return text


async def needs_approval(s: AsyncSession, tx: PaymentTransaction, minutes: int) -> None:
    text = await _send(s, "approval_needed", tx, minutes=str(minutes))
    user = await s.get(User, tx.created_by) if tx.created_by else None
    if text and user is not None:  # the person who asked hears it even without being a listed recipient
        s.add(
            Notification(
                event="approval_needed",
                channel="email",
                status="queued",
                destination_masked=user.email,
                payload_json={"to": user.email, "text": text},
                next_attempt_at=clock.now(),
            )
        )


async def paid(s: AsyncSession, tx: PaymentTransaction) -> None:
    await _send(s, "payment_captured", tx)


async def cancelled(s: AsyncSession, tx: PaymentTransaction) -> None:
    await _send(s, "payment_failed", tx)


async def released(s: AsyncSession, tx: PaymentTransaction) -> None:
    await _send(s, "payment_released", tx)


async def refunded(s: AsyncSession, tx: PaymentTransaction) -> None:
    await _send(s, "payment_refunded", tx)


async def budget(s: AsyncSession, tx: PaymentTransaction) -> None:
    """The purchase that pushes a 24-hour limit past its alert share (a DB setting, 80 by default) sends
    `budget_80_percent` once — the next purchases are already past it and stay silent."""
    from control_plane.content.models import ContentText
    from control_plane.guard.usage import usage
    from control_plane.models import IndustryProfile, PlatformSetting

    tenant = await s.get(Tenant, tx.tenant_id)
    if tenant is None:
        return
    await s.flush()
    row = await s.get(PlatformSetting, "notify.budget_alert_pct")
    pct = int(row.value) if row and row.value.isdigit() else 80
    used = await usage(s, tenant, clock.now())
    scopes = [("global", used["global"])] + [(i["code"], i) for i in used["industries"]]
    for code, scope in scopes:
        now_used, cap = int(scope["used_minor"]), int(scope["limit_minor"])
        if cap <= 0 or now_used * 100 < cap * pct or (now_used - tx.amount_minor) * 100 >= cap * pct:
            continue
        label = await s.get(ContentText, "nt.scope.global") if code == "global" else None
        profile = None if code == "global" else await s.get(IndustryProfile, code)
        name = label.ka if label else profile.name_ka if profile else code
        await _send(
            s, "budget_80_percent", tx, scope=name, percent=str(now_used * 100 // cap),
            used=fmt_gel(now_used), limit=fmt_gel(cap),
        )  # fmt: skip
