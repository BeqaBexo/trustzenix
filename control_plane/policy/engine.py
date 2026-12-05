"""Policy Engine (spec §10.4): strictest result wins; an exception inside a check means deny."""

from __future__ import annotations

import logging

from control_plane.policy.checks import CHECKS
from control_plane.policy.risk import MANDATORY_APPROVAL_RISK, risk_score
from control_plane.policy.types import CheckResult, Decision, PolicyInput, PolicyResult

log = logging.getLogger(__name__)

# Which layer gets the credit when several checks deny: integrity and manipulation defences first,
# business limits last (a whisper attack that is also over budget was stopped by Decision Binding).
ATTRIBUTION = (
    "mandate_valid",
    "chain_integrity",
    "merchant_allowed",
    "rail",
    "price_integrity",
    "decision_binding",
    "category_allowed",
    "constraints",
    "amount_limits",
)


def _run(check, p: PolicyInput) -> CheckResult:
    try:
        return check(p)
    except Exception:  # fail closed: any bug or bad data is a deny, never a pass
        log.exception("policy check %s raised", check.__name__)
        return CheckResult(check.__name__, "fail", "check_error", "check raised an error (fail closed)")


def evaluate(p: PolicyInput) -> PolicyResult:
    checks = [_run(check, p) for check in CHECKS]
    try:
        risk, factors = risk_score(p)
    except Exception:
        log.exception("risk scoring raised")
        risk, factors = 100, ["risk_error"]
    denied = [c for c in checks if c.status == "fail"]
    decision: Decision = "allow"
    if denied:
        decision = "deny"
    elif any(c.status == "needs_approval" for c in checks) or risk >= MANDATORY_APPROVAL_RISK:
        decision = "needs_approval"
    return PolicyResult(
        decision=decision,
        checks=checks,
        risk_score=risk,
        risk_factors=factors,
        blocked_by=min((c.id for c in denied), key=_rank) if denied else None,
        also_denied=sorted((c.id for c in denied), key=_rank)[1:],
    )


def _rank(check_id: str) -> int:
    return ATTRIBUTION.index(check_id) if check_id in ATTRIBUTION else len(ATTRIBUTION)
