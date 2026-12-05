"""Audit Log, verification and receipts (spec §7, §8)."""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Response
from fastapi.encoders import jsonable_encoder
from sqlmodel import col, select

from control_plane import clock, db
from control_plane.audit import chain, pdf, receipt
from control_plane.models import AuditLog
from control_plane.security import Operator

router = APIRouter(tags=["audit"], dependencies=[Operator])


@router.get("/audit")
async def audit(before: int = 0, limit: int = 50, run_id: str | None = None) -> dict:
    """Newest first; page with `before=<seq>`."""
    async with db.session_scope() as s:
        q = select(AuditLog)
        if run_id:
            q = q.where(AuditLog.run_id == run_id)
        if before:
            q = q.where(col(AuditLog.seq) < before)
        rows = (await s.exec(q.order_by(col(AuditLog.seq).desc()).limit(min(max(limit, 1), 200)))).all()
        return {
            "items": [
                {
                    "seq": r.seq,
                    "t": clock.local(r.ts).strftime("%H:%M:%S"),
                    "ts": r.ts,
                    "actor": r.actor,
                    "event": r.event,
                    "run_id": r.run_id,
                    "payload": r.payload_json,
                    "hash": r.hash[:12],
                }
                for r in rows
            ]
        }


@router.get("/audit/verify")
async def verify() -> dict:
    async with db.session_scope() as s:
        return await chain.verify(s)


@router.get("/receipts/{run_id}", response_model=None)
async def get_receipt(
    run_id: str, format: Literal["json", "pdf"] = "json", lang: Literal["ka", "en"] = "ka"
) -> dict | Response:
    """The explanation receipt as JSON, or `?format=pdf` rendered on the server (spec §8, ADR-0017)."""
    async with db.session_scope() as s:
        body = await receipt.build(s, run_id)
    if format == "json":
        return body
    content = await asyncio.to_thread(pdf.receipt, jsonable_encoder(body), lang, _stamp())
    return pdf_response(content, f"trustzenix-receipt-{run_id}.pdf")


def _stamp() -> str:
    return clock.local(clock.now()).strftime("%Y-%m-%d %H:%M")


def pdf_response(content: bytes, filename: str) -> Response:
    return Response(
        content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
