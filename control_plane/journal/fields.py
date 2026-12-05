"""Field templates per company (ADR-0023 item 2): show or hide a field, make it required, add one — reusing
a definition the system suggests, or creating one the company alone sees. Every change is audited.

Suggestions are deterministic (labels, synonyms, keys); an LLM may only re-rank or draft labels later, and a
person always confirms — the model never adds a field by itself.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import Any

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane.audit import chain
from control_plane.journal import schema as schemas
from control_plane.journal.models import CompanyField, Dictionary, FieldConfig, FieldDefinition
from control_plane.models import Tenant

_WORD = re.compile(r"[\w]+", re.UNICODE)


@dataclass
class FieldError(Exception):
    code: str
    status: int = 422


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower().replace("_", " ")) if len(w) > 1}


def similarity(query: str, d: FieldDefinition) -> float:
    """0–1: exact label or synonym = 1; containment 0.85; otherwise shared words (4-letter stems count)."""
    q = query.strip().lower()
    if not q:
        return 0.0
    names = [d.label_ka, d.label_en, d.key.replace("_", " "), *[str(a) for a in d.import_aliases or []]]
    best = 0.0
    for name in (n.lower() for n in names if n):
        if q == name:
            return 1.0
        if q in name or name in q:
            best = max(best, 0.85)
            continue
        qa, na = _words(q), _words(name)
        if not qa or not na:
            continue
        stems = sum(1 for a in qa if any(a[:4] == b[:4] and len(a) >= 4 and len(b) >= 4 for b in na))
        best = max(best, 0.7 * stems / max(len(qa), len(na)))
    return round(best, 2)


async def suggest(s: AsyncSession, profile_code: str, tenant_id: str, text: str) -> list[dict[str, Any]]:
    schema = await schemas.load(s, profile_code, tenant_id)
    used = {f.key for f in schema.fields}
    rows = (await s.exec(select(FieldDefinition))).all()  # shared + this company's own (row-level security)
    scored = sorted(((similarity(text, d), d) for d in rows), key=lambda t: -t[0])
    return [
        {
            "key": d.key,
            "label": {"ka": d.label_ka, "en": d.label_en},
            "type": d.value_type,
            "dictionary": d.dictionary_kind,
            "tri_mode": d.tri_mode,
            "score": score,
            "already_used": d.key in used,
            "own": d.tenant_id is not None,
        }
        for score, d in scored[:6]
        if score >= 0.3
    ]


async def listing(s: AsyncSession, tenant: Tenant) -> dict[str, Any]:
    if not tenant.profile_code:
        raise FieldError("no_industry", 404)
    schema = await schemas.load(s, tenant.profile_code, tenant.id)
    configs = {
        c.field_key: c
        for c in (
            await s.exec(select(FieldConfig).where(FieldConfig.profile_code == tenant.profile_code))
        ).all()
    }
    kinds = sorted({d.kind for d in (await s.exec(select(Dictionary))).all()})
    return {
        "fields": [
            {
                "key": f.key,
                "origin": f.origin,
                "type": f.type,
                "scope": f.scope,
                "step": f.step,
                "required": f.required,
                "visible": f.visible,
                "tri_mode": f.tri_mode,
                "dictionary": f.dictionary_kind,
                "label": f.labels,
                "hint": f.hints,
                "configured": f.key in configs,
            }
            for f in schema.fields
        ],
        "types": list(schemas.TYPES),
        "dictionaries": kinds,
        "steps": sorted({f.step for f in schema.fields if f.step}),
    }


async def configure(
    s: AsyncSession, tenant: Tenant, key: str, change: dict[str, Any], user_id: str | None
) -> None:
    """Show/hide, required, own hint — the company's field config (the template itself stays untouched)."""
    schema = await schemas.load(s, tenant.profile_code or "", tenant.id)
    spec = next((f for f in schema.fields if f.key == key), None)
    if spec is None:
        raise FieldError("unknown_field", 404)
    if key == "title" and (change.get("visible") is False or change.get("required") is False):
        raise FieldError("title_is_required")  # a request always has a title
    row = (
        await s.exec(
            select(FieldConfig).where(
                FieldConfig.profile_code == tenant.profile_code, FieldConfig.field_key == key
            )
        )
    ).first()
    row = row or FieldConfig(tenant_id=tenant.id, profile_code=tenant.profile_code or "", field_key=key)
    for attr in ("visible", "required", "hint_ka", "hint_en"):
        if attr in change:
            setattr(row, attr, change[attr])
    s.add(row)
    await chain.append(
        s, "human", "journal.field_configured", {"field": key, "by": user_id, "change": change}
    )


def _key(label_en: str) -> str:
    slug = "_".join(_words(label_en))[:32] or "field"
    return f"x{secrets.token_hex(3)}_{slug}"  # company keys never collide with the shared template


async def add(s: AsyncSession, tenant: Tenant, body: dict[str, Any], user_id: str | None) -> str:
    """Use an existing definition (`field_key`) or create a company-only one (`definition`), then add it."""
    if not tenant.profile_code:
        raise FieldError("no_industry", 404)
    key = body.get("field_key")
    if key:
        if (await s.exec(select(FieldDefinition).where(FieldDefinition.key == key))).first() is None:
            raise FieldError("unknown_field", 404)
    else:
        d = body.get("definition") or {}
        if d.get("value_type") not in schemas.TYPES:
            raise FieldError("bad_type")
        if not str(d.get("label_ka", "")).strip() or not str(d.get("label_en", "")).strip():
            raise FieldError("label_required")
        if d.get("value_type") in ("choice", "multi") and not d.get("dictionary_kind"):
            raise FieldError("dictionary_required")
        key = _key(str(d["label_en"]))
        s.add(
            FieldDefinition(
                tenant_id=tenant.id,
                key=key,
                value_type=d["value_type"],
                dictionary_kind=d.get("dictionary_kind") or None,
                tri_mode=bool(d.get("tri_mode")) and d["value_type"] == "multi",
                label_ka=str(d["label_ka"]).strip()[:80],
                label_en=str(d["label_en"]).strip()[:80],
                hint_ka=str(d.get("hint_ka", "")).strip()[:200],
                hint_en=str(d.get("hint_en", "")).strip()[:200],
                import_aliases=[str(d["label_ka"]).strip(), str(d["label_en"]).strip()],
                created_by=user_id,
            )
        )
        await s.flush()
    scope = body.get("scope") if body.get("scope") in ("request", "line") else "request"
    schema = await schemas.load(s, tenant.profile_code, tenant.id)
    if any(f.key == key and f.scope == scope for f in schema.fields):
        raise FieldError("already_used", 409)
    s.add(
        CompanyField(
            tenant_id=tenant.id,
            profile_code=tenant.profile_code,
            field_key=key,
            scope=scope,
            step=body.get("step") if isinstance(body.get("step"), int) else None,
            required=bool(body.get("required")),
            created_by=user_id,
        )
    )
    await chain.append(s, "human", "journal.field_added", {"field": key, "scope": scope, "by": user_id})
    return str(key)


async def remove(s: AsyncSession, tenant: Tenant, key: str, user_id: str | None) -> None:
    """Only the company's own additions can be removed; template fields are hidden instead."""
    row = (
        await s.exec(
            select(CompanyField).where(
                CompanyField.profile_code == tenant.profile_code, CompanyField.field_key == key
            )
        )
    ).first()
    if row is None:
        raise FieldError("not_removable", 409)
    await s.delete(row)
    await chain.append(s, "human", "journal.field_removed", {"field": key, "by": user_id})
