"""Async PostgreSQL engine and session factory (ADR-0002)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import event, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import SessionTransaction
from sqlmodel import Session
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import tenancy
from control_plane.canonical import _default
from control_plane.config import get_settings

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


class TenantSession(Session):
    """Every transaction starts by telling PostgreSQL which company it serves (RLS, ADR-0020 §1)."""


@event.listens_for(TenantSession, "after_begin")
def _set_tenant(_session: Session, _tx: SessionTransaction, connection: Connection) -> None:
    # Transaction-local (third argument true): a pooled connection never carries a company over.
    connection.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenancy.current() or ""})


def configure(url: str | None = None) -> AsyncEngine:
    """(Re)create the engine. Tests call this with the container URL."""
    global _engine, _sessionmaker
    _engine = create_async_engine(
        url or get_settings().database_url,
        pool_pre_ping=True,
        json_serializer=lambda obj: json.dumps(obj, default=_default, ensure_ascii=False),  # Decimal → str
    )
    _sessionmaker = async_sessionmaker(
        _engine, class_=AsyncSession, sync_session_class=TenantSession, expire_on_commit=False
    )
    return _engine


def engine() -> AsyncEngine:
    return _engine or configure()


def _maker() -> async_sessionmaker[AsyncSession]:
    if _sessionmaker is None:
        configure()
    assert _sessionmaker is not None
    return _sessionmaker


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """One transaction: commit on success, rollback on any exception (fail closed)."""
    async with _maker()() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency."""
    async with session_scope() as session:
        yield session


RESOLVABLE = frozenset({"approval", "approval_link", "ciba", "payment", "payment_method", "mandate_binding"})


async def resolve_tenant(kind: str, ref: str) -> str | None:
    """Company of a reference that reached us without a session (SMS link, bank callback, Telegram).

    Goes through the narrow SECURITY DEFINER function `tenant_of`; it reveals the company id and nothing else.
    """
    if kind not in RESOLVABLE:
        raise ValueError(f"unknown reference kind: {kind}")
    with tenancy.use(None):
        async with session_scope() as s:
            return (await s.execute(text("SELECT tenant_of(:k, :r)"), {"k": kind, "r": ref})).scalar()


async def active_tenants() -> list[str]:
    """Companies background jobs work for (suspended ones are skipped)."""
    with tenancy.use(None):
        async with session_scope() as s:
            rows = await s.execute(text("SELECT id FROM tenants WHERE status <> 'suspended' ORDER BY id"))
            return [r[0] for r in rows]


async def check_role_is_safe() -> None:
    """Refuse to serve as a role that RLS cannot hold: superuser, BYPASSRLS, or an owner of company tables."""
    async with engine().connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT r.rolsuper, r.rolbypassrls, "
                    "(SELECT count(*) FROM pg_tables "
                    "WHERE schemaname = 'public' AND tableowner = current_user) "
                    "FROM pg_roles r WHERE r.rolname = current_user"
                )
            )
        ).one()
    if row[0] or row[1] or row[2]:
        raise RuntimeError(
            "DATABASE_URL must use the app role (no superuser, no BYPASSRLS, owns no tables); "
            "migrations use DATABASE_OWNER_URL — see ADR-0020"
        )


async def dispose() -> None:
    if _engine is not None:
        await _engine.dispose()
