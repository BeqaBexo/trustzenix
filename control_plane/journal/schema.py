"""The form schema of an industry, built from the database (Journal spec §4.1, J2): shared field definitions,
the industry's use of each field and the company's own field settings. Validation follows the same rows, so
the form, the Excel template and the checks cannot drift apart. Pure checks; `load()` reads the rows."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlmodel import or_, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane.journal.models import CompanyField, Dictionary, FieldConfig, FieldDefinition, IndustryField

MODES = {"must", "prefer", "exclude"}
SIZE_RUN = re.compile(r"^\s*([A-Za-z0-9]{1,5})\s*:\s*(\d{1,5})\s*$")
MONEY = re.compile(r"^\d{1,12}([.,]\d{1,2})?$")


TYPES = (  # the value types validation understands; the admin form offers exactly these
    "text",
    "longtext",
    "int",
    "decimal",
    "percent",
    "money",
    "date",
    "datetime",
    "choice",
    "multi",
    "bool",
    "range_int",
    "range_decimal",
    "range_money",
    "size_run",
    "barcode",
)


@dataclass(frozen=True)
class FieldSpec:
    origin: str  # industry (shared template) | company (added by this company)
    key: str
    type: str
    scope: str
    required: bool
    visible: bool
    tri_mode: bool
    dictionary_kind: str | None
    step: int | None
    min_value: str | None
    max_value: str | None
    max_length: int | None
    default: Any
    labels: dict[str, str]
    hints: dict[str, str]
    placeholders: dict[str, str]
    aliases: list[str]
    sort: int


@dataclass
class Schema:
    profile_code: str
    fields: list[FieldSpec]
    options: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # dictionary kind → rows

    def scoped(self, scope: str) -> list[FieldSpec]:
        return [f for f in self.fields if f.scope == scope and f.visible]

    def codes(self, kind: str | None, parent: str | None = None) -> set[str]:
        rows = self.options.get(kind or "", [])
        return {r["code"] for r in rows if parent is None or r.get("parent_code") in (None, parent)}


async def load(s: AsyncSession, profile_code: str, tenant_id: str | None) -> Schema:
    uses: list[Any] = list(
        (await s.exec(select(IndustryField).where(IndustryField.profile_code == profile_code))).all()
    )
    if tenant_id:  # the company's own additions (row-level security keeps them to this company)
        uses += (await s.exec(select(CompanyField).where(CompanyField.profile_code == profile_code))).all()
    defs = {d.key: d for d in (await s.exec(select(FieldDefinition))).all()}
    configs = {}
    if tenant_id:
        rows = await s.exec(select(FieldConfig).where(FieldConfig.profile_code == profile_code))
        configs = {c.field_key: c for c in rows.all()}
    specs: list[FieldSpec] = []
    seen: set[tuple[str, str]] = set()
    for u in uses:  # the industry's template first, then the company's additions; one field per scope
        if u.field_key in defs and (u.scope, u.field_key) not in seen:
            seen.add((u.scope, u.field_key))
            specs.append(_spec(u, defs[u.field_key], configs.get(u.field_key)))
    specs.sort(key=lambda f: (f.scope != "request", f.step or 0, f.sort))
    kinds = {f.dictionary_kind for f in specs if f.dictionary_kind}
    options: dict[str, list[dict[str, Any]]] = {k: [] for k in kinds}
    if kinds:
        rows = await s.exec(
            select(Dictionary)
            .where(
                Dictionary.kind.in_(kinds),
                Dictionary.active,
                or_(Dictionary.tenant_id.is_(None), Dictionary.tenant_id == tenant_id),
            )  # type: ignore[attr-defined]
            .order_by(Dictionary.kind, Dictionary.sort)
        )
        for d in rows.all():
            options[d.kind].append(
                {"code": d.code, "label_ka": d.label_ka, "label_en": d.label_en, "parent_code": d.parent_code}
            )
    return Schema(profile_code, specs, options)


def _spec(u: Any, d: FieldDefinition, c: FieldConfig | None) -> FieldSpec:
    return FieldSpec(
        origin="company" if isinstance(u, CompanyField) else "industry",
        key=d.key,
        type=d.value_type,
        scope=u.scope,
        required=c.required if c and c.required is not None else u.required,
        visible=c.visible if c and c.visible is not None else True,
        tri_mode=d.tri_mode,
        dictionary_kind=d.dictionary_kind,
        step=u.step,
        min_value=u.min_value,
        max_value=u.max_value,
        max_length=u.max_length,
        default=c.default_json if c and c.default_json is not None else u.default_json,
        labels={"ka": d.label_ka, "en": d.label_en},
        hints={
            "ka": (c.hint_ka if c and c.hint_ka else d.hint_ka),
            "en": (c.hint_en if c and c.hint_en else d.hint_en),
        },
        placeholders={"ka": d.placeholder_ka, "en": d.placeholder_en},
        aliases=list(d.import_aliases or []),
        sort=u.sort,
    )


# ── validation (pure) ─────────────────────────────────────────────────────────────────────────────────
def _empty(v: Any) -> bool:
    return v is None or v == "" or v == [] or v == {}


def _num(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v).replace(",", ".").replace(" ", "").replace("\u202f", ""))
    except (InvalidOperation, ValueError):
        return None


def _bounds(f: FieldSpec, n: Decimal) -> str | None:
    if f.min_value is not None and n < Decimal(f.min_value):
        return "too_small"
    if f.max_value is not None and n > Decimal(f.max_value):
        return "too_large"
    return None


def ean_ok(code: str) -> bool:
    """EAN-13 / UPC-A with a valid check digit (Journal spec §8.1)."""
    if not code.isdigit() or len(code) not in (12, 13):
        return False
    digits = [int(c) for c in code.zfill(13)]
    total = sum(d * (3 if i % 2 else 1) for i, d in enumerate(digits[:12]))
    return (10 - total % 10) % 10 == digits[12]


def parse_size_run(v: Any) -> dict[str, int] | None:
    """'40:3, 41:3' or {'40': 3} → {'40': 3, '41': 3}; None when malformed."""
    if isinstance(v, dict):
        try:
            return {str(k): int(q) for k, q in v.items()}
        except (TypeError, ValueError):
            return None
    out: dict[str, int] = {}
    for part in str(v).split(","):
        m = SIZE_RUN.match(part)
        if not m:
            return None
        out[m.group(1)] = int(m.group(2))
    return out


def check(f: FieldSpec, v: Any, schema: Schema, row: dict[str, Any], today: date) -> str | None:
    """The reason code for this value, or None. Reasons are shown with plain words from the locale files."""
    if _empty(v) and f.default is not None:
        v = f.default  # the form pre-fills defaults; an omitted value means the default
    if _empty(v):
        return "required" if f.required else None
    t = f.type
    if t in ("text", "longtext"):
        if f.max_length and len(str(v)) > f.max_length:
            return "too_long"
        return "too_short" if f.key == "name" and len(str(v).strip()) < 2 else None
    if t in ("int", "decimal", "percent", "money"):
        n = _num(v)
        if (
            n is None
            or (t == "int" and n != n.to_integral_value())
            or (t == "money" and not MONEY.match(str(v).replace(" ", "")))
        ):
            return "not_a_number"
        return _bounds(f, n)
    if t in ("range_int", "range_decimal", "range_money"):
        lo, hi = (v.get("from"), v.get("to")) if isinstance(v, dict) else (None, None)
        if f.required and _empty(hi) and _empty(lo):
            return "required"
        nums = [_num(x) if not _empty(x) else None for x in (lo, hi)]
        if any(x is None and not _empty(raw) for x, raw in zip(nums, (lo, hi), strict=True)):
            return "not_a_number"
        if t == "range_money" and f.required and nums[1] is None:
            return "max_required"
        if nums[0] is not None and nums[1] is not None and nums[0] > nums[1]:
            return "from_above_to"
        for n in nums:
            if n is not None and (reason := _bounds(f, n)):
                return reason
        if f.key == "year" and nums[1] is not None and nums[1] > today.year + 1:
            return "too_large"
        return None
    if t in ("date", "datetime"):
        try:
            d = date.fromisoformat(str(v)[:10]) if t == "date" else datetime.fromisoformat(str(v)).date()
        except ValueError:
            return "bad_date"
        if d < today:
            return "in_the_past"
        limit = 90 if f.key == "watch_until" else 30 if f.key == "valid_until" else None
        return "too_far" if limit and (d - today).days > limit else None
    if t == "choice":
        allowed = schema.codes(f.dictionary_kind)
        return None if not allowed or str(v) in allowed else "unknown_option"
    if t == "multi":
        parent = row.get("make") if f.key == "models" else None
        allowed = schema.codes(f.dictionary_kind, parent)
        if f.tri_mode:
            if not isinstance(v, dict) or any(m not in MODES for m in v.values()):
                return "bad_mode"
            codes = set(v)
            if f.key == "run_condition" and not any(m in ("must", "exclude") for m in v.values()):
                return "need_must_or_exclude"
            if f.key == "regions" and allowed and allowed <= {c for c, m in v.items() if m == "exclude"}:
                return "all_excluded"
        else:
            codes = set(v) if isinstance(v, list) else {str(v)}
        return "unknown_option" if allowed and not codes <= allowed else None
    if t == "bool":
        return None if isinstance(v, bool) else "bad_bool"
    if t == "size_run":
        run = parse_size_run(v)
        if run is None:
            return "bad_size_run"
        if sum(run.values()) < 1:
            return "too_small"
        return "mixed_size_systems" if len({k.isdigit() for k in run}) > 1 else None
    if t == "barcode":
        return None if ean_ok(str(v)) else "bad_barcode"
    return "unknown_type"  # fail closed: a type the code does not know is never accepted


def validate(schema: Schema, scope: str, row: dict[str, Any], today: date) -> dict[str, str]:
    """{field key: reason} for one request (scope 'request') or one line (scope 'line')."""
    errors = {}
    for f in schema.scoped(scope):
        if reason := check(f, row.get(f.key), schema, row, today):
            errors[f.key] = reason
    unknown = set(row) - {f.key for f in schema.fields}
    for key in unknown:
        errors[key] = "unknown_field"
    return errors
