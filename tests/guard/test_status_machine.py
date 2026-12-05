"""Spec v2.1 §7: public status codes 0 / 110 / 120 / 313 and the only moves between them."""

from __future__ import annotations

import pytest

from control_plane.guard.domain.status import (
    Event,
    IllegalTransition,
    Reason,
    Revalidation,
    Status,
    revalidated_amount,
    transition,
)


@pytest.mark.parametrize(
    ("start", "event", "end"),
    [
        (Status.NEW, Event.WITHIN_LIMITS, Status.PAID),
        (Status.NEW, Event.INDUSTRY_LIMIT_EXCEEDED, Status.NEEDS_APPROVAL),
        (Status.NEW, Event.GLOBAL_LIMIT_EXCEEDED, Status.WAITING_GLOBAL_LIMIT),
        (Status.NEEDS_APPROVAL, Event.APPROVED, Status.PAID),
        (Status.WAITING_GLOBAL_LIMIT, Event.WITHIN_LIMITS, Status.PAID),
        (Status.WAITING_GLOBAL_LIMIT, Event.INDUSTRY_LIMIT_EXCEEDED, Status.NEEDS_APPROVAL),
    ],
)
def test_allowed_moves(start: Status, event: Event, end: Status) -> None:
    assert transition(start, event).status == end


@pytest.mark.parametrize(
    ("start", "event", "reason"),
    [
        (Status.NEEDS_APPROVAL, Event.REJECTED, Reason.REJECTED_BY_USER),
        (Status.NEEDS_APPROVAL, Event.APPROVAL_EXPIRED, Reason.APPROVAL_EXPIRED),
        (Status.NEEDS_APPROVAL, Event.REVALIDATION_FAILED, Reason.REVALIDATION_FAILED),
        (Status.WAITING_GLOBAL_LIMIT, Event.MAX_WAIT_EXCEEDED, Reason.MAX_WAIT_EXCEEDED),
        (Status.NEW, Event.PAYMENT_DECLINED, Reason.PAYMENT_DECLINED),
        (Status.NEW, Event.LIMIT_DENIED, Reason.LIMIT_DENIED),
        (Status.NEW, Event.REVALIDATION_FAILED, Reason.REVALIDATION_FAILED),
    ],
)
def test_cancellations_carry_their_reason(start: Status, event: Event, reason: Reason) -> None:
    moved = transition(start, event)
    assert (moved.status, moved.reason) == (Status.CANCELLED, reason)


@pytest.mark.parametrize("start", [Status.NEW, Status.NEEDS_APPROVAL, Status.WAITING_GLOBAL_LIMIT])
def test_the_kill_switch_cancels_from_any_open_status(start: Status) -> None:
    moved = transition(start, Event.KILL_SWITCH)
    assert (moved.status, moved.reason) == (Status.CANCELLED, Reason.KILL_SWITCH)


@pytest.mark.parametrize(
    ("start", "event"),
    [
        (Status.PAID, Event.KILL_SWITCH),  # final
        (Status.CANCELLED, Event.APPROVED),  # final
        (Status.NEW, Event.APPROVED),  # nothing to approve yet
        (Status.WAITING_GLOBAL_LIMIT, Event.APPROVED),  # 120 is not an approval
        (Status.NEEDS_APPROVAL, Event.GLOBAL_LIMIT_EXCEEDED),
    ],
)
def test_every_other_move_is_refused(start: Status, event: Event) -> None:
    with pytest.raises(IllegalTransition):
        transition(start, event)


def test_public_codes_are_the_spec_numbers() -> None:
    assert [
        int(s) for s in (Status.PAID, Status.NEEDS_APPROVAL, Status.WAITING_GLOBAL_LIMIT, Status.CANCELLED)
    ] == [
        0,
        110,
        120,
        313,
    ]


def test_revalidation_never_raises_the_amount() -> None:
    assert revalidated_amount(50_000, 50_000) == (Revalidation.OK, 50_000)
    assert revalidated_amount(50_000, 42_000) == (Revalidation.REDUCED, 42_000)
    assert revalidated_amount(50_000, 50_001) == (Revalidation.FAILED, 0)  # a raise needs a new transaction
    assert revalidated_amount(50_000, 0) == (Revalidation.FAILED, 0)
