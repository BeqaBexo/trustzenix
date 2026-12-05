"""Audit Log hash chain (spec §7, §12.1): 50 records, alter one in the middle → broken_at points to it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from control_plane import db
from control_plane.audit import chain

pytestmark = pytest.mark.db


async def _write(n: int) -> None:
    async with db.session_scope() as s:
        for i in range(n):
            await chain.append(s, "system", "test.event", {"i": i, "text": "ყავა"}, run_id="run_1")


async def test_chain_of_50_verifies(pg: None) -> None:
    await _write(50)
    async with db.session_scope() as s:
        assert await chain.verify(s) == {"valid": True, "length": 50, "broken_at": None}


async def test_empty_chain_is_valid(pg: None) -> None:
    async with db.session_scope() as s:
        assert await chain.verify(s) == {"valid": True, "length": 0, "broken_at": None}


async def test_update_and_delete_are_rejected_by_trigger(pg: None, owner_url: str) -> None:
    await _write(1)
    for sql in ("UPDATE audit_log SET event = 'x'", "DELETE FROM audit_log", "TRUNCATE audit_log"):
        with pytest.raises(DBAPIError, match="permission denied"):  # the app role lacks the privilege
            async with db.session_scope() as s:
                await s.execute(text(sql))
        owner = create_async_engine(owner_url, poolclass=NullPool)
        try:
            with pytest.raises(DBAPIError, match="append-only"):  # even the owner hits the trigger
                async with owner.begin() as conn:
                    await conn.execute(text(sql))
        finally:
            await owner.dispose()


@pytest.mark.parametrize(
    "tamper",
    [
        "UPDATE audit_log SET payload_json = '{\"i\": 999}' WHERE seq = 25",
        "UPDATE audit_log SET actor = 'human' WHERE seq = 25",
        "UPDATE audit_log SET run_id = 'run_other' WHERE seq = 25",
        "DELETE FROM audit_log WHERE seq = 25",
    ],
)
async def test_tampered_record_is_pinpointed(pg: None, owner_url: str, tamper: str) -> None:
    await _write(50)
    owner = create_async_engine(owner_url, poolclass=NullPool)
    async with owner.begin() as conn:  # an attacker with DB owner rights disables the trigger
        await conn.execute(text("ALTER TABLE audit_log DISABLE TRIGGER USER"))
        await conn.execute(text(tamper))
        await conn.execute(text("ALTER TABLE audit_log ENABLE TRIGGER USER"))
    await owner.dispose()
    async with db.session_scope() as s:
        result = await chain.verify(s)
    assert result == {"valid": False, "length": 24, "broken_at": 25}


async def test_unknown_actor_rejected(pg: None) -> None:
    with pytest.raises(ValueError, match="unknown audit actor"):
        async with db.session_scope() as s:
            await chain.append(s, "hacker", "x")
