"""Reads a screen's content from the database. Read only; the values are data an admin changes in SQL."""

from __future__ import annotations

from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane.content.models import (
    ContentText,
    JournalGroup,
    PipelineStage,
    RequestStatusView,
    SettingsSection,
)
from control_plane.models import PlatformSetting


async def texts(s: AsyncSession, screen: str) -> dict[str, dict[str, str]]:
    rows = (await s.exec(select(ContentText).where(ContentText.screen == screen))).all()
    return {r.key: {"ka": r.ka, "en": r.en} for r in rows}


async def settings(s: AsyncSession, prefix: str) -> dict[str, int]:
    """Integer settings under `prefix.`, keyed without it; a value that is not a number is left out."""
    rows = (
        await s.exec(select(PlatformSetting).where(col(PlatformSetting.key).startswith(prefix + ".")))
    ).all()
    out: dict[str, int] = {}
    for r in rows:
        try:
            out[r.key.removeprefix(prefix + ".")] = int(r.value)
        except ValueError:
            continue
    return out


async def lists(s: AsyncSession, prefix: str) -> dict[str, list[str]]:
    """Comma-list settings under `prefix.` (which tabs, filters or rows a screen shows), keyed without it."""
    rows = (
        await s.exec(select(PlatformSetting).where(col(PlatformSetting.key).startswith(prefix + ".")))
    ).all()
    return {
        r.key.removeprefix(prefix + "."): [v.strip() for v in r.value.split(",") if v.strip()]
        for r in rows
        if "," in r.value or not r.value.strip().isdigit()
    }


async def pipeline(s: AsyncSession) -> list[dict[str, Any]]:
    rows = (await s.exec(select(PipelineStage).order_by(col(PipelineStage.sort)))).all()
    return [
        {
            "code": r.code,
            "icon": r.icon,
            "actor": r.actor,
            "name": {"ka": r.name_ka, "en": r.name_en},
            "desc": {"ka": r.desc_ka, "en": r.desc_en},
            "active_on": r.active_on,
            "blocked_by": r.blocked_by,
            "optional": r.optional,
        }
        for r in rows
    ]


def _bi(row: Any, field: str) -> dict[str, str]:
    return {"ka": getattr(row, f"{field}_ka"), "en": getattr(row, f"{field}_en")}


async def statuses(s: AsyncSession) -> list[dict[str, Any]]:
    rows = (await s.exec(select(RequestStatusView).order_by(col(RequestStatusView.sort)))).all()
    return [
        {"code": r.code, "tone": r.tone, "live": r.live, "name": _bi(r, "name"), "hint": _bi(r, "hint")}
        for r in rows
    ]


async def groups(s: AsyncSession) -> list[dict[str, Any]]:
    rows = (await s.exec(select(JournalGroup).order_by(col(JournalGroup.sort)))).all()
    return [{"code": r.code, "tone": r.tone, "name": _bi(r, "name"), "statuses": r.statuses} for r in rows]


async def sections(s: AsyncSession) -> list[dict[str, Any]]:
    rows = (await s.exec(select(SettingsSection).order_by(col(SettingsSection.sort)))).all()
    return [
        {
            "code": r.code,
            "part": r.part,
            "icon": r.icon,
            "path": r.path,
            "name": _bi(r, "name"),
            "desc": _bi(r, "desc"),
        }
        for r in rows
    ]
