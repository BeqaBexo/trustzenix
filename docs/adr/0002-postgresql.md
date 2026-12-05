# ADR-0002 · PostgreSQL from day one (instead of SQLite)

**Status:** accepted · **Spec:** §7 (SQLite, "moving to PostgreSQL is only a DATABASE_URL change"), §14.4.

## Decision
PostgreSQL (18 since ADR-0019) via SQLAlchemy/SQLModel async (psycopg 3), schema managed by Alembic migrations.

## Why
- §14.4 names PostgreSQL as the production target; starting there removes a later migration.
- Real concurrency guarantees we rely on: `pg_advisory_xact_lock` serialises the audit chain,
  a partial unique index enforces one active mandate per agent, atomic `UPDATE … WHERE used_at IS NULL`
  makes payment tokens single-use.
- The audit log's append-only rule is a PL/pgSQL trigger (UPDATE, DELETE and TRUNCATE abort).

## Consequences
- Tests run against real PostgreSQL (testcontainers locally, a service container in CI) — no SQLite drift.
- Amounts are `BIGINT` tetri; JSONB serialises `Decimal` as strings (never floats).
