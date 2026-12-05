"""Excel / CSV import, the pure part (Journal spec §10): read the file, find the header, map columns to fields
(synonyms from the database, remembered company mappings, three-mode columns), normalise values and propose
fixes ("Toyta" → Toyota) that a person confirms. Also builds the download template from the same schema."""

from __future__ import annotations

import csv
import difflib
import io
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from control_plane.journal.schema import FieldSpec, Schema

MAX_ROWS = 2000
MAX_BYTES = 5 * 1024 * 1024
MODES = {"must": "must", "prefer": "prefer", "exclude": "exclude"}
MODE_WORDS = {  # how people write the mode in a column name, both languages and the template's suffixes
    "must": ("must", "სავალდ", "required"),
    "prefer": ("prefer", "სასურველ", "preferred"),
    "exclude": ("exclude", "გამორიცხ", "excluded"),
}
YES = {"yes", "y", "true", "1", "კი", "დიახ"}
NO = {"no", "n", "false", "0", "არა"}


class ImportError_(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ── reading ───────────────────────────────────────────────────────────────────────────────────────────
def read(name: str, data: bytes) -> list[list[Any]]:
    """Rows of cell values. Formulas count as their cached values; merged cells and macros are ignored."""
    if len(data) > MAX_BYTES:
        raise ImportError_("too_big")
    lower = name.lower()
    if lower.endswith(".xlsx"):
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as exc:  # a damaged or disguised file is refused, never half-read
            raise ImportError_("unreadable") from exc
        ws = _data_sheet(wb)
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
    elif lower.endswith(".csv"):
        text = data.decode("utf-8-sig", errors="strict") if data else ""
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t") if text.strip() else csv.excel
        rows = [list(r) for r in csv.reader(io.StringIO(text), dialect)]
    else:
        raise ImportError_("bad_format")
    rows = [r for r in rows if any(c not in (None, "") for c in r)]
    if not rows:
        raise ImportError_("empty")
    return rows


def _data_sheet(wb: Any) -> Any:
    """The template has an instructions sheet first; take the first sheet with a table-like header."""
    for ws in wb.worksheets:
        first = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
        if sum(1 for c in first if c not in (None, "")) >= 2:
            return ws
    return wb.worksheets[0]


# ── mapping ───────────────────────────────────────────────────────────────────────────────────────────
def _norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def _names(f: FieldSpec) -> set[str]:
    return {_norm(n) for n in (f.key, f.labels.get("ka"), f.labels.get("en"), *f.aliases) if n}


def target_for(header: Any, schema: Schema, scope: str, remembered: dict[str, str]) -> str | None:
    """A column's target: a field key, or "key:mode" for a three-mode field; None when nothing matches."""
    h = _norm(header)
    if not h:
        return None
    if h in remembered:
        return remembered[h]
    fields = schema.scoped(scope)
    mode = next((m for m, words in MODE_WORDS.items() if any(w in h for w in words)), None)
    base = re.sub(r"[_\s—-]*(must|prefer|exclude)$", "", h)
    base = re.sub(r"\s*[—-]\s*\S+\.?$", "", base) if mode else base  # "ფერი — სასურველი" → "ფერი"
    for f in fields:
        names = _names(f)
        if h in names and not f.tri_mode:
            return f.key
        if f.tri_mode and (h in names or base in names):
            return f"{f.key}:{mode or 'must'}"
    return None


def locate(rows: list[list[Any]], schema: Schema, scope: str, remembered: dict[str, str]) -> tuple[int, int]:
    """(header row, first data row). The template's technical-key row and example row are skipped."""

    def score(r: list[Any]) -> int:
        return sum(1 for c in r if target_for(c, schema, scope, remembered))

    header = max(range(min(5, len(rows))), key=lambda i: score(rows[i]))
    start = header + 1
    keys = {f.key for f in schema.fields}
    if (
        start < len(rows)
        and sum(1 for c in rows[start] if re.sub(r"_(must|prefer|exclude)$", "", str(c or "")) in keys) >= 2
    ):
        start += 2  # the template: row 2 holds the keys, row 3 an example that is never imported
    return header, start


# ── values ────────────────────────────────────────────────────────────────────────────────────────────
def _codes(schema: Schema, f: FieldSpec) -> dict[str, str]:
    """Every way to write an option (code, Georgian, English) → its code."""
    out: dict[str, str] = {}
    for o in schema.options.get(f.dictionary_kind or "", []):
        for name in (o["code"], o["label_ka"], o["label_en"]):
            out[_norm(name)] = o["code"]
    return out


def _closest(value: str, names: dict[str, str]) -> str | None:
    hit = difflib.get_close_matches(_norm(value), list(names), n=1, cutoff=0.75)
    return names[hit[0]] if hit else None


def _number(value: Any) -> tuple[str | None, bool]:
    """('10', changed) from 10, '10', '10 ც', '1 000,5' — changed=True when text had to be stripped."""
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return format(Decimal(str(value)).normalize(), "f"), False  # 250 → '250', never '2.5E+2'
    text = str(value).strip().replace(" ", "").replace(" ", "").replace(",", ".")
    digits = re.sub(r"[^\d.]", "", text)
    try:
        Decimal(digits)
    except (InvalidOperation, ValueError):
        return None, False
    return digits, digits != text


def normalize(cells: dict[str, Any], schema: Schema, scope: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(values ready for validation, proposed fixes). Fixes are never applied without the person's consent."""
    by_key = {f.key: f for f in schema.scoped(scope)}
    values: dict[str, Any] = {}
    fixes: dict[str, Any] = {}
    for target, raw in cells.items():
        if raw in (None, ""):
            continue
        key, _, mode = target.partition(":")
        f = by_key.get(key)
        if f is None:
            continue
        if f.tri_mode:
            names = _codes(schema, f)
            for part in str(raw).split(","):
                if part.strip():
                    code = names.get(_norm(part)) or part.strip()
                    if _norm(part) not in names and (guess := _closest(part, names)):
                        fixes.setdefault(key, {})[guess] = mode or "must"
                    values.setdefault(key, {})[code] = mode or "must"
            continue
        values[key], fix = _value(f, raw, schema)
        if fix is not None:
            fixes[key] = fix
    return values, fixes


def _value(f: FieldSpec, raw: Any, schema: Schema) -> tuple[Any, Any]:
    t = f.type
    if t in ("int", "decimal", "percent", "money"):
        number, changed = _number(raw)
        return (number if number is not None else str(raw)), (number if changed else None)
    if t in ("date", "datetime"):
        if isinstance(raw, (datetime, date)):
            return raw.date().isoformat() if isinstance(raw, datetime) else raw.isoformat(), None
        return str(raw).strip()[:10], None
    if t == "bool":
        word = _norm(raw)
        return (True if word in YES else False if word in NO else str(raw)), None
    if t == "choice":
        names = _codes(schema, f)
        code = names.get(_norm(raw))
        return (code or str(raw).strip()), (None if code or not names else _closest(str(raw), names))
    if t == "multi":
        names = _codes(schema, f)
        parts = [p.strip() for p in str(raw).split(",") if p.strip()]
        codes = [names.get(_norm(p), p) for p in parts]
        guesses = [names.get(_norm(p)) or _closest(p, names) or p for p in parts]
        return codes, (guesses if names and guesses != codes else None)
    if t.startswith("range"):
        parts = re.split(r"\s*[–-]\s*", str(raw).strip(), maxsplit=1)
        return {"from": parts[0] or None, "to": parts[1] if len(parts) > 1 else None}, None
    if t == "barcode":
        return re.sub(r"\D", "", str(raw)), None
    return str(raw).strip(), None


# ── template ──────────────────────────────────────────────────────────────────────────────────────────
HEADER_FILL = PatternFill("solid", fgColor="FFF4D6")  # required columns are yellow (spec §10.2)
KEY_FONT = Font(color="9A968E", size=9)


def template(schema: Schema, scope: str, lang: str = "ka") -> bytes:
    """The download template: row 1 names, row 2 technical keys (grey), row 3 an example (skipped on import),
    drop-down lists from the dictionaries sheet, three columns for every three-mode field."""
    wb = Workbook()
    ws = wb.active
    ws.title = schema.profile_code[:31]
    lists = wb.create_sheet("lists")
    columns: list[tuple[FieldSpec, str | None]] = []
    for f in schema.scoped(scope):
        if f.tri_mode:
            columns += [(f, "must"), (f, "prefer"), (f, "exclude")]
        else:
            columns.append((f, None))
    mode_names = {
        "must": ("სავალდ.", "must"),
        "prefer": ("სასურველი", "prefer"),
        "exclude": ("გამორიცხ.", "exclude"),
    }
    list_col = 0
    for i, (f, mode) in enumerate(columns, start=1):
        label = f.labels.get(lang) or f.key
        name = f"{label} — {mode_names[mode][0 if lang == 'ka' else 1]}" if mode else label
        ws.cell(row=1, column=i, value=name).font = Font(bold=True)
        if f.required and not mode:
            ws.cell(row=1, column=i).fill = HEADER_FILL
        ws.cell(row=2, column=i, value=f"{f.key}_{mode}" if mode else f.key).font = KEY_FONT
        ws.cell(row=3, column=i, value=f.placeholders.get(lang) or None).font = KEY_FONT
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = max(14, min(36, len(name) + 4))
        options = schema.options.get(f.dictionary_kind or "", [])
        if options and f.type == "choice":
            list_col += 1
            for r, o in enumerate(options, start=1):
                lists.cell(row=r, column=list_col, value=o["code"])
            letter = lists.cell(row=1, column=list_col).column_letter
            dv = DataValidation(
                type="list", formula1=f"=lists!${letter}$1:${letter}${len(options)}", allow_blank=True
            )
            ws.add_data_validation(dv)
            dv.add(f"{ws.cell(row=4, column=i).coordinate}:{ws.cell(row=MAX_ROWS + 3, column=i).coordinate}")
    ws.freeze_panes = "A4"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
