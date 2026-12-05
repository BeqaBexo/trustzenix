"""The current company (tenant) of this request or job (ADR-0020 §1).

The value lives in a ContextVar, so every task started from a request inherits it. `db` copies it into the
PostgreSQL setting `app.tenant_id` at the start of every transaction, where Row-Level Security reads it.
No company set means the database returns no company rows (fail closed).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from control_plane.errors import AppError

_current: ContextVar[str | None] = ContextVar("tenant_id", default=None)
_ID = re.compile(r"^[a-z0-9_]{3,64}$")


def current() -> str | None:
    return _current.get()


def require() -> str:
    """The current company, or an error: a row must never be written without one."""
    tenant_id = _current.get()
    if tenant_id is None:
        raise AppError(500, "tenant_missing", "no company selected for this operation")
    return tenant_id


def _checked(tenant_id: str | None) -> str | None:
    if tenant_id is not None and not _ID.match(tenant_id):
        raise ValueError(f"invalid tenant id: {tenant_id!r}")
    return tenant_id


def enter(tenant_id: str | None) -> None:
    """Set the company for the rest of this task (request dependencies; tasks copy the context)."""
    _current.set(_checked(tenant_id))


@contextmanager
def use(tenant_id: str | None) -> Iterator[None]:
    """Run a block as one company (workers, scripts, tests); `None` = platform scope."""
    token = _current.set(_checked(tenant_id))
    try:
        yield
    finally:
        _current.reset(token)
