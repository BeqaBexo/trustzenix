"""E-mail notifications to a company's recipients (ADR-0023 item 7): queued in the event's transaction, sent
here afterwards, never inside a transaction, by the sender sign-in mail uses (SMTP or the test mailbox)."""

from __future__ import annotations

import asyncio
import logging

from sqlmodel import col, select

from control_plane import clock, db, jobs
from control_plane.config import Settings
from control_plane.identity.infrastructure import senders
from control_plane.identity.ports import Message
from control_plane.models import Notification

log = logging.getLogger("notify.email")
BATCH = 20


async def send_queued(settings: Settings) -> int:
    """Claim this company's queued e-mails, send them, record the outcome."""
    async with db.session_scope() as s:
        rows = (
            await s.exec(
                select(Notification)
                .where(Notification.channel == "email", Notification.status == "queued")
                .order_by(col(Notification.id))
                .limit(BATCH)
                .with_for_update(skip_locked=True)
            )
        ).all()
        work = [
            (r.id, (r.payload_json or {}).get("to", ""), (r.payload_json or {}).get("text", "")) for r in rows
        ]
        for r in rows:
            r.status = "sending"
    out = senders.sender(settings)
    results: dict[int, str] = {}
    for nid, to, text in work:  # the network, outside any transaction
        try:
            await out.send(Message("email", to, "notice", "ka", {"text": text}))
            results[nid] = "sent"
        except Exception:
            log.exception("e-mail notification %s failed", nid)
            results[nid] = "failed"
    if results:
        async with db.session_scope() as s:
            for nid, status in results.items():
                row = await s.get(Notification, nid)
                if row:
                    row.status = status
                    row.attempts += 1
                    row.next_attempt_at = clock.now()
    return len(results)


async def run_forever(settings: Settings) -> None:
    while True:
        try:
            await jobs.each_tenant(lambda: send_queued(settings), "e-mail notifications")
        except Exception:
            log.exception("e-mail notification round failed")
        await asyncio.sleep(10)
