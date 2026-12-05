"""Shared journal data (dictionaries, field definitions, industry field uses) in step with data/seed.json.
Company rows (their own dictionary entries, field configs) are never touched here."""

from __future__ import annotations

import json
from pathlib import Path

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane.journal import data
from control_plane.journal.models import (
    AgentAdapter,
    AgentSettingDef,
    Dictionary,
    FieldDefinition,
    IndustryField,
    SourceOffer,
)
from control_plane.models import PlatformSetting

LINK = ("scope", "step", "required", "min_value", "max_value", "max_length", "default_json", "sort")


async def shared(s: AsyncSession) -> None:
    seed = data.load()
    existing = {
        (d.kind, d.code, d.parent_code)
        for d in (await s.exec(select(Dictionary).where(Dictionary.tenant_id.is_(None)))).all()
    }  # type: ignore[union-attr]
    for kind, rows in seed["dictionaries"].items():
        for i, r in enumerate(rows, start=1):
            if (kind, r["code"], r.get("parent_code")) not in existing:
                s.add(Dictionary(kind=kind, sort=i, **r))
    known = {f.key for f in (await s.exec(select(FieldDefinition))).all()}
    for f in seed["field_definitions"]:
        if f["key"] not in known:
            s.add(FieldDefinition(**f))
    await s.flush()
    uses = {(u.profile_code, u.scope, u.field_key) for u in (await s.exec(select(IndustryField))).all()}
    for profile, rows in seed["industry_fields"].items():
        for u in rows:
            if (profile, u.get("scope", "request"), u["field_key"]) not in uses:
                s.add(
                    IndustryField(
                        profile_code=profile, field_key=u["field_key"], **{k: u[k] for k in LINK if k in u}
                    )
                )
    offers = json.loads((Path(data.__file__).with_name("offers.json")).read_text(encoding="utf-8"))
    shared_rows = select(SourceOffer).where(SourceOffer.tenant_id.is_(None))  # type: ignore[union-attr]
    known_offers = {(o.source, o.external_ref) for o in (await s.exec(shared_rows)).all()}
    for o in offers:
        if (o["source"], o["external_ref"]) not in known_offers:
            s.add(SourceOffer(**{k: v for k, v in o.items() if k != "attrs"}, attrs_json=o["attrs"]))
    for key, value in (
        ("journal.top_n", "5"),
        ("journal.watch_interval_s", "60"),
        ("journal.outbox_interval_s", "2"),
        ("guard.timeout_interval_s", "15"),
        ("guard.release_interval_s", "30"),
        ("guard.max_wait_h", "24"),
        ("payments.test_rec_id", "rec_test_4417"),
        ("payments.flitt_test_rectoken", "flitt_test_rectoken_4417"),
        ("sources.watch_interval_s", "900"),
        ("sources.offer_max_age_s", "300"),
    ):
        if await s.get(PlatformSetting, key) is None:
            s.add(PlatformSetting(key=key, value=value))
    agent = json.loads((Path(data.__file__).with_name("agent.json")).read_text(encoding="utf-8"))
    for a in agent["adapters"]:
        if await s.get(AgentAdapter, a["code"]) is None:
            s.add(
                AgentAdapter(
                    **{k: v for k, v in a.items() if k != "config"}, config_json=a.get("config") or {}
                )
            )
    for d in agent["settings"]:
        if await s.get(AgentSettingDef, d["key"]) is None:
            bounds = {k: (str(d[k]) if d[k] is not None else None) for k in ("min_value", "max_value")}
            s.add(AgentSettingDef(**(d | bounds)))
    from control_plane import notify
    from control_plane.models import NotificationEvent, NotificationGroup

    notices = json.loads((Path(notify.__file__).with_name("events.json")).read_text(encoding="utf-8"))
    for g in notices["groups"]:
        if await s.get(NotificationGroup, g["code"]) is None:
            s.add(NotificationGroup(**g))
    for e in notices["events"]:
        if await s.get(NotificationEvent, e["code"]) is None:
            s.add(NotificationEvent(**e))
    for key, value, note in notices["settings"]:
        if await s.get(PlatformSetting, key) is None:
            s.add(PlatformSetting(key=key, value=value, note=note))
    if await s.get(PlatformSetting, "journal.number_prefix") is None:
        s.add(
            PlatformSetting(
                key="journal.number_prefix", value="A", note="Prefix of journal request numbers (A-112)."
            )
        )
    await s.flush()
