"""A request's life (Journal spec §3). Separate from payment statuses (0/110/120/313): a request says *what we
want*, a transaction says *how we paid*; one request may have several transactions.

Every move not in the table is refused (fail closed). Final: FULFILLED, EXPIRED, CANCELLED.
"""

from __future__ import annotations

from enum import StrEnum


class RequestStatus(StrEnum):
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    SEARCHING = "SEARCHING"
    CANDIDATES_READY = "CANDIDATES_READY"
    WATCHING = "WATCHING"
    PURCHASING = "PURCHASING"
    PARTIALLY_FULFILLED = "PARTIALLY_FULFILLED"
    FULFILLED = "FULFILLED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


class RequestEvent(StrEnum):
    SUBMIT = "submit"  # author: validation passed
    START_SEARCH = "start_search"  # system, right after submit or a new revision
    FOUND = "found"  # agent: candidates exist
    NOTHING_FOUND = "nothing_found"  # agent: keep watching
    WATCH_HIT = "watch_hit"  # agent: a new offer matches
    PURCHASE = "purchase"  # auto-buy or the user's choice → the Guard
    SETTLED_ALL = "settled_all"
    SETTLED_PART = "settled_part"
    PAYMENT_CANCELLED = "payment_cancelled"  # the Guard's 313: back to the candidates
    RESUME_WATCH = "resume_watch"  # partially fulfilled: keep searching for the rest
    REVISE = "revise"  # a confirmed request changed: a new revision, the search starts again
    EXPIRE = "expire"
    CANCEL = "cancel"


FINAL = frozenset({RequestStatus.FULFILLED, RequestStatus.EXPIRED, RequestStatus.CANCELLED})
_OPEN = frozenset(set(RequestStatus) - FINAL)
_REVISABLE = frozenset(
    {
        RequestStatus.SUBMITTED,
        RequestStatus.SEARCHING,
        RequestStatus.CANDIDATES_READY,
        RequestStatus.WATCHING,
        RequestStatus.PARTIALLY_FULFILLED,
    }
)

S, E = RequestStatus, RequestEvent
_MOVES: dict[tuple[RequestStatus, RequestEvent], RequestStatus] = {
    (S.DRAFT, E.SUBMIT): S.SUBMITTED,
    (S.SUBMITTED, E.START_SEARCH): S.SEARCHING,
    (S.SEARCHING, E.FOUND): S.CANDIDATES_READY,
    (S.SEARCHING, E.NOTHING_FOUND): S.WATCHING,
    (S.WATCHING, E.WATCH_HIT): S.CANDIDATES_READY,
    (S.CANDIDATES_READY, E.PURCHASE): S.PURCHASING,
    (S.PURCHASING, E.PURCHASE): S.PURCHASING,  # another line of a list while one is still with the Guard
    (S.PARTIALLY_FULFILLED, E.PURCHASE): S.PURCHASING,  # the next line (ADR-0024: one payment per line)
    (S.PURCHASING, E.SETTLED_ALL): S.FULFILLED,
    (S.PURCHASING, E.SETTLED_PART): S.PARTIALLY_FULFILLED,
    (S.PURCHASING, E.PAYMENT_CANCELLED): S.CANDIDATES_READY,
    (S.PARTIALLY_FULFILLED, E.RESUME_WATCH): S.WATCHING,
    (S.PARTIALLY_FULFILLED, E.SETTLED_ALL): S.FULFILLED,
    (S.WATCHING, E.EXPIRE): S.EXPIRED,
    (S.CANDIDATES_READY, E.EXPIRE): S.EXPIRED,
    (S.PARTIALLY_FULFILLED, E.EXPIRE): S.EXPIRED,
}
_MOVES |= {
    (s, E.CANCEL): S.CANCELLED for s in _OPEN if s is not S.PURCHASING
}  # a payment in the Guard ends first
_MOVES |= {(s, E.REVISE): S.SEARCHING for s in _REVISABLE}


class IllegalRequestMove(ValueError):
    def __init__(self, status: RequestStatus, event: RequestEvent) -> None:
        super().__init__(f"{event} is not allowed in {status}")
        self.status, self.event = status, event


def move(status: RequestStatus, event: RequestEvent) -> RequestStatus:
    try:
        return _MOVES[(status, event)]
    except KeyError:
        raise IllegalRequestMove(status, event) from None


def allowed(status: RequestStatus) -> list[RequestEvent]:
    """What can happen next (the UI shows only these actions)."""
    return [e for (s, e) in _MOVES if s is status]


def queue_key(priority: int, created_at: object, request_id: int) -> tuple[int, object, int]:
    """The agent's order: the most urgent first; on a tie, the one added first (user's rule)."""
    return (-priority, created_at, request_id)


def line_after_purchase(qty: int, qty_bought: int, bought_now: int) -> tuple[str, int]:
    """A line's status and bought quantity after a purchase; the agent then moves on to the next open line."""
    if bought_now <= 0:
        raise ValueError("a purchase buys at least one")
    total = min(qty, qty_bought + bought_now)
    return ("BOUGHT" if total >= qty else "OPEN"), total
