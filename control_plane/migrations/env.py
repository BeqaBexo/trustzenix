"""Alembic environment: sync psycopg connection, metadata from SQLModel models."""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine, pool
from sqlmodel import SQLModel

import control_plane.models  # noqa: F401  (registers tables)
from control_plane.config import get_settings

config = context.config
target_metadata = SQLModel.metadata


def _url() -> str:
    """Migrations run as the schema owner (DATABASE_OWNER_URL), never as the app role (ADR-0020 §1)."""
    settings = get_settings()
    return (
        config.attributes.get("url")
        or settings.database_owner_url.get_secret_value()
        or settings.database_url
    )


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
