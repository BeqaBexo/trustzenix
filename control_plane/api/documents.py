"""Receipt documents API (ADR-0011): filtered list, statement (ამონაწერი), one document with integrity."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy import func
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, db, tenancy
from control_plane.config import Settings
from control_plane.context import get_context
from control_plane.errors import AppError, not_found
from control_plane.fx import rates as fx
from control_plane.models import AuditLog, ReceiptDocument, Tenant
from control_plane.money import to_major
from control_plane.receipts.service import canonical_hash, sync
from control_plane.security import Operator

router = APIRouter(prefix="/documents", tags=["receipts"], dependencies=[Operator])
Kind = Literal["payment", "refund", "verification"]
SIGN = {"payment": -1, "refund": 1, "verification": 0}
STATEMENT_MAX = 500
FULL_MAX = 100  # a statement with every receipt printed in full


@dataclass(frozen=True)
class Filters:
    """One filter set for the list, the statement and its CSV: type, period, seller, card."""

    kind: Kind | None = None
    start: date | None = None
    end: date | None = None
    seller: str | None = None
    card: str | None = None

    def apply(self, q: Any) -> Any:
        body = col(ReceiptDocument.doc_json)
        if self.kind:
            q = q.where(ReceiptDocument.kind == self.kind)
        if self.start:
            q = q.where(
                col(ReceiptDocument.operation_at) >= datetime.combine(self.start, time.min, clock.TBILISI)
            )
        if self.end:
            q = q.where(
                col(ReceiptDocument.operation_at)
                < datetime.combine(self.end, time.min, clock.TBILISI) + timedelta(days=1)
            )
        if self.seller:
            q = q.where(body["seller"]["id"].astext == self.seller)
        if self.card:
            q = q.where(body["method"]["card"].astext == self.card)
        return q


def filters(
    kind: Kind | None = None,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    seller: Annotated[str | None, Query(pattern=r"^[a-z0-9_]{1,64}$")] = None,
    card: Annotated[str | None, Query(pattern=r"^[•*0-9 ]{4,24}$")] = None,
) -> Filters:
    if start and end and start > end:
        raise AppError(422, "invalid_period", "'from' must not be after 'to'")
    return Filters(kind, start, end, seller, card)


FilterDep = Annotated[Filters, Depends(filters)]


@router.get("")
async def documents(f: FilterDep, limit: Annotated[int, Query(ge=1, le=200)] = 100) -> dict[str, Any]:
    async with db.session_scope() as s:
        await sync(s, get_context().settings)
    async with db.session_scope() as s:
        q = f.apply(select(ReceiptDocument)).order_by(col(ReceiptDocument.seq).desc()).limit(limit)
        rows = (await s.exec(q)).all()
        sums = f.apply(
            select(ReceiptDocument.kind, func.count(), func.sum(ReceiptDocument.amount_minor)).group_by(
                ReceiptDocument.kind
            )
        )
        by_kind = {k: (n, int(total or 0)) for k, n, total in (await s.exec(sums)).all()}
        return {"items": [_summary(r) for r in rows], "totals": _totals(by_kind), "facets": await _facets(s)}


def _totals(by_kind: dict[str, tuple[int, int]]) -> dict[str, Any]:
    """Totals over everything the filters match (not just the page): charged, refunded, net."""
    charged, refunded = by_kind.get("payment", (0, 0))[1], by_kind.get("refund", (0, 0))[1]
    return {
        "count": sum(n for n, _ in by_kind.values()),
        "charged": str(to_major(charged)),
        "refunded": str(to_major(refunded)),
        "net": str(to_major(charged - refunded)),
        "currency": "GEL",
    }


@router.get("/statement")
async def statement(f: FilterDep, full: bool = False) -> dict[str, Any]:
    """Statement (ამონაწერი) for the filters: every receipt, the totals, optionally each one in full."""
    settings = get_context().settings
    async with db.session_scope() as s:
        await sync(s, settings)
    async with db.session_scope() as s:
        q = f.apply(select(ReceiptDocument)).order_by(
            col(ReceiptDocument.operation_at), col(ReceiptDocument.seq)
        )
        rows = (await s.exec(q.limit(STATEMENT_MAX + 1))).all()
        if len(rows) > STATEMENT_MAX or (full and len(rows) > FULL_MAX):
            raise AppError(422, "statement_too_large", "narrow the period or filters")
        anchors = await _anchors(s, [r.number for r in rows]) if full else {}
        tenant = await s.get(Tenant, tenancy.require())
        docs = [(r, _integrity(r, anchors.get(r.number))) for r in rows]
    by_kind: dict[str, tuple[int, int]] = {}
    for r, _ in docs:
        n, total = by_kind.get(r.kind, (0, 0))
        by_kind[r.kind] = (n + 1, total + r.amount_minor)
    return {
        "generated_at": clock.now(),
        "period": {"from": f.start, "to": f.end},
        "filters": {"kind": f.kind, "seller": f.seller, "card": f.card},
        "payer": {
            "name_ka": tenant.business_ka or tenant.business if tenant else None,
            "name_en": tenant.business if tenant else None,
            "representative": tenant.person if tenant else None,
        },
        "items": [
            {**_summary(r), "hash": i["hash"], "card": (r.doc_json.get("method") or {}).get("card")}
            for r, i in docs
        ],
        "totals": _totals(by_kind),
        "documents": [await _view(r, i, settings) for r, i in docs] if full else [],
    }


@router.get("/{number}")
async def document(number: Annotated[str, Path(pattern=r"^[A-Z]{2,5}-\d{4}-\d{6}$")]) -> dict[str, Any]:
    settings = get_context().settings
    async with db.session_scope() as s:
        await sync(s, settings)
    async with db.session_scope() as s:
        doc = (await s.exec(select(ReceiptDocument).where(ReceiptDocument.number == number))).first()
        if doc is None:
            raise not_found("document")
        integrity = _integrity(doc, (await _anchors(s, [number])).get(number))
    return await _view(doc, integrity, settings)  # NBG rates are fetched outside any DB transaction


async def _anchors(s: AsyncSession, numbers: list[str]) -> dict[str, int]:
    """Audit-chain seq of each document's `receipt.issued` record."""
    if not numbers:
        return {}
    num = col(AuditLog.payload_json)["number"].astext
    q = select(num, AuditLog.seq).where(AuditLog.event == "receipt.issued", num.in_(numbers))
    return {n: seq for n, seq in (await s.exec(q)).all()}


def _integrity(doc: ReceiptDocument, audit_seq: int | None) -> dict[str, Any]:
    return {
        "hash": doc.doc_hash,
        "valid": canonical_hash(doc.doc_json) == doc.doc_hash,
        "audit_seq": audit_seq,
    }


async def _view(doc: ReceiptDocument, integrity: dict[str, Any], settings: Settings) -> dict[str, Any]:
    rates = await fx.rates_for(settings, clock.local(doc.operation_at).date())
    gel = to_major(doc.amount_minor)
    return {
        "document": doc.doc_json,
        "run_id": doc.run_id,
        "integrity": integrity,
        "equivalents": [
            {
                "code": r.code,
                "amount": str(fx.equivalent(gel, r)),
                "rate": str(r.rate.quantize(Decimal("0.0001"))),
                "quantity": r.quantity,
                "rate_date": r.rate_date,
                "source": "NBG",
            }
            for r in rates
        ],
    }


async def _facets(s: AsyncSession) -> dict[str, Any]:
    """The sellers and cards that appear on any receipt — the filter options."""
    body = col(ReceiptDocument.doc_json)
    sid, ka, en = (
        body["seller"]["id"].astext,
        body["seller"]["name_ka"].astext,
        body["seller"]["name_en"].astext,
    )
    sellers = (await s.exec(select(sid, ka, en).where(sid.is_not(None)).distinct())).all()
    card = body["method"]["card"].astext
    cards = (await s.exec(select(card).where(card.is_not(None)).distinct())).all()
    return {
        "sellers": [{"id": i, "ka": k, "en": e} for i, k, e in sorted(sellers)],
        "cards": sorted(c for c in cards),
    }


def _summary(r: ReceiptDocument) -> dict[str, Any]:
    d = r.doc_json
    seller = d.get("seller") or {}
    return {
        "number": r.number,
        "kind": r.kind,
        "amount": str(to_major(r.amount_minor)),
        "sign": SIGN[r.kind],
        "operation_at": r.operation_at,
        "run_id": r.run_id,
        "seller": {"id": seller.get("id"), "ka": seller.get("name_ka"), "en": seller.get("name_en")}
        if seller
        else None,
        "categories": (d.get("purpose") or {}).get("categories", []),
    }
