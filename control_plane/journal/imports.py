"""Import use cases (Journal spec §10, J6): upload → columns → check and fix → commit. Rows are checked with
the same database schema as the form; a confirmed column name is remembered for the company's next file."""

from __future__ import annotations

import hashlib
from typing import Any

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock
from control_plane.audit import chain
from control_plane.journal import importer, service
from control_plane.journal import schema as schemas
from control_plane.journal.models import ColumnMapping, ImportBatch, ImportRow
from control_plane.models import Tenant


def scope_of(schema: schemas.Schema) -> str:
    """One row = one request without lines (AUTO_IMPORT); otherwise one file = one request."""
    return "line" if schema.scoped("line") else "request"


async def _remembered(s: AsyncSession, profile: str) -> dict[str, str]:
    rows = (await s.exec(select(ColumnMapping).where(ColumnMapping.profile_code == profile))).all()
    return {r.header_alias: r.target for r in rows}


async def upload(
    s: AsyncSession, tenant: Tenant, name: str, data: bytes, user_id: str | None
) -> dict[str, Any]:
    if not tenant.profile_code:
        raise importer.ImportError_("no_industry")
    schema = await schemas.load(s, tenant.profile_code, tenant.id)
    scope = scope_of(schema)
    rows = importer.read(name, data)
    remembered = await _remembered(s, tenant.profile_code)
    header, start = importer.locate(rows, schema, scope, remembered)
    body = rows[start:]
    if len(body) > importer.MAX_ROWS:
        raise importer.ImportError_("too_many_rows")
    sha = hashlib.sha256(data).hexdigest()
    seen = (
        await s.exec(
            select(ImportBatch).where(ImportBatch.file_sha256 == sha, ImportBatch.status == "COMMITTED")
        )
    ).first()
    headers = [str(h) if h is not None else "" for h in rows[header]]
    mapping = {h: importer.target_for(h, schema, scope, remembered) for h in headers if h}
    batch = ImportBatch(
        tenant_id=tenant.id,
        profile_code=tenant.profile_code,
        file_name=name[:200],
        file_sha256=sha,
        headers_json=headers,
        mapping_json=mapping,
        rows_total=len(body),
        created_by=user_id,
    )
    s.add(batch)
    await s.flush()
    for i, r in enumerate(body, start=1):
        raw = {
            headers[c]: (v.isoformat() if hasattr(v, "isoformat") else v)
            for c, v in enumerate(r)
            if c < len(headers) and headers[c]
        }
        s.add(ImportRow(tenant_id=tenant.id, batch_id=batch.id, row_no=i, raw_json=raw))  # type: ignore[arg-type]
    await s.flush()
    await check(s, batch, schema)
    return {
        "batch": view(batch),
        "duplicate_of": seen.id if seen else None,
        "preview": [_cells(r, headers) for r in body[:5]],
    }


def _cells(r: list[Any], headers: list[str]) -> dict[str, Any]:
    return {
        headers[c]: (str(v) if v is not None else "")
        for c, v in enumerate(r)
        if c < len(headers) and headers[c]
    }


async def check(s: AsyncSession, batch: ImportBatch, schema: schemas.Schema | None = None) -> None:
    """Normalise and validate every row with the current mapping."""
    schema = schema or await schemas.load(s, batch.profile_code, batch.tenant_id)
    scope = scope_of(schema)
    today = clock.local(clock.now()).date()
    rows = (await s.exec(select(ImportRow).where(ImportRow.batch_id == batch.id))).all()
    valid = 0
    for row in rows:
        cells = {target: row.raw_json.get(h) for h, target in batch.mapping_json.items() if target}
        values, fixes = importer.normalize(cells, schema, scope)
        values = values | row.normalized_json.get("_edits", {})  # a person's corrections win
        errors = schemas.validate(schema, scope, values, today)
        row.normalized_json = {"values": values, "_edits": row.normalized_json.get("_edits", {})}
        row.errors_json = errors
        row.suggestions_json = fixes
        valid += 0 if errors else 1
    batch.rows_valid = valid
    batch.status = "MAPPED"


async def get(s: AsyncSession, batch_id: int) -> ImportBatch:
    batch = await s.get(ImportBatch, batch_id)  # row-level security: another company's batch is not found
    if batch is None:
        raise importer.ImportError_("not_found")
    return batch


async def remap(s: AsyncSession, batch: ImportBatch, mapping: dict[str, str | None]) -> None:
    """The person's column choices; confirmed names are remembered for the company's next file."""
    if batch.status == "COMMITTED":
        raise importer.ImportError_("already_committed")
    batch.mapping_json = {h: mapping.get(h, batch.mapping_json.get(h)) for h in batch.headers_json if h}
    known = {
        r.header_alias: r
        for r in (
            await s.exec(select(ColumnMapping).where(ColumnMapping.profile_code == batch.profile_code))
        ).all()
    }
    for header, target in batch.mapping_json.items():
        alias = importer._norm(header)
        if not target or not alias:
            continue
        if alias in known:
            known[alias].target = target
        else:
            s.add(
                ColumnMapping(
                    tenant_id=batch.tenant_id,
                    profile_code=batch.profile_code,
                    header_alias=alias,
                    target=target,
                )
            )
    await check(s, batch)


async def fix(s: AsyncSession, batch: ImportBatch, row_no: int, edits: dict[str, Any]) -> ImportRow:
    """A person's correction of cells (or acceptance of a proposed fix); the row is checked again."""
    row = (
        await s.exec(select(ImportRow).where(ImportRow.batch_id == batch.id, ImportRow.row_no == row_no))
    ).first()
    if row is None:
        raise importer.ImportError_("not_found")
    row.normalized_json = row.normalized_json | {"_edits": row.normalized_json.get("_edits", {}) | edits}
    await check(s, batch)
    await s.flush()  # (refresh would reload the old values over the unsaved check)
    return row


async def rows(s: AsyncSession, batch: ImportBatch, only_errors: bool) -> list[ImportRow]:
    query = select(ImportRow).where(ImportRow.batch_id == batch.id).order_by(col(ImportRow.row_no))
    found = (await s.exec(query)).all()
    return [r for r in found if r.errors_json] if only_errors else list(found)


async def commit(
    s: AsyncSession,
    tenant: Tenant,
    batch: ImportBatch,
    request_fields: dict[str, Any],
    submit: bool,
    user_id: str | None,
) -> list[int]:
    """Valid rows become drafts (or submitted requests); rows with errors are skipped and counted."""
    if batch.status == "COMMITTED":
        raise importer.ImportError_("already_committed")
    schema = await schemas.load(s, batch.profile_code, batch.tenant_id)
    good = [r for r in await rows(s, batch, False) if not r.errors_json]
    if not good:
        raise importer.ImportError_("nothing_valid")
    today = clock.local(clock.now()).date()
    created = []
    if scope_of(schema) == "request":
        for r in good:
            req = await service.create_draft(s, tenant, r.normalized_json["values"], [], user_id)
            created.append(req)
    else:
        lines = [r.normalized_json["values"] for r in good]
        created.append(await service.create_draft(s, tenant, request_fields, lines, user_id))
    for req in created:
        await service.record(
            s,
            req,
            "user",
            user_id,
            "import_committed",
            {"file": batch.file_name, "rows": len(good), "skipped": batch.rows_total - len(good)},
        )
        if submit:
            await service.submit(s, req, user_id, today)
    batch.status = "COMMITTED"
    batch.rows_skipped = batch.rows_total - len(good)
    batch.request_ids = [r.id for r in created]
    await chain.append(
        s, "human", "journal.import_committed", {"file": batch.file_name, "rows": len(good), "by": user_id}
    )
    return [r.id for r in created if r.id is not None]


def view(batch: ImportBatch) -> dict[str, Any]:
    return {
        "id": batch.id,
        "file_name": batch.file_name,
        "status": batch.status,
        "headers": batch.headers_json,
        "mapping": batch.mapping_json,
        "rows_total": batch.rows_total,
        "rows_valid": batch.rows_valid,
        "rows_skipped": batch.rows_skipped,
        "request_ids": batch.request_ids,
    }


def row_view(r: ImportRow) -> dict[str, Any]:
    return {
        "row_no": r.row_no,
        "raw": r.raw_json,
        "values": r.normalized_json.get("values", {}),
        "errors": r.errors_json,
        "fixes": r.suggestions_json,
    }
