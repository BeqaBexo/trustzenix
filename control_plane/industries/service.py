"""Application layer for a company's industry parameters (key/value, migration 0021).

The industry type's dictionary (`industry_parameters`) says which parameters exist; a company's values are
key → value rows (`industry_parameter_values`), append-only, one version per save. The plugin settings are the
type's defaults with the company's values written in by path, and the plugin validates them before any save.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane.audit import chain
from control_plane.industries import paths, registry
from control_plane.models import IndustryParameter, IndustryParameterValue, IndustryProfile, Tenant

DEFAULT_VERSION = 1  # the industry's ready-made defaults; the first save becomes version 2


@dataclass
class SettingsError(Exception):
    """Refused changes: field-level problems (parameter key + code) and form-level ones (field None)."""

    errors: list[dict[str, str | None]]


@dataclass(frozen=True)
class Current:
    version: int
    values: dict[str, Any]  # the company's own values, by parameter key
    settings: dict[str, Any]  # what the plugin runs with


async def dictionary(s: AsyncSession, profile: IndustryProfile) -> list[IndustryParameter]:
    query = select(IndustryParameter).where(IndustryParameter.profile_code == profile.code)
    return list((await s.exec(query.order_by(col(IndustryParameter.sort)))).all())


def assemble(
    profile: IndustryProfile, params: list[IndustryParameter], values: dict[str, Any]
) -> dict[str, Any]:
    settings = dict(profile.default_settings_json)
    for p in params:
        if p.key in values:
            settings = paths.write(settings, p.path, values[p.key])
    return settings


async def current(s: AsyncSession, tenant: Tenant, profile: IndustryProfile) -> Current:
    params = await dictionary(s, profile)
    rows = (
        await s.exec(
            select(IndustryParameterValue)
            .where(
                IndustryParameterValue.tenant_id == tenant.id,
                IndustryParameterValue.profile_code == profile.code,
            )
            .order_by(col(IndustryParameterValue.version))
        )
    ).all()
    values = {r.parameter_key: r.value for r in rows}  # the latest version of each key wins
    version = max((r.version for r in rows), default=DEFAULT_VERSION)
    return Current(version, values, assemble(profile, params, values))


def fields(params: list[IndustryParameter], settings: dict[str, Any]) -> list[dict[str, Any]]:
    """Each parameter with this company's value, as the page and the editor show it."""
    return [
        {
            "key": p.key,
            "type": p.value_type,
            "unit": p.unit,
            "options": p.options,
            "primary": p.section == "main",
            "editable": p.is_editable and not p.is_locked,
            "locked": p.is_locked,
            "value": paths.read(settings, p.path),
        }
        for p in params
    ]


def _code(err: dict[str, Any]) -> str:
    msg = str(err.get("msg", ""))
    if err.get("type") == "value_error" and msg.startswith("Value error, "):
        return msg.removeprefix("Value error, ")
    return str(err.get("type", "invalid"))


def _field_of(params: list[IndustryParameter], loc: tuple[Any, ...]) -> str | None:
    if not loc:
        return None
    head = str(loc[0])
    return next((p.key for p in params if p.path.split("[")[0].split(".")[0] == head), None)


def validate(profile: IndustryProfile, params: list[IndustryParameter], settings: dict[str, Any]) -> None:
    try:
        registry.profile(profile.code).settings_schema.model_validate(settings)
    except ValidationError as exc:
        raise SettingsError(
            [{"field": _field_of(params, e["loc"]), "code": _code(e)} for e in exc.errors()]
        ) from exc


async def save(
    s: AsyncSession, tenant: Tenant, profile: IndustryProfile, changes: dict[str, Any], user_id: str | None
) -> Current:
    """Writes the changed keys as version n+1 with an audit entry, in the caller's transaction."""
    params = await dictionary(s, profile)
    by_key = {p.key: p for p in params}
    now = await current(s, tenant, profile)
    errors: list[dict[str, str | None]] = []
    settings = now.settings
    for key, value in changes.items():
        p = by_key.get(key)
        if p is None or not p.is_editable or p.is_locked:
            errors.append({"field": key, "code": "not_editable"})
            continue
        try:
            settings = paths.write(settings, p.path, value)
        except paths.PathError:
            errors.append({"field": key, "code": "invalid"})
    if errors:
        raise SettingsError(errors)
    validate(profile, params, settings)
    changed = {
        k: {"from": paths.read(now.settings, by_key[k].path), "to": paths.read(settings, by_key[k].path)}
        for k in changes
        if paths.read(now.settings, by_key[k].path) != paths.read(settings, by_key[k].path)
    }
    if not changed:
        return now
    version = now.version + 1
    for key, diff in changed.items():
        s.add(
            IndustryParameterValue(
                tenant_id=tenant.id,
                profile_code=profile.code,
                parameter_key=key,
                value=diff["to"],
                version=version,
                created_by=user_id,
            )
        )
    await chain.append(
        s,
        "human",
        "industry.settings_changed",
        {"profile": profile.code, "version": version, "by": user_id, "diff": changed},
    )
    return Current(version, now.values | {k: d["to"] for k, d in changed.items()}, settings)
