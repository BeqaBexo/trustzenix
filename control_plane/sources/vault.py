"""A company's source credentials (ADR-0025): Fernet-encrypted at rest, under RLS, write-only. The plain value
exists only in memory while an adapter is built; the API and the audit log see only the last 4 characters."""

from __future__ import annotations

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock
from control_plane.context import AppContext
from control_plane.journal.models import SourceCredential


def last4(value: str) -> str:
    return value[-4:] if len(value) >= 8 else "••••"  # a short secret shows nothing of itself


async def _rows(s: AsyncSession, adapter_code: str) -> list[SourceCredential]:
    query = select(SourceCredential).where(SourceCredential.adapter_code == adapter_code)
    return list((await s.exec(query)).all())


async def masked(s: AsyncSession, adapter_code: str) -> dict[str, str]:
    return {r.field_key: r.last4 for r in await _rows(s, adapter_code)}


async def load(ctx: AppContext, s: AsyncSession, adapter_code: str) -> dict[str, str]:
    return {r.field_key: ctx.decrypt(r.secret_enc) for r in await _rows(s, adapter_code)}


async def save(
    ctx: AppContext,
    s: AsyncSession,
    tenant_id: str,
    adapter_code: str,
    secrets: dict[str, str],
    user_id: str | None,
) -> None:
    existing = {r.field_key: r for r in await _rows(s, adapter_code)}
    for key, value in secrets.items():
        row = existing.get(key)
        if row is None:
            row = SourceCredential(
                tenant_id=tenant_id, adapter_code=adapter_code, field_key=key, secret_enc="", last4=""
            )
            s.add(row)
        row.secret_enc, row.last4 = ctx.encrypt(value), last4(value)
        row.updated_by, row.updated_at = user_id, clock.now()


async def clear(s: AsyncSession, adapter_code: str) -> None:
    for row in await _rows(s, adapter_code):
        await s.delete(row)
