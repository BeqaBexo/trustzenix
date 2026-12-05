"""What a payment means for the journal (ADR-0024 §5): the candidate, the line's bought quantity, the
request's status and its timeline. Called in the same
database transaction as the payment status it reflects."""

from __future__ import annotations

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane.guard.models import PaymentTransaction
from control_plane.journal import service
from control_plane.journal.domain.status import RequestEvent, RequestStatus, move
from control_plane.journal.models import Candidate, Request, RequestLine
from control_plane.money import fmt_gel

LIVE = (-1, 110, 120)
RETRYABLE = frozenset(
    {"rejected_by_user", "approval_expired", "max_wait_exceeded", "payment_declined", "limit_denied"}
)
EVENT_OF = {
    0: "purchase_paid",
    110: "purchase_needs_approval",
    120: "purchase_waiting",
    313: "purchase_cancelled",
}


async def line_of(s: AsyncSession, req: Request, line_no: int) -> RequestLine | None:
    if not line_no:
        return None
    query = select(RequestLine).where(
        RequestLine.request_id == req.id, RequestLine.revision == req.revision, RequestLine.line_no == line_no
    )
    return (await s.exec(query)).first()


async def remaining_qty(s: AsyncSession, req: Request, line_no: int) -> int:
    """Pieces still to buy for this line (or for the whole request when it has no lines)."""
    line = await line_of(s, req, line_no)
    if line is not None:
        return max(0, line.qty - line.qty_bought)
    wanted = int(req.criteria_json.get("request", {}).get("quantity") or 1)
    return max(0, wanted - await _paid_qty(s, req, 0))


async def _paid_qty(s: AsyncSession, req: Request, line_no: int) -> int:
    query = select(PaymentTransaction).where(
        PaymentTransaction.request_id == req.id,
        PaymentTransaction.line_no == line_no,
        PaymentTransaction.status == 0,
    )
    return sum(t.qty for t in (await s.exec(query)).all())


async def started(s: AsyncSession, req: Request, cand: Candidate, tx: PaymentTransaction) -> None:
    cand.status = "BUYING"
    req.status = move(RequestStatus(req.status), RequestEvent.PURCHASE)  # refused for a closed request
    await service.record(s, req, _actor(tx), tx.created_by, "purchase_started", _data(tx))


async def outcome(s: AsyncSession, tx: PaymentTransaction, actor: str, actor_id: str | None) -> None:
    """A status the Guard has just set: reflect it on the candidate, the line and the request."""
    req = await s.get(Request, tx.request_id)
    cand = await s.get(Candidate, tx.candidate_id)
    if req is None or cand is None:
        raise LookupError("the purchase's request or candidate is gone")
    if tx.status == 0:
        cand.status = "BOUGHT"
        line = await line_of(s, req, tx.line_no)
        if line is not None:
            line.qty_bought += tx.qty
            line.status = "DONE" if line.qty_bought >= line.qty else "PARTIAL"
    elif tx.status == 313:
        cand.status = "NEW" if tx.reason in RETRYABLE else "GONE"
        cand.reason = None if tx.reason in RETRYABLE else tx.reason
    if tx.status in EVENT_OF:
        await service.record(s, req, actor, actor_id, EVENT_OF[tx.status], _data(tx))
    await _settle_request(s, req)


async def _settle_request(s: AsyncSession, req: Request) -> None:
    """Nothing left with the Guard → fulfilled, partly fulfilled, or back to the candidates."""
    if RequestStatus(req.status) is not RequestStatus.PURCHASING:
        return
    open_ = select(PaymentTransaction).where(
        PaymentTransaction.request_id == req.id, col(PaymentTransaction.status).in_(LIVE)
    )
    if (await s.exec(open_)).first() is not None:
        return
    lines = (
        await s.exec(
            select(RequestLine).where(RequestLine.request_id == req.id, RequestLine.revision == req.revision)
        )
    ).all()
    if lines:
        done = all(ln.qty_bought >= ln.qty for ln in lines)
        some = any(ln.qty_bought > 0 for ln in lines)
    else:
        done = await remaining_qty(s, req, 0) == 0
        some = await _paid_qty(s, req, 0) > 0
    event = (
        RequestEvent.SETTLED_ALL
        if done
        else RequestEvent.SETTLED_PART
        if some
        else RequestEvent.PAYMENT_CANCELLED
    )
    req.status = move(RequestStatus(req.status), event)


def _actor(tx: PaymentTransaction) -> str:
    return "agent" if tx.initiated_by == "agent" else "user"


def _data(tx: PaymentTransaction) -> dict[str, str]:
    return {
        "tx": tx.id,
        "title": tx.title,
        "amount": fmt_gel(tx.amount_minor),
        "qty": str(tx.qty),
        "line": str(tx.line_no),
        "reason": tx.reason or "",
    }
