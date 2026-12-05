"""Shared fixtures. DB tests run against a real PostgreSQL (testcontainers) migrated with Alembic.

Set TEST_DATABASE_URL to reuse an existing server (CI service container) instead of starting one.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator, Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from control_plane import clock, db, tenancy
from control_plane.ratelimit import limiter
from control_plane.seed import DEMO_TENANT_ID, PLANS

if sys.platform == "win32":  # async psycopg cannot use the Proactor loop (Linux/Docker are unaffected)
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

TABLES_SQL = """
SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'
"""


APP_ROLE, APP_PASSWORD = "trustzenix_app", "app-test-password"


@pytest.fixture(autouse=True)
def _fresh_rate_limits() -> None:
    """Rate-limit counters are per process: each test starts with an empty window."""
    limiter.reset()


@pytest.fixture(autouse=True)
def _demo_company() -> Iterator[None]:
    """Code called directly by a test acts for the demo company (requests set their own, ADR-0020)."""
    token = tenancy._current.set(DEMO_TENANT_ID)
    yield
    tenancy._current.reset(token)


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        yield url
        return
    from testcontainers.postgres import PostgresContainer

    with PostgresContainer("postgres:18-alpine", driver="psycopg") as pg:
        yield pg.get_connection_url()


def _create_app_role(owner_url: str) -> None:
    from sqlalchemy import create_engine

    engine = create_engine(owner_url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        if not conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": APP_ROLE}).first():
            conn.execute(text(f"CREATE ROLE {APP_ROLE} LOGIN PASSWORD '{APP_PASSWORD}'"))
    engine.dispose()


@pytest.fixture(scope="session")
def owner_url(database_url: str) -> str:
    return database_url


@pytest.fixture(scope="session")
def migrated(owner_url: str) -> str:
    """Migrate as the owner; the code under test connects as the RLS-bound app role (ADR-0020)."""
    _create_app_role(owner_url)
    cfg = Config("alembic.ini")
    cfg.attributes["url"] = owner_url
    command.upgrade(cfg, "head")
    return make_url(owner_url).set(username=APP_ROLE, password=APP_PASSWORD).render_as_string(False)


@pytest.fixture
async def pg(migrated: str, owner_url: str) -> AsyncIterator[None]:
    """Clean database for each test (truncate incl. the append-only audit_log, bypassing its trigger),
    then the plans and the demo company row so company rows have their parent."""
    owner = create_async_engine(owner_url, poolclass=NullPool)
    async with owner.begin() as conn:
        tables = [r[0] for r in (await conn.execute(text(TABLES_SQL))).all()]
        await conn.execute(text("ALTER TABLE audit_log DISABLE TRIGGER USER"))
        await conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))
        await conn.execute(text("ALTER TABLE audit_log ENABLE TRIGGER USER"))
        for plan_id, limits in PLANS.items():
            await conn.execute(
                text("INSERT INTO plans (id, name, limits_json) VALUES (:i, :n, CAST(:l AS jsonb))"),
                {"i": plan_id, "n": plan_id.title(), "l": json.dumps(limits)},
            )
        await conn.execute(
            text(
                "INSERT INTO tenants (id, slug, business, business_ka, person, role, plan_id, legal_form, "
                "status) VALUES (:i, 'sadarbazo', 'Café “Sadarbazo”', 'კაფე „სადარბაზო“', 'Nino B.', "
                "'manager', 'pro', 'llc', 'verified')"
            ),
            {"i": DEMO_TENANT_ID},
        )
    await owner.dispose()
    db.configure(migrated)
    yield
    clock.freeze(None)
    await db.dispose()
