"""Platform tables (no RLS, the app role only reads): content an admin edits in the DB (migration 0032)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Column
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class ContentText(SQLModel, table=True):
    """One text of a screen in both languages; placeholders are {name}."""

    __tablename__ = "content_texts"
    key: str = Field(primary_key=True)
    screen: str = Field(index=True)
    ka: str
    en: str


class PipelineStage(SQLModel, table=True):
    """A step of the trust pipeline: who acts, what it guarantees, and which Guard outcome lights it."""

    __tablename__ = "pipeline_stages"
    code: str = Field(primary_key=True)
    sort: int
    icon: str
    actor: str  # human | ai | guard | rail
    name_ka: str
    name_en: str
    desc_ka: str
    desc_en: str
    active_on: list[Any] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False)
    )  # Guard statuses
    blocked_by: list[Any] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False)
    )  # 313 reasons
    optional: bool = False  # passed by without a stop when the purchase is within the limits


class RequestStatusView(SQLModel, table=True):
    """How a journal request status reads to a person: its name, tone and what happens now."""

    __tablename__ = "request_status_views"
    code: str = Field(primary_key=True)  # Journal status, e.g. SEARCHING
    sort: int
    tone: str  # muted | gold | info | ok | closed
    live: bool = False  # the agent is working on it now (a pulsing dot)
    name_ka: str
    name_en: str
    hint_ka: str
    hint_en: str


class JournalGroup(SQLModel, table=True):
    """A filter chip of the journal list and the statuses it holds; an empty list = every request."""

    __tablename__ = "journal_groups"
    code: str = Field(primary_key=True)
    sort: int
    tone: str | None = None
    name_ka: str
    name_en: str
    statuses: list[Any] = Field(default_factory=list, sa_column=Column(JSONB, nullable=False))


class SettingsSection(SQLModel, table=True):
    """A part of the settings hub (ADR-0027): its place in the side menu, icon, path and what it is for."""

    __tablename__ = "settings_sections"
    code: str = Field(primary_key=True)  # also the path under /settings ("" for the overview)
    sort: int
    part: str  # the menu heading it sits under: company | notify
    icon: str
    path: str
    name_ka: str
    name_en: str
    desc_ka: str
    desc_en: str
