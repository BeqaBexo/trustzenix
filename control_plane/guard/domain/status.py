"""The transaction status machine (spec v2.1 §7).

Public codes: 0 paid · 110 needs approval · 120 waiting for the global limit · 313 cancelled (final + reason).
Every move not in the table is refused: an unknown state never turns into a payment (fail closed).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum, StrEnum


class Status(IntEnum):
    NEW = -1  # internal only: checked, not yet decided
    PAID = 0
    NEEDS_APPROVAL = 110
    WAITING_GLOBAL_LIMIT = 120
    CANCELLED = 313


FINAL = frozenset({Status.PAID, Status.CANCELLED})


class Event(StrEnum):
    WITHIN_LIMITS = "within_limits"  # all limits hold (after re-validation when retried)
    INDUSTRY_LIMIT_EXCEEDED = "industry_limit_exceeded"  # industry / category / transaction limit → approval
    GLOBAL_LIMIT_EXCEEDED = "global_limit_exceeded"  # the company-wide limit → wait
    LIMIT_DENIED = "limit_denied"  # a DENY limit (e.g. monthly)
    APPROVED = "approved"  # approved and re-validation passed
    REJECTED = "rejected"
    APPROVAL_EXPIRED = "approval_expired"
    REVALIDATION_FAILED = "revalidation_failed"
    SIGNAL_LOST = "signal_lost"
    LOT_CLOSED = "lot_closed"
    MAX_WAIT_EXCEEDED = "max_wait_exceeded"
    PAYMENT_DECLINED = "payment_declined"
    KILL_SWITCH = "kill_switch"


class Reason(StrEnum):
    """Why a transaction ended in 313 (spec v2.1 §7.1); shown to people through the locale files."""

    REJECTED_BY_USER = "rejected_by_user"
    APPROVAL_EXPIRED = "approval_expired"
    REVALIDATION_FAILED = "revalidation_failed"
    SIGNAL_LOST = "signal_lost"
    LOT_CLOSED = "lot_closed"
    MAX_WAIT_EXCEEDED = "max_wait_exceeded"
    PAYMENT_DECLINED = "payment_declined"
    KILL_SWITCH = "kill_switch"
    LIMIT_DENIED = "limit_denied"


class IllegalTransition(ValueError):
    def __init__(self, status: Status, event: Event) -> None:
        super().__init__(f"{event} is not allowed in status {int(status)}")
        self.status, self.event = status, event


@dataclass(frozen=True)
class Moved:
    status: Status
    reason: Reason | None = None


_CANCEL = {
    Event.REJECTED: Reason.REJECTED_BY_USER,
    Event.APPROVAL_EXPIRED: Reason.APPROVAL_EXPIRED,
    Event.REVALIDATION_FAILED: Reason.REVALIDATION_FAILED,
    Event.SIGNAL_LOST: Reason.SIGNAL_LOST,
    Event.LOT_CLOSED: Reason.LOT_CLOSED,
    Event.MAX_WAIT_EXCEEDED: Reason.MAX_WAIT_EXCEEDED,
    Event.PAYMENT_DECLINED: Reason.PAYMENT_DECLINED,
    Event.KILL_SWITCH: Reason.KILL_SWITCH,
    Event.LIMIT_DENIED: Reason.LIMIT_DENIED,
}
_LIMIT_RESULT = {
    Event.WITHIN_LIMITS: Status.PAID,
    Event.INDUSTRY_LIMIT_EXCEEDED: Status.NEEDS_APPROVAL,
}
_ALLOWED: dict[Status, frozenset[Event]] = {
    Status.NEW: frozenset(
        {
            Event.WITHIN_LIMITS,
            Event.INDUSTRY_LIMIT_EXCEEDED,
            Event.GLOBAL_LIMIT_EXCEEDED,
            Event.LIMIT_DENIED,
            Event.REVALIDATION_FAILED,  # the price moved past the tolerance before the first check (ADR-0024)
            Event.SIGNAL_LOST,
            Event.LOT_CLOSED,
            Event.PAYMENT_DECLINED,
            Event.KILL_SWITCH,
        }
    ),
    Status.NEEDS_APPROVAL: frozenset(
        {
            Event.APPROVED,
            Event.REJECTED,
            Event.APPROVAL_EXPIRED,
            Event.REVALIDATION_FAILED,
            Event.SIGNAL_LOST,
            Event.LOT_CLOSED,
            Event.PAYMENT_DECLINED,
            Event.KILL_SWITCH,
        }
    ),
    Status.WAITING_GLOBAL_LIMIT: frozenset(
        {
            Event.WITHIN_LIMITS,  # released, re-validated, all limits hold
            Event.INDUSTRY_LIMIT_EXCEEDED,  # released, but the industry limit now asks for approval
            Event.LIMIT_DENIED,
            Event.MAX_WAIT_EXCEEDED,
            Event.REVALIDATION_FAILED,
            Event.SIGNAL_LOST,
            Event.LOT_CLOSED,
            Event.PAYMENT_DECLINED,
            Event.KILL_SWITCH,
        }
    ),
}


def transition(status: Status, event: Event) -> Moved:
    """The next status, or IllegalTransition. Final statuses (0, 313) never move."""
    if event not in _ALLOWED.get(status, frozenset()):
        raise IllegalTransition(status, event)
    if event in _CANCEL:
        return Moved(Status.CANCELLED, _CANCEL[event])
    if event is Event.APPROVED:
        return Moved(Status.PAID)
    if event is Event.GLOBAL_LIMIT_EXCEEDED:
        return Moved(Status.WAITING_GLOBAL_LIMIT)
    return Moved(_LIMIT_RESULT[event])


class Revalidation(StrEnum):
    OK = "OK"
    REDUCED = "REDUCED"
    FAILED = "FAILED"


def revalidated_amount(original_minor: int, fresh_minor: int) -> tuple[Revalidation, int]:
    """Re-validation keeps or lowers the amount, never raises it (v2.1 §7.3); a raise is a new transaction."""
    if fresh_minor <= 0 or fresh_minor > original_minor:
        return Revalidation.FAILED, 0
    return (Revalidation.OK if fresh_minor == original_minor else Revalidation.REDUCED), fresh_minor
