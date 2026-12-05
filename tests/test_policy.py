"""Policy Engine unit tests (spec §12.1): pass, boundary and fail for every check. No LLM, no DB."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from control_plane.mandates.schema import Constraints
from control_plane.policy import checks
from control_plane.policy.engine import evaluate
from control_plane.policy.types import SpendState
from tests import factories as f


def _status(result_list, check_id):
    return next(c for c in result_list if c.id == check_id)


def test_happy_path_340_needs_approval_only_for_amount() -> None:
    result = evaluate(f.policy_input())
    assert result.decision == "needs_approval"
    assert [c.id for c in result.checks if c.status != "pass"] == ["amount_limits"]
    assert _status(result.checks, "amount_limits").code == "over_approval_threshold"


# 1 · mandate_valid ───────────────────────────────────────────────────────────
def test_mandate_valid_pass() -> None:
    assert checks.mandate_valid(f.policy_input()).status == "pass"


@pytest.mark.parametrize("status", ["revoked", "superseded", "pending_card"])
def test_mandate_valid_not_active(status: str) -> None:
    p = f.policy_input(mandate_state=f.mandate_state(status=status))
    assert checks.mandate_valid(p).code == "mandate_not_active"


def test_mandate_valid_boundary_last_second_of_validity() -> None:
    p = f.policy_input()
    end = p.mandate.body.terms.valid_until
    assert checks.mandate_valid(replace(p, now=end)).status == "pass"
    assert checks.mandate_valid(replace(p, now=end + timedelta(seconds=1))).code == "mandate_expired"


def test_mandate_valid_tampered_body_fails_signature() -> None:
    """A7: monthly_cap 900 → 9000 directly in the DB."""
    good = f.mandate_state()
    tampered_body = f.mandate(
        limits=good.body.terms.limits.model_copy(update={"monthly_cap": Decimal("9000.00")})
    )
    tampered = replace(good, body=tampered_body)
    assert checks.mandate_valid(f.policy_input(mandate_state=tampered)).status == "fail"


def test_mandate_valid_kill_switch() -> None:
    assert checks.mandate_valid(f.policy_input(kill_switch_engaged=True)).code == "kill_switch"


# 2 · chain_integrity ─────────────────────────────────────────────────────────
def test_chain_pass() -> None:
    assert checks.chain_integrity(f.policy_input()).status == "pass"


def test_chain_cart_hash_mismatch() -> None:
    p = f.policy_input()
    assert (
        checks.chain_integrity(replace(p, cart=replace(p.cart, cart_hash="sha256:00"))).code
        == "cart_hash_mismatch"
    )


def test_chain_intent_from_other_mandate() -> None:
    p = f.policy_input()
    other = f.mandate_state(f.mandate(source_text="different rules"))
    assert checks.chain_integrity(replace(p, mandate=other)).code == "intent_parent_mismatch"


def test_chain_quote_signed_by_wrong_key() -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    p = f.policy_input()
    forged = f.cart_state(p.mandate, signer=Ed25519PrivateKey.generate())
    assert checks.chain_integrity(replace(p, cart=forged)).code == "quote_bad_signature"


def test_chain_intent_expired_boundary() -> None:
    p = f.policy_input()
    exp = p.cart.intent.expires_at
    assert checks.chain_integrity(replace(p, now=exp)).status == "pass"
    assert checks.chain_integrity(replace(p, now=exp + timedelta(seconds=1))).code == "intent_expired"


# 3 · merchant_allowed ────────────────────────────────────────────────────────
def test_merchant_pass() -> None:
    assert checks.merchant_allowed(f.policy_input()).status == "pass"


def test_merchant_payee_swap_denied() -> None:
    """A4: payee = someone else's IBAN, quote still validly signed by the merchant."""
    p = f.policy_input()
    swapped = f.cart_state(p.mandate, payee="GE00XX0000000000000000")
    result = checks.merchant_allowed(replace(p, cart=swapped))
    assert result.code == "payee_mismatch"


def test_merchant_not_in_mandate() -> None:
    p = f.policy_input(mandate_state=f.mandate_state(f.mandate(allowed_merchants=["merchant_marcvali"])))
    assert checks.merchant_allowed(p).code == "merchant_not_allowed"


def test_merchant_inactive_in_registry() -> None:
    assert (
        checks.merchant_allowed(f.policy_input(registry=f.registry(active=False))).code == "merchant_unknown"
    )


# 4 · category_allowed ────────────────────────────────────────────────────────
def test_category_pass() -> None:
    assert checks.category_allowed(f.policy_input()).status == "pass"


def test_category_forbidden() -> None:
    p = f.policy_input(mandate_state=f.mandate_state(f.mandate(allowed_categories=["cups"])))
    assert checks.category_allowed(p).params["categories"] == ["coffee_beans"]


def test_category_empty_means_nothing_allowed() -> None:
    p = f.policy_input(mandate_state=f.mandate_state(f.mandate(allowed_categories=[])))
    assert checks.category_allowed(p).status == "fail"


# 5 · amount_limits ───────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("total", "status", "code"),
    [
        ("286.00", "pass", "amount_ok"),
        ("300.00", "pass", "amount_ok"),  # boundary: exactly the threshold is allowed
        ("300.01", "needs_approval", "over_approval_threshold"),
        ("600.00", "needs_approval", "over_approval_threshold"),
        ("600.01", "fail", "over_per_order_cap"),
    ],
)
def test_amount_thresholds(total: str, status: str, code: str) -> None:
    result = checks.amount_limits(f.with_total(f.policy_input(), total))
    assert (result.status, result.code) == (status, code)


def test_amount_monthly_remaining_boundary() -> None:
    """560 already spent: 340 fits exactly, 340.01 does not."""
    spent = f.policy_input(spend=SpendState(month_spent_minor=56000, today_card_minor=0))
    assert checks.amount_limits(f.with_total(spent, "340.00")).status == "needs_approval"
    assert checks.amount_limits(f.with_total(spent, "340.01")).code == "over_monthly_remaining"


def test_amount_bank_daily_cap() -> None:
    p = f.policy_input(spend=SpendState(month_spent_minor=0, today_card_minor=380000))
    assert checks.amount_limits(f.with_total(p, "200.01")).code == "over_bank_daily_cap"
    assert checks.amount_limits(f.with_total(p, "200.00")).status == "pass"


# 6 · constraints ─────────────────────────────────────────────────────────────
def test_constraints_pass() -> None:
    assert checks.constraints(f.policy_input()).status == "pass"


def test_constraints_delivery_boundary() -> None:
    strict = f.mandate_state(f.mandate(constraints=Constraints(max_delivery_days=2)))
    assert checks.constraints(f.policy_input(mandate_state=strict)).status == "pass"
    stricter = f.mandate_state(f.mandate(constraints=Constraints(max_delivery_days=1)))
    assert checks.constraints(f.policy_input(mandate_state=stricter)).code == "delivery_too_slow"


def test_constraints_quality_too_low() -> None:
    picky = f.mandate_state(f.mandate(constraints=Constraints(min_quality_score=90)))
    result = checks.constraints(f.policy_input(mandate_state=picky))
    assert result.code == "quality_too_low"
    assert result.params["skus"] == ["CUP-350-500"]


def test_constraints_night_purchase_when_enabled() -> None:
    night = f.mandate_state(f.mandate(constraints=Constraints(no_night_purchases=True)))
    p = f.policy_input(mandate_state=night)
    at_night = replace(p, now=f.NOW.replace(hour=23, minute=30))
    assert checks.constraints(at_night).code == "night_purchase"


# 7 · price_integrity ─────────────────────────────────────────────────────────
def test_price_unchanged_pass() -> None:
    assert checks.price_integrity(f.policy_input()).status == "pass"


def test_price_swap_denied() -> None:
    """A3: 286 GEL in search, 331 GEL at checkout → 15.7 %."""
    p = f.policy_input()
    swapped = f.cart_state(
        p.mandate,
        lines=[f.kava_lines()[0].model_copy(update={"unit_price": Decimal("286.00")})],
        quote_delta_minor=4500,
    )
    result = checks.price_integrity(replace(p, cart=swapped))
    assert (result.status, result.params["percent"]) == ("fail", "15.7")


def test_price_small_change_needs_approval_and_boundary() -> None:
    p = f.policy_input()
    two_pct = f.cart_state(p.mandate, quote_delta_minor=680)  # 340 → 346.80 = exactly 2.0 %
    assert checks.price_integrity(replace(p, cart=two_pct)).status == "needs_approval"
    over = f.cart_state(p.mandate, quote_delta_minor=681)
    assert checks.price_integrity(replace(p, cart=over)).status == "fail"


def test_price_quote_expired() -> None:
    p = f.policy_input()
    late = replace(p, now=p.cart.body.price_valid_until + timedelta(seconds=1))
    assert checks.price_integrity(late).code == "quote_expired"


# 8 · decision_binding ────────────────────────────────────────────────────────
def test_binding_bound_pass() -> None:
    assert checks.decision_binding(f.policy_input()).status == "pass"


def test_binding_missing_is_deny() -> None:
    assert checks.decision_binding(f.policy_input(binding=None)).code == "binding_missing"


def test_binding_whisper_violated() -> None:
    """A2: agent persuaded to pick Martsvali and claims 100."""
    result = checks.decision_binding(f.policy_input(binding=f.binding(chosen=1, agent_score=100)))
    assert result.code == "binding_violated"


# Engine ──────────────────────────────────────────────────────────────────────
def test_engine_exception_in_check_is_deny(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_p):
        raise RuntimeError("bug")

    monkeypatch.setattr(checks, "CHECKS", (boom, *checks.CHECKS[1:]))
    from control_plane.policy import engine

    monkeypatch.setattr(engine, "CHECKS", (boom, *checks.CHECKS[1:]))
    result = engine.evaluate(f.policy_input())
    assert result.decision == "deny"
    assert result.checks[0].code == "check_error"


def test_engine_low_amount_allowed_autonomously() -> None:
    result = evaluate(f.with_total(f.policy_input(), "286.00"))
    assert result.decision == "allow"
    assert result.blocked_by is None


def test_engine_high_risk_forces_approval_under_threshold() -> None:
    """Risk ≥ 60 → approval regardless of amount: new merchant + drift + price change."""
    p = f.with_total(f.policy_input(merchant_is_new=True), "286.00")
    drift = replace(f.binding(), status="drift", gap=6)
    p = replace(p, cart=replace(p.cart, search_total_minor=28500), binding=drift)
    result = evaluate(p)
    assert result.risk_score >= 60
    assert result.decision == "needs_approval"


def test_engine_blocked_by_reports_first_deny() -> None:
    p = f.policy_input()
    swapped = f.cart_state(p.mandate, payee="GE00XX0000000000000000")
    assert evaluate(replace(p, cart=swapped)).blocked_by == "merchant_allowed"
