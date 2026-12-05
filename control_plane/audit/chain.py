"""Hash-chained, append-only Audit Log (spec §7).

hash = sha256(prev_hash + canonical_json({seq, ts, actor, event, run_id, payload}))
Appends are serialised with a transaction-scoped advisory lock, so seq is gap-free under concurrency.
The run_id is inside the hashed record too, so re-attributing an entry to another run breaks the chain.

One chain per company and one platform chain (tenant_id NULL), ADR-0020 §1: the chain is chosen by the
current company context, and RLS hides every other chain from the transaction.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, tenancy
from control_plane.canonical import canonical_json, sha256_hex
from control_plane.models import AuditLog

GENESIS = "0" * 64
_LOCK_KEY = 73_112_026  # arbitrary namespace for pg_advisory_xact_lock(namespace, hashtext(chain))
ACTORS = frozenset({"agent", "policy", "human", "bank", "system", "firewall", "merchant"})


def _in_chain(tenant_id: str | None) -> Any:
    column = col(AuditLog.tenant_id)
    return column.is_(None) if tenant_id is None else column == tenant_id


def _ts_text(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat(timespec="microseconds")


def compute_hash(
    prev_hash: str,
    seq: int,
    ts: datetime,
    actor: str,
    event: str,
    run_id: str | None,
    payload: dict[str, Any],
) -> str:
    record = {
        "seq": seq,
        "ts": _ts_text(ts),
        "actor": actor,
        "event": event,
        "run_id": run_id,
        "payload": payload,
    }
    return sha256_hex(prev_hash + canonical_json(record))


async def append(
    session: AsyncSession,
    actor: str,
    event: str,
    payload: dict[str, Any] | None = None,
    *,
    run_id: str | None = None,
) -> AuditLog:
    """Append one record in the caller's transaction (it commits or rolls back with the action)."""
    if actor not in ACTORS:
        raise ValueError(f"unknown audit actor: {actor}")
    payload = payload or {}
    tenant_id = tenancy.current()
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:k, hashtext(:chain))"), {"k": _LOCK_KEY, "chain": tenant_id or ""}
    )
    last = (
        await session.exec(
            select(AuditLog).where(_in_chain(tenant_id)).order_by(col(AuditLog.seq).desc()).limit(1)
        )
    ).first()
    seq = (last.seq + 1) if last else 1
    prev = last.hash if last else GENESIS
    ts = clock.now().astimezone(UTC)
    entry = AuditLog(
        tenant_id=tenant_id,
        seq=seq,
        ts=ts,
        actor=actor,
        event=event,
        run_id=run_id,
        payload_json=payload,
        prev_hash=prev,
        hash=compute_hash(prev, seq, ts, actor, event, run_id, payload),
    )
    session.add(entry)
    await session.flush()
    return entry


async def verify(session: AsyncSession, batch: int = 1000) -> dict[str, Any]:
    """Recompute the current company's chain. Returns {valid, length, broken_at} (GET /audit/verify)."""
    chain = _in_chain(tenancy.current())
    prev, expected_seq, length, after = GENESIS, 1, 0, 0
    while True:
        rows = (
            await session.exec(
                select(AuditLog)
                .where(chain, col(AuditLog.seq) > after)
                .order_by(col(AuditLog.seq))
                .limit(batch)
            )
        ).all()
        if not rows:
            return {"valid": True, "length": length, "broken_at": None}
        for row in rows:
            recomputed = compute_hash(
                prev, row.seq, row.ts, row.actor, row.event, row.run_id, row.payload_json
            )
            if row.seq != expected_seq or row.prev_hash != prev or row.hash != recomputed:
                return {"valid": False, "length": length, "broken_at": expected_seq}
            prev, expected_seq, length, after = row.hash, row.seq + 1, length + 1, row.seq
