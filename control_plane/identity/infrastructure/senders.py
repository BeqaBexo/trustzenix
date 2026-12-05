"""Mail and SMS senders (ADR-0021 §7). Console in development; SMTP when configured.

Called only after the transaction committed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import smtplib
import ssl
from email.message import EmailMessage
from functools import cache
from pathlib import Path

from control_plane.config import Settings
from control_plane.identity.domain import mask_phone
from control_plane.identity.ports import Message, Outbox

log = logging.getLogger("identity.mail")
RESERVED_DOMAIN = ".invalid"  # demo accounts: nothing is ever delivered


@cache
def _texts() -> dict[str, dict[str, list[str]]]:
    return json.loads(Path(__file__).with_name("messages.json").read_text(encoding="utf-8"))


def render(message: Message) -> tuple[str, str]:
    entry = _texts()[message.template]
    subject, body = entry.get(message.lang) or entry["en"]
    return subject, body.format(**message.values)


def _mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:1]}•••@{domain}" if domain else "•••"


class ConsoleSender:
    """Development: the message goes to the log (the code shows there, as in a mail client)."""

    async def send(self, message: Message) -> None:
        subject, body = render(message)
        to = _mask_email(message.to) if message.channel == "email" else mask_phone(message.to)
        log.info("[%s console → %s] %s %s", message.channel, to, subject, body)


MAILPIT_PORT = 1025  # the compose test mailbox's fixed SMTP port (SMTP_PORT is for a real provider)
LOCAL_MAILBOXES = frozenset(
    {"mailpit", "localhost", "127.0.0.1"}
)  # test mailboxes: plain SMTP inside the host


class SmtpSender:
    """Any SMTP provider, always over STARTTLS; plain SMTP only to a local test mailbox (Mailpit).

    SMS have no gateway yet: they go to the log and, in demo mode with a local mailbox, to that mailbox too,
    so a tester can read the phone code without a real phone.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.console = ConsoleSender()
        self.local = settings.smtp_host in LOCAL_MAILBOXES

    async def send(self, message: Message) -> None:
        subject, body = render(message)
        if message.channel != "email":
            await self.console.send(message)
            if not (self.local and self.settings.demo_mode):
                return
            subject, to = f"SMS → {mask_phone(message.to)}", "sms@phone.test"
        else:
            to = message.to
        mail = EmailMessage()
        mail["From"], mail["To"], mail["Subject"] = self.settings.mail_from, to, subject
        mail.set_content(body)
        await asyncio.to_thread(self._deliver, mail)

    def _deliver(self, mail: EmailMessage) -> None:
        s = self.settings
        port = MAILPIT_PORT if s.smtp_host == "mailpit" else s.smtp_port
        with smtplib.SMTP(s.smtp_host, port, timeout=s.smtp_timeout_s) as smtp:
            if not self.local:
                smtp.starttls(context=ssl.create_default_context())  # verified certificate, or no mail
            if s.smtp_user:
                smtp.login(s.smtp_user, s.smtp_password.get_secret_value())
            smtp.send_message(mail)


def sender(settings: Settings) -> ConsoleSender | SmtpSender:
    return SmtpSender(settings) if settings.smtp_host else ConsoleSender()


async def flush(outbox: Outbox, settings: Settings) -> None:
    """After the transaction committed. A failed delivery is logged, never turned into a lost sign-in."""
    out = sender(settings)
    for message in outbox.messages:
        if message.channel == "email" and message.to.endswith(RESERVED_DOMAIN):
            continue
        try:
            await out.send(message)
        except Exception:
            log.exception("could not send %s %s", message.channel, message.template)
