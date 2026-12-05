"""Receipt documents (ADR-0011).

One document per money operation — a captured purchase, a refund, a card check — numbered
`<prefix>-<year>-<seq>` and frozen at issue: its canonical JSON is hashed (sha256) and the hash goes into
the audit chain in the same transaction. Documents are issued idempotently (unique kind+source), so
`sync()` can run on every read without ever duplicating or renumbering anything.

Legal framing: this is the payer-side *payment confirmation*. The tax document (VAT invoice / fiscal
receipt) is the seller's to issue; every document says so.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, tenancy
from control_plane.audit import chain
from control_plane.config import Settings
from control_plane.models import (
    Approval,
    Cart,
    Delivery,
    Mandate,
    Merchant,
    Payment,
    ReceiptDocument,
    Refund,
    Run,
    Tenant,
)
from control_plane.money import to_major, to_minor

FINAL_PURCHASE = ("Succeeded", "PartialReturned", "Returned")


def _m(minor: int) -> str:
    return str(to_major(minor))


def canonical_hash(doc: dict[str, Any]) -> str:
    raw = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


async def sync(s: AsyncSession, settings: Settings) -> int:
    """Issue documents for finished money operations that have none yet. Returns how many were issued."""
    await s.execute(text("SELECT pg_advisory_xact_lock(hashtext('receipt_documents'))"))
    have = {
        (k, sid) for k, sid in (await s.exec(select(ReceiptDocument.kind, ReceiptDocument.source_id))).all()
    }
    issued = 0
    payments = (await s.exec(select(Payment).order_by(col(Payment.created_at)))).all()
    for p in payments:
        if p.purpose == "purchase" and p.status in FINAL_PURCHASE and p.confirmed_minor > 0:
            if ("payment", p.id) not in have:
                await _issue(
                    s,
                    settings,
                    "payment",
                    p.id,
                    p.run_id,
                    p.confirmed_minor,
                    p.updated_at,
                    await _purchase_doc(s, p),
                )
                issued += 1
        elif p.purpose == "card_binding" and p.status == "Returned" and ("verification", p.id) not in have:
            await _issue(
                s,
                settings,
                "verification",
                p.id,
                None,
                p.amount_minor,
                p.updated_at,
                await _verification_doc(s, p),
            )
            issued += 1
    refunds = (
        await s.exec(select(Refund).where(Refund.status == "completed").order_by(col(Refund.created_at)))
    ).all()
    for r in refunds:
        if ("refund", r.id) not in have:
            p = await s.get(Payment, r.payment_id)
            if p:
                await _issue(
                    s,
                    settings,
                    "refund",
                    r.id,
                    p.run_id,
                    r.amount_minor,
                    r.created_at,
                    await _refund_doc(s, p, r),
                )
                issued += 1
    return issued


async def _issue(
    s: AsyncSession,
    settings: Settings,
    kind: str,
    source_id: str,
    run_id: str | None,
    amount_minor: int,
    at: datetime,
    body: dict[str, Any],
) -> None:
    year = clock.local(at).year
    n = (
        await s.exec(
            select(ReceiptDocument).where(
                col(ReceiptDocument.number).like(f"{settings.receipt_prefix}-{year}-%")
            )
        )
    ).all()
    number = f"{settings.receipt_prefix}-{year}-{len(n) + 1:06d}"
    doc = {"number": number, "kind": kind, "operation_at": at, "issued_at": clock.now(), **body}
    doc_hash = canonical_hash(doc)
    s.add(
        ReceiptDocument(
            number=number,
            kind=kind,
            source_id=source_id,
            run_id=run_id,
            amount_minor=amount_minor,
            operation_at=at,
            doc_json=json.loads(json.dumps(doc, ensure_ascii=False, default=str)),
            doc_hash=doc_hash,
        )
    )
    await chain.append(
        s, "system", "receipt.issued", {"number": number, "kind": kind, "hash": doc_hash}, run_id=run_id
    )


async def _parties(s: AsyncSession, merchant_id: str | None, payee: str | None) -> dict[str, Any]:
    tenant = await s.get(Tenant, tenancy.require())
    merchant = await s.get(Merchant, merchant_id) if merchant_id else None
    return {
        "payer": {
            "name_ka": tenant.business_ka or tenant.business if tenant else None,
            "name_en": tenant.business if tenant else None,
            "representative": tenant.person if tenant else None,
        },
        "seller": {
            "id": merchant_id,
            "name_ka": merchant.name_ka if merchant else None,
            "name_en": merchant.name_en if merchant else None,
            "iban": payee,
        }
        if merchant_id
        else None,
    }


async def _purchase_doc(s: AsyncSession, p: Payment) -> dict[str, Any]:
    run = await s.get(Run, p.run_id) if p.run_id else None
    cart = await s.get(Cart, p.cart_id) if p.cart_id else None
    mandate = (
        (
            await s.exec(
                select(Mandate).where(Mandate.id == run.mandate_id, Mandate.version == run.mandate_version)
            )
        ).first()
        if run
        else None
    )
    approval = (
        (
            await s.exec(select(Approval).where(Approval.cart_id == cart.id, Approval.status == "approved"))
        ).first()
        if cart
        else None
    )
    delivery = (await s.exec(select(Delivery).where(Delivery.payment_id == p.id))).first()
    delivered = {d["sku"]: int(d["qty"]) for d in (delivery.delivered_json if delivery else [])}
    lines = []
    for line in cart.body_json["lines"] if cart else []:
        qty = delivered.get(line["sku"], line["qty"]) if delivery else line["qty"]
        unit = line["unit_price"]
        lines.append(
            {
                "sku": line["sku"],
                "title": line["title"],
                "category": line["category"],
                "ordered": line["qty"],
                "qty": qty,
                "unit_price": unit,
                "sum": _m(int(qty) * to_minor(unit)),
            }
        )
    return {
        **(await _parties(s, cart.merchant_id if cart else None, cart.payee if cart else None)),
        "purpose": {
            "categories": sorted({ln["category"] for ln in lines}),
            "request": run.request_text if run else None,
            "order_id": p.order_id,
        },
        "lines": lines,
        "amounts": {
            "currency": "GEL",
            "held": _m(p.amount_minor),
            "charged": _m(p.confirmed_minor),
            "released": _m(max(p.amount_minor - p.confirmed_minor, 0)),
        },
        "method": {
            "card": mandate.card_mask if mandate else None,
            "rail": p.provider,
            "bank_ref": _mask(p.pay_id),
            "payment_ref": p.merchant_payment_id,
        },
        "authorization": {
            "initiated_by": "agent",
            "mandate": f"{mandate.id} v{mandate.version}" if mandate else None,
            "approved": approval is not None,
            "approval_channel": approval.channel if approval else None,
            "approved_at": approval.decided_at if approval else None,
        },
        "delivery": {"verdict": delivery.verdict, "confirmed_at": delivery.created_at} if delivery else None,
    }


async def _refund_doc(s: AsyncSession, p: Payment, r: Refund) -> dict[str, Any]:
    cart = await s.get(Cart, p.cart_id) if p.cart_id else None
    original = (
        await s.exec(
            select(ReceiptDocument).where(
                ReceiptDocument.kind == "payment", ReceiptDocument.source_id == p.id
            )
        )
    ).first()
    return {
        **(await _parties(s, cart.merchant_id if cart else None, cart.payee if cart else None)),
        "purpose": {
            "reason": r.reason,
            "order_id": p.order_id,
            "original_receipt": original.number if original else None,
        },
        "lines": [],
        "amounts": {"currency": "GEL", "refunded": _m(r.amount_minor)},
        "method": {"rail": p.provider, "bank_ref": _mask(p.pay_id), "payment_ref": p.merchant_payment_id},
        "authorization": {"initiated_by": "human"},
    }


async def _verification_doc(s: AsyncSession, p: Payment) -> dict[str, Any]:
    mandate = (
        (await s.exec(select(Mandate).where(Mandate.id == p.mandate_id))).first() if p.mandate_id else None
    )
    return {
        **(await _parties(s, None, None)),
        "purpose": {"verification": True},
        "lines": [],
        "amounts": {"currency": "GEL", "charged": _m(p.amount_minor), "returned": _m(p.returned_minor)},
        "method": {
            "card": mandate.card_mask if mandate else None,
            "rail": p.provider,
            "bank_ref": _mask(p.pay_id),
        },
        "authorization": {"initiated_by": "human"},
    }


def _mask(ref: str | None) -> str | None:
    return None if not ref else ("•••• " + ref[-6:] if len(ref) > 6 else ref)
