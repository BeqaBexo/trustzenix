"""Seeds the screen content from content/data/*.json into the database; only what is missing, so an admin's
edits in the database are kept. Migrations 0032 (home), 0033 (journal), 0035 (settings) and 0036
(account) do it on install."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane.content.models import (
    ContentText,
    JournalGroup,
    PipelineStage,
    RequestStatusView,
    SettingsSection,
)
from control_plane.models import PlatformSetting

DATA = Path(__file__).with_name("data")
TABLES: dict[str, tuple[type[SQLModel], str]] = {  # file section → (table, primary key)
    "pipeline": (PipelineStage, "code"),
    "statuses": (RequestStatusView, "code"),
    "groups": (JournalGroup, "code"),
    "sections": (SettingsSection, "code"),
}


def load(screen: str) -> dict[str, Any]:
    return json.loads((DATA / f"{screen}.json").read_text(encoding="utf-8"))


def screens() -> list[str]:
    return sorted(p.stem for p in DATA.glob("*.json"))


async def shared(s: AsyncSession) -> None:
    for screen in screens():
        await _screen(s, load(screen))


async def _screen(s: AsyncSession, data: dict[str, Any]) -> None:
    for t in data["texts"]:
        if await s.get(ContentText, t["key"]) is None:
            s.add(ContentText(screen=data["screen"], **t))
    for section, (table, key) in TABLES.items():
        for row in data.get(section, []):
            if await s.get(table, row[key]) is None:
                s.add(table(**row))
    for key, value, note in data["settings"]:
        if await s.get(PlatformSetting, key) is None:
            s.add(PlatformSetting(key=key, value=value, note=note))
