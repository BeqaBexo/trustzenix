"""SMS / e-mail / Telegram message texts and the 313 reasons they name — all data (ADR-0028 amendment).

- Platform default: `content_texts` rows of screen `notify` (`nt.msg.<code>`, `nt.reason.<code>`,
  one per notification event, the code is the event's code); an admin changes them in the database.
- A company's own wording: `notification_templates` (RLS), edited in Settings → Notifications → Templates.

A company's text is checked before it is saved (`check`): only the placeholders its default has, `{link}`
kept wherever the default has it (the approval link is how a person answers), no link or web address typed
in (an SMS that looks like ours must never send people elsewhere), a length cap from the database. A missing
row never blocks a notification: the message falls back to its bare facts.
"""

from __future__ import annotations

import re
import string
from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, tenancy
from control_plane.audit import chain
from control_plane.content.models import ContentText
from control_plane.errors import AppError
from control_plane.models import NotificationEvent, NotificationTemplate, PlatformSetting
from control_plane.security import Principal, ensure_step_up

LANG = "ka"  # messages go out in Georgian, the companies' language; en is kept for English recipients
MSG, REASON = "nt.msg.", "nt.reason."
KEPT = frozenset({"link"})  # placeholders a company may not drop
LINKISH = re.compile(r"(https?:|www\.|://|\b[a-z0-9-]+\.(ge|com|net|org|io|me|ly)\b)", re.IGNORECASE)
NAME = re.compile(r"^[a-z_]{1,20}$")


class TemplateError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def fields(text: str) -> set[str]:
    """The placeholders of a text; a malformed one, an index, an attribute or a format spec is refused."""
    found: set[str] = set()
    try:
        for _, name, spec, conversion in string.Formatter().parse(text):
            if name is None:
                continue
            if not NAME.fullmatch(name) or spec or conversion:
                raise TemplateError("bad_placeholder")
            found.add(name)
    except ValueError as exc:
        raise TemplateError(getattr(exc, "code", "bad_placeholder")) from exc
    return found


def check(default: str, text: str, max_len: int) -> None:
    """Pure: may `text` replace `default`? Raises TemplateError with the reason's code."""
    text = text.strip()
    if not text:
        raise TemplateError("empty")
    if len(text) > max_len:
        raise TemplateError("too_long")
    if LINKISH.search(text.replace("{link}", "")):
        raise TemplateError("no_links")
    allowed, used = fields(default), fields(text)
    if used - allowed:
        raise TemplateError("unknown_placeholder")
    if (allowed & KEPT) - used:
        raise TemplateError("link_required")


async def _default(s: AsyncSession, code: str) -> ContentText | None:
    return await s.get(ContentText, MSG + code)


async def _own(s: AsyncSession, code: str) -> NotificationTemplate | None:
    tid = tenancy.current()
    return await s.get(NotificationTemplate, (tid, code)) if tid else None


async def message(s: AsyncSession, code: str, fallback: str = "{number}: {title}", lang: str = LANG) -> str:
    """The text to send: the company's own, else the platform default, else the bare facts."""
    row = await _own(s, code) or await _default(s, code)
    return getattr(row, lang) if row is not None else fallback


async def reason(s: AsyncSession, code: str | None, lang: str = LANG) -> str:
    if not code:
        return ""
    row = await s.get(ContentText, REASON + code)
    return getattr(row, lang) if row is not None else code


async def _max_len(s: AsyncSession) -> int:
    row = await s.get(PlatformSetting, "notify.template_max_len")
    return int(row.value) if row and row.value.isdigit() else 480


async def view(s: AsyncSession) -> dict[str, Any]:
    defaults = (await s.exec(select(ContentText).where(col(ContentText.key).startswith(MSG)))).all()
    own = {t.code: t for t in (await s.exec(select(NotificationTemplate))).all()}
    events = {e.code: e for e in (await s.exec(select(NotificationEvent))).all()}
    items = []
    for d in sorted(
        defaults, key=lambda r: (events[k].sort if (k := r.key.removeprefix(MSG)) in events else 99, k)
    ):
        code, event = d.key.removeprefix(MSG), events.get(d.key.removeprefix(MSG))
        mine = own.get(code)
        items.append(
            {
                "code": code,
                "label": {"ka": event.label_ka, "en": event.label_en} if event else {"ka": code, "en": code},
                "group": event.group_code if event else None,
                "default": {"ka": d.ka, "en": d.en},
                "text": {"ka": mine.ka, "en": mine.en} if mine else {"ka": d.ka, "en": d.en},
                "custom": mine is not None,
                "placeholders": sorted(fields(d.ka)),
                "required": sorted(fields(d.ka) & KEPT),
                "updated_at": mine.updated_at if mine else None,
            }
        )
    return {"items": items, "max_len": await _max_len(s)}


async def save(s: AsyncSession, code: str, ka: str, en: str, who: Principal) -> None:
    ensure_step_up(who)  # the words people receive in our name: a second factor
    default = await _default(s, code)
    if default is None:
        raise AppError(404, "unknown_template", "no such message")
    limit = await _max_len(s)
    for lang, text, base in (("ka", ka, default.ka), ("en", en, default.en)):
        try:
            check(base, text, limit)
        except TemplateError as exc:
            raise AppError(422, f"template_{exc.code}", f"{lang}: {exc.code}", field=lang) from exc
    row = await _own(s, code)
    if row is None:
        row = NotificationTemplate(code=code, ka=ka.strip(), en=en.strip())
        s.add(row)
    row.ka, row.en, row.updated_by, row.updated_at = ka.strip(), en.strip(), who.user_id, clock.now()
    await chain.append(s, "human", "notify.template_saved", {"code": code, "by": who.user_id})


async def reset(s: AsyncSession, code: str, who: Principal) -> None:
    ensure_step_up(who)
    row = await _own(s, code)
    if row is not None:
        await s.delete(row)
        await chain.append(s, "human", "notify.template_reset", {"code": code, "by": who.user_id})
