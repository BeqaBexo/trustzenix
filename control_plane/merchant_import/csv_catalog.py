"""Strict CSV price-list validation (spec §9.1, ADR-0013). Pure functions: text in, rows or issues out.

All-or-nothing: one error rejects the file. Prices are Decimal strings, never float. Strong prompt-injection
hits are errors (the import is refused); weak hits are warnings shown in the preview.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from control_plane.firewall.detectors import detect

HEADER = [
    "sku",
    "title_ka",
    "title_en",
    "category",
    "unit",
    "price_gel",
    "stock",
    "delivery_days",
    "quality",
    "description",
]
PRICE_COLUMNS = {"price_gel": "GEL", "price_usd": "USD"}  # one per file: the merchant's currency (ADR-0014)
MAX_BYTES = 256 * 1024
MAX_ROWS = 500
MAX_PRICE = Decimal("1000000")
_PRICE = re.compile(r"^\d{1,9}(\.\d+)?$")
_SKU = re.compile(r"^[A-Z0-9][A-Z0-9._-]{0,39}$")
_CATEGORY = re.compile(r"^[a-z0-9_]{1,40}$")
_FORMULA = ("=", "+", "-", "@", "\t", "\r")
_TEXT_LIMITS = {"title_ka": 120, "title_en": 120, "unit": 20, "description": 500}
_INTS = {"stock": (0, 1_000_000), "delivery_days": (0, 60), "quality": (0, 100)}


@dataclass(frozen=True)
class Issue:
    row: int  # 1 = header, 2 = first data row (as a spreadsheet shows it)
    field: str
    code: str

    def as_dict(self) -> dict[str, Any]:
        return {"row": self.row, "field": self.field, "code": self.code}


@dataclass
class Catalog:
    rows: list[dict[str, Any]] = field(default_factory=list)
    errors: list[Issue] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    sha256: str = ""
    currency: str = "GEL"

    @property
    def ok(self) -> bool:
        return not self.errors and bool(self.rows)

    @property
    def categories(self) -> list[str]:
        return sorted({r["category"] for r in self.rows})


def _text(row: int, name: str, value: str, issues: list[Issue]) -> str:
    value = value.strip()
    if name != "description" and not value:
        issues.append(Issue(row, name, "required"))
    elif len(value) > _TEXT_LIMITS[name]:
        issues.append(Issue(row, name, "too_long"))
    elif value.startswith(_FORMULA):
        issues.append(Issue(row, name, "formula_not_allowed"))
    return value


def _price(row: int, value: str, issues: list[Issue], column: str) -> str:
    """Plain decimal only (no exponent, sign or thousands separator): 24 or 24.5 or 24.50."""
    value = value.strip()
    if not _PRICE.fullmatch(value):
        issues.append(Issue(row, column, "not_a_number"))
        return ""
    price = Decimal(value)
    if "." in value and len(value.split(".")[1]) > 2:
        issues.append(Issue(row, column, "too_many_decimals"))
    elif price <= 0 or price > MAX_PRICE:
        issues.append(Issue(row, column, "out_of_range"))
    return f"{price:.2f}"


def _int(row: int, name: str, value: str, issues: list[Issue]) -> int:
    lo, hi = _INTS[name]
    if not re.fullmatch(r"\d{1,7}", value.strip()):
        issues.append(Issue(row, name, "not_an_integer"))
        return 0
    number = int(value)
    if not lo <= number <= hi:
        issues.append(Issue(row, name, "out_of_range"))
    return number


def _scan(row: int, record: dict[str, Any], issues: list[Issue], warnings: list[dict[str, Any]]) -> None:
    """The firewall's own detectors, at the door (§10.2): strong → error, weak → warning."""
    for name in ("title_ka", "title_en", "description"):
        hits = detect(str(record[name]))
        for hit in hits:
            if hit.strong:
                issues.append(Issue(row, name, f"injection_{hit.flag}"))
        weak = sorted({h.flag for h in hits if not h.strong})
        if weak:
            warnings.append({"row": row, "sku": record["sku"], "field": name, "flags": weak})


def _record(
    row: int, raw: dict[str, str], seen: set[str], issues: list[Issue], column: str
) -> dict[str, Any]:
    sku = (raw.get("sku") or "").strip()
    if not _SKU.fullmatch(sku):
        issues.append(Issue(row, "sku", "bad_format"))
    elif sku in seen:
        issues.append(Issue(row, "sku", "duplicate"))
    seen.add(sku)
    category = (raw.get("category") or "").strip()
    if not _CATEGORY.fullmatch(category):
        issues.append(Issue(row, "category", "bad_format"))
    record: dict[str, Any] = {"sku": sku, "category": category}
    for name in _TEXT_LIMITS:
        record[name] = _text(row, name, raw.get(name) or "", issues)
    record[column] = _price(row, raw.get(column) or "", issues, column)
    for name in _INTS:
        record[name] = _int(row, name, raw.get(name) or "", issues)
    return record


def parse(text: str) -> Catalog:
    catalog = Catalog(sha256=hashlib.sha256(text.encode()).hexdigest())
    if len(text.encode()) > MAX_BYTES:
        catalog.errors.append(Issue(0, "file", "too_large"))
        return catalog
    reader = csv.DictReader(io.StringIO(text.removeprefix("﻿"), newline=""))
    header = [h.strip() for h in (reader.fieldnames or [])]
    column = next((c for c in PRICE_COLUMNS if c in header), "price_gel")
    if header != [column if h == "price_gel" else h for h in HEADER]:
        catalog.errors.append(Issue(1, "header", "unexpected_columns"))
        return catalog
    catalog.currency = PRICE_COLUMNS[column]
    seen: set[str] = set()
    for index, raw in enumerate(reader, start=2):
        if index - 1 > MAX_ROWS:
            catalog.errors.append(Issue(index, "file", "too_many_rows"))
            break
        if None in raw:  # more cells than columns
            catalog.errors.append(Issue(index, "row", "extra_cells"))
            continue
        record = _record(index, raw, seen, catalog.errors, column)
        _scan(index, record, catalog.errors, catalog.warnings)
        catalog.rows.append(record)
    if not catalog.rows and not catalog.errors:
        catalog.errors.append(Issue(2, "file", "no_rows"))
    return catalog


def valid_georgian_iban(iban: str) -> bool:
    """GE + 2 check digits + 2-letter bank code + 16 digits, ISO 13616 mod-97 = 1."""
    value = iban.replace(" ", "").upper()
    if not re.fullmatch(r"GE\d{2}[A-Z]{2}\d{16}", value):
        return False
    rearranged = value[4:] + value[:4]
    digits = "".join(str(int(ch, 36)) for ch in rearranged)
    return int(digits) % 97 == 1
