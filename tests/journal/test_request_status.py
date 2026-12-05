"""Journal spec §3: every allowed move, and every other move refused."""

from __future__ import annotations

import pytest

from control_plane.journal.domain.status import (
    FINAL,
    IllegalRequestMove,
    allowed,
    move,
)
from control_plane.journal.domain.status import (
    RequestEvent as E,
)
from control_plane.journal.domain.status import (
    RequestStatus as S,
)

HAPPY = [
    (S.DRAFT, E.SUBMIT, S.SUBMITTED),
    (S.SUBMITTED, E.START_SEARCH, S.SEARCHING),
    (S.SEARCHING, E.FOUND, S.CANDIDATES_READY),
    (S.SEARCHING, E.NOTHING_FOUND, S.WATCHING),
    (S.WATCHING, E.WATCH_HIT, S.CANDIDATES_READY),
    (S.CANDIDATES_READY, E.PURCHASE, S.PURCHASING),
    (S.PURCHASING, E.SETTLED_ALL, S.FULFILLED),
    (S.PURCHASING, E.SETTLED_PART, S.PARTIALLY_FULFILLED),
    (S.PURCHASING, E.PAYMENT_CANCELLED, S.CANDIDATES_READY),  # the Guard's 313
    (S.PARTIALLY_FULFILLED, E.RESUME_WATCH, S.WATCHING),
    (S.WATCHING, E.EXPIRE, S.EXPIRED),
    (S.CANDIDATES_READY, E.REVISE, S.SEARCHING),  # a new revision restarts the search
]


@pytest.mark.parametrize(("start", "event", "end"), HAPPY)
def test_allowed_moves(start: S, event: E, end: S) -> None:
    assert move(start, event) is end


@pytest.mark.parametrize("start", [s for s in S if s not in FINAL and s is not S.PURCHASING])
def test_an_open_request_can_be_cancelled(start: S) -> None:
    assert move(start, E.CANCEL) is S.CANCELLED


def test_a_payment_in_the_guard_is_not_cancelled_from_the_journal() -> None:
    with pytest.raises(IllegalRequestMove):
        move(S.PURCHASING, E.CANCEL)


@pytest.mark.parametrize("final", sorted(FINAL))
def test_final_statuses_never_move(final: S) -> None:
    assert allowed(final) == []
    for event in E:
        with pytest.raises(IllegalRequestMove):
            move(final, event)


def test_every_pair_outside_the_table_is_refused() -> None:
    refused = 0
    for s in S:
        for e in E:
            if e not in allowed(s):
                refused += 1
                with pytest.raises(IllegalRequestMove):
                    move(s, e)
    assert refused > 100  # the table is small; everything else fails closed


def test_a_draft_is_not_searched_or_revised() -> None:
    assert set(allowed(S.DRAFT)) == {E.SUBMIT, E.CANCEL}


def test_the_queue_goes_by_priority_then_by_the_order_added() -> None:
    from control_plane.journal.domain.status import queue_key

    rows = [(2, "2026-12-01", 1), (4, "2026-12-03", 2), (2, "2026-11-30", 3), (4, "2026-12-02", 4)]
    assert [r[2] for r in sorted(rows, key=lambda r: queue_key(*r))] == [4, 2, 3, 1]


def test_a_line_is_bought_partly_then_fully() -> None:
    from control_plane.journal.domain.status import line_after_purchase

    assert line_after_purchase(10, 0, 4) == ("OPEN", 4)
    assert line_after_purchase(10, 4, 6) == ("BOUGHT", 10)
    assert line_after_purchase(10, 4, 9) == ("BOUGHT", 10)  # never more than asked
