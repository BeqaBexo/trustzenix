"""AI-agent settings (ADR-0023 item 6): which sources a company lets the agent search, and the agent's
settings as a dictionary of keys with company values (key → value, versioned, audited), read on each run.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane.audit import chain
from control_plane.journal.models import AgentAdapter, AgentSettingDef, CompanyAdapter, CompanyAgentValue
from control_plane.models import Tenant


@dataclass
class AgentSettingsError(Exception):
    errors: list[dict[str, str | None]]


async def adapters(s: AsyncSession, profile_code: str) -> list[dict[str, Any]]:
    rows = (
        await s.exec(
            select(AgentAdapter).where(AgentAdapter.profile_code == profile_code, AgentAdapter.active)
        )
    ).all()
    from control_plane.sources import service as sources  # one rule for "on" (ADR-0025, ADR-0028)

    own = {c.adapter_code: c for c in (await s.exec(select(CompanyAdapter))).all()}
    return [
        {
            "code": a.code,
            "name": {"ka": a.name_ka, "en": a.name_en},
            "kind": a.kind,
            "base_url": a.base_url,
            "auth": a.auth,
            "enabled": sources.switched_on(a, own.get(a.code)),
        }
        for a in rows
    ]


async def enabled_sources(s: AsyncSession, profile_code: str) -> set[str]:
    return {a["code"] for a in await adapters(s, profile_code) if a["enabled"]}


async def set_adapter(s: AsyncSession, tenant: Tenant, code: str, enabled: bool, user_id: str | None) -> None:
    adapter = await s.get(AgentAdapter, code)
    if adapter is None or adapter.profile_code != tenant.profile_code:
        raise AgentSettingsError([{"field": code, "code": "unknown_adapter"}])
    row = (await s.exec(select(CompanyAdapter).where(CompanyAdapter.adapter_code == code))).first()
    needs_keys = adapter.provider is not None and not adapter.config_json.get("auto_connect")
    if enabled and needs_keys and (row is None or row.status != "connected"):
        raise AgentSettingsError([{"field": code, "code": "needs_connection"}])
    if row is None:
        s.add(CompanyAdapter(tenant_id=tenant.id, adapter_code=code, enabled=enabled))
    else:
        row.enabled = enabled
    await chain.append(
        s, "human", "agent.adapter_changed", {"adapter": code, "enabled": enabled, "by": user_id}
    )


async def values(s: AsyncSession) -> tuple[int, dict[str, Any], list[AgentSettingDef]]:
    defs = list(
        (
            await s.exec(
                select(AgentSettingDef).order_by(col(AgentSettingDef.section), col(AgentSettingDef.sort))
            )
        ).all()
    )
    rows = (await s.exec(select(CompanyAgentValue).order_by(col(CompanyAgentValue.version)))).all()
    own = {r.setting_key: r.value for r in rows}
    version = max((r.version for r in rows), default=1)
    return version, {d.key: own.get(d.key, d.default_value) for d in defs}, defs


async def value(s: AsyncSession, key: str, default: Any) -> Any:
    _v, current, _d = await values(s)
    return current.get(key, default)


def _check(d: AgentSettingDef, v: Any) -> str | None:
    t = d.value_type
    if t == "bool":
        return None if isinstance(v, bool) else "bad_bool"
    if t == "label":
        return None if v in (d.options or []) else "unknown_option"
    try:
        n = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return "not_a_number"
    if t == "int" and n != n.to_integral_value():
        return "not_a_number"
    if d.min_value is not None and n < Decimal(d.min_value):
        return "greater_than_equal"
    if d.max_value is not None and n > Decimal(d.max_value):
        return "less_than_equal"
    return None


async def save(s: AsyncSession, tenant: Tenant, changes: dict[str, Any], user_id: str | None) -> int:
    version, current, defs = await values(s)
    by_key = {d.key: d for d in defs}
    errors: list[dict[str, str | None]] = []
    for key, v in changes.items():
        d = by_key.get(key)
        if d is None or d.is_locked:
            errors.append({"field": key, "code": "not_editable"})
        elif reason := _check(d, v):
            errors.append({"field": key, "code": reason})
    after = current | {k: v for k, v in changes.items() if k in by_key}
    for group in {d.sum_group for d in defs if d.sum_group}:
        total = sum(Decimal(str(after[d.key])) for d in defs if d.sum_group == group)
        if total != 100:
            errors.append({"field": None, "code": "weights_not_100"})
    if errors:
        raise AgentSettingsError(errors)
    changed = {k: {"from": current.get(k), "to": v} for k, v in changes.items() if current.get(k) != v}
    if not changed:
        return version
    for key, diff in changed.items():
        s.add(
            CompanyAgentValue(
                tenant_id=tenant.id,
                setting_key=key,
                value=diff["to"],
                version=version + 1,
                created_by=user_id,
            )
        )
    await chain.append(
        s, "human", "agent.settings_changed", {"version": version + 1, "by": user_id, "diff": changed}
    )
    return version + 1


def view(version: int, current: dict[str, Any], defs: list[AgentSettingDef]) -> dict[str, Any]:
    return {
        "version": version,
        "fields": [
            {
                "key": d.key,
                "section": d.section,
                "type": d.value_type,
                "unit": d.unit,
                "options": d.options,
                "primary": True,
                "editable": not d.is_locked,
                "locked": d.is_locked,
                "value": current.get(d.key),
                "label": {"ka": d.label_ka, "en": d.label_en},
                "hint": {"ka": d.hint_ka, "en": d.hint_en},
                "sum_group": d.sum_group,
            }
            for d in defs
        ],
    }
