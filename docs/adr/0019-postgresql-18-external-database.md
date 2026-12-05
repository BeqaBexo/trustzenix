# ADR-0019: PostgreSQL 18 and an external database option

Status: accepted (2026-12-05) · Extends ADR-0002

## Context
The owner runs PostgreSQL 18 locally and will host the product later. Hosting normally means a managed
database. The bundled `db` container (PostgreSQL 17) must keep working for anyone who clones the repo and
runs `docker compose up`.

## Decision
1. **PostgreSQL 18 everywhere:** the bundled container (`postgres:18-alpine`), testcontainers and CI.
   PG 18 images keep data under `/var/lib/postgresql/<major>/`, so the bundled container mounts
   `/var/lib/postgresql` on a new volume `pgdata18`. The old 17 volume is left alone. A major upgrade is
   dump/restore, never reuse of a data directory.
2. **External database by configuration only.** `compose.external-db.yml` is an override. It keeps the
   `db` service from starting, sets the control plane's `DATABASE_URL` from `DOCKER_DATABASE_URL` and
   removes the dependency on `db`. It is turned on from `.env` through `COMPOSE_FILE`, so the code never
   changes between local, staging and hosted setups.
3. **Least privilege.** The app connects as a dedicated role `trustzenix` that owns only its own database,
   which has `CONNECT` revoked from `PUBLIC`. It never connects as `postgres`. Alembic runs as the same role
   at start-up.
4. **Transport.** A local server accepts loopback only (`pg_hba` `127.0.0.1/32`, `::1/128`, scram-sha-256).
   Docker Desktop's `host.docker.internal` arrives as 127.0.0.1. Remote or managed servers need
   `?sslmode=verify-full` (at least `require`) in the URL.
5. **Secrets.** Database URLs and passwords live only in `.env` (git-ignored) or the host's secret store.

## Consequences
- Moving to a managed database is only a `.env` change plus a `pg_dump`/`pg_restore` of the current data.
- Two URLs exist on a workstation: `DATABASE_URL` (tools on the host, `localhost`) and `DOCKER_DATABASE_URL`
  (containers, `host.docker.internal`).
- Backups are the operator's job on an external server. Managed services provide point-in-time recovery.
  Locally, use `pg_dump -Fc`.
