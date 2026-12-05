"""The policy checks (spec §10.4, spec-solana §4.1 R1–R3). Pure functions PolicyInput -> CheckResult."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

from control_plane import clock
from control_plane.canonical import content_hash
from control_plane.fx.convert import quote_in_gel
from control_plane.mandates.schema import CartMandate
from control_plane.mandates.signer import verify_payload
from control_plane.money import fmt_gel, to_minor
from control_plane.policy.types import CheckResult, PolicyInput

PRICE_TOLERANCE = Decimal("0.02")  # 0–2 % → approval, above → deny


def _ok(check: str, code: str, detail: str, **params: object) -> CheckResult:
    return CheckResult(check, "pass", code, detail, params)


def _deny(check: str, code: str, detail: str, **params: object) -> CheckResult:
    return CheckResult(check, "fail", code, detail, params)


def _ask(check: str, code: str, detail: str, **params: object) -> CheckResult:
    return CheckResult(check, "needs_approval", code, detail, params)


def mandate_valid(p: PolicyInput) -> CheckResult:
    c, m = "mandate_valid", p.mandate
    if p.kill_switch_engaged:
        return _deny(c, "kill_switch", "kill switch is engaged")
    if m.status != "active":
        return _deny(c, "mandate_not_active", f"mandate status is {m.status}", status=m.status)
    terms = m.body.terms
    if not terms.valid_from <= p.now <= terms.valid_until:
        return _deny(c, "mandate_expired", "mandate is outside its validity window")
    payload = m.body.signing_payload()
    if content_hash(payload) != m.body_hash:
        return _deny(c, "mandate_hash_mismatch", "stored mandate body does not match its hash")
    if not verify_payload(m.public_key_b64, payload, m.signature):
        return _deny(c, "mandate_bad_signature", "mandate signature is invalid")
    return _ok(c, "mandate_ok", "mandate is active and signed", alg="Ed25519")


def chain_integrity(p: PolicyInput) -> CheckResult:
    c, cart, intent, m = "chain_integrity", p.cart, p.cart.intent, p.mandate
    body = cart.body
    if content_hash(body.signed_payload()) != cart.cart_hash:
        return _deny(c, "cart_hash_mismatch", "cart hash does not match the cart")
    if body.intent != intent.id or content_hash(intent.model_dump(mode="json")) != cart.intent_hash:
        return _deny(c, "intent_hash_mismatch", "cart is not bound to this intent")
    if body.intent_hash != cart.intent_hash:
        return _deny(c, "intent_hash_mismatch", "cart is not bound to this intent")
    if intent.parent != m.body.id or intent.parent_hash != m.body_hash:
        return _deny(c, "intent_parent_mismatch", "intent is not bound to the active mandate")
    if p.now > intent.expires_at:
        return _deny(c, "intent_expired", "intent has expired")
    if p.registry is None or not verify_payload(
        p.registry.public_key_b64, cart.quote_payload, body.merchant_signature
    ):
        return _deny(c, "quote_bad_signature", "merchant quote signature is invalid")
    q = cart.quote_payload
    if (
        q.get("quote_id") != body.merchant_quote_id
        or not _total_matches(q, body, p.registry.currency)
        or not _settlement_matches(q, body)
        or q.get("payee") != body.payee
        or q.get("merchant_id") != body.merchant_id
    ):
        return _deny(c, "quote_cart_mismatch", "cart differs from the signed merchant quote")
    return _ok(c, "chain_ok", "Intent → Cart chain is intact", hash="sha256")


def _total_matches(q: dict, body: CartMandate, registry_currency: str) -> bool:
    """GEL quote: totals equal. Foreign quote: registry currency, original total and our own recomputation
    of the GEL total at the signed rate must all agree (ADR-0014)."""
    currency = q.get("currency", "GEL")
    if currency != registry_currency:
        return False
    if currency == "GEL":
        return body.fx is None and to_minor(q.get("total", "x")) == to_minor(body.total)
    fx = body.fx
    if fx is None or fx.currency != currency or to_minor(q.get("total", "x")) != to_minor(fx.total_original):
        return False
    return quote_in_gel(q, fx.rate, fx.quantity)[1] == to_minor(body.total)


def _settlement_matches(q: dict, body: CartMandate) -> bool:
    """A Solana cart's USDC unit prices and total must be exactly the merchant-signed ones (ADR-0016)."""
    st = body.settlement
    if st is None:
        return True
    usdc = q.get("usdc")
    if not isinstance(usdc, dict):
        return False
    signed = {k: Decimal(v) for k, v in (usdc.get("unit_prices") or {}).items()}
    if {k: Decimal(v) for k, v in st.unit_prices.items()} != signed:
        return False
    lines = sum((signed[ln.sku] * ln.qty for ln in body.lines), Decimal("0"))
    return Decimal(usdc.get("total", "x")) == st.amount == lines


def merchant_allowed(p: PolicyInput) -> CheckResult:
    c, body = "merchant_allowed", p.cart.body
    if body.merchant_id not in p.mandate.body.terms.allowed_merchants:
        return _deny(
            c,
            "merchant_not_allowed",
            f"{body.merchant_id} is not allowed by the mandate",
            merchant=body.merchant_id,
        )
    if p.registry is None or not p.registry.active:
        return _deny(c, "merchant_unknown", "merchant is not in the registry", merchant=body.merchant_id)
    if body.payee != p.registry.payee:
        return _deny(
            c,
            "payee_mismatch",
            "payee does not match the merchant registry",
            payee=body.payee,
            expected=p.registry.payee,
        )
    return _ok(c, "merchant_ok", "merchant and payee are allowed", source="registry")


def category_allowed(p: PolicyInput) -> CheckResult:
    c = "category_allowed"
    allowed = set(p.mandate.body.terms.allowed_categories)
    bad = sorted({line.category for line in p.cart.body.lines if line.category not in allowed})
    if bad:
        return _deny(c, "category_forbidden", "forbidden category: " + ", ".join(bad), categories=bad)
    return _ok(c, "category_ok", "all items are in allowed categories")


def amount_limits(p: PolicyInput) -> CheckResult:
    c, limits = "amount_limits", p.mandate.body.terms.limits
    total = to_minor(p.cart.body.total)
    month_left = limits.minor("monthly_cap") - p.spend.month_spent_minor
    on_card = p.cart.body.settlement is None  # bank caps apply to the card only (spec-solana §2.4)
    rules = [
        (on_card and total > limits.minor("bank_tx_cap"), "over_bank_tx_cap", "bank_tx_cap"),
        (
            on_card and p.spend.today_card_minor + total > limits.minor("bank_daily_cap"),
            "over_bank_daily_cap",
            "bank_daily_cap",
        ),
        (total > limits.minor("per_order_cap"), "over_per_order_cap", "per_order_cap"),
        (total > month_left, "over_monthly_remaining", "monthly_cap"),
    ]
    for violated, code, limit in rules:
        if violated:
            return _deny(c, code, f"{fmt_gel(total)} exceeds {limit}", amount=fmt_gel(total), limit=limit)
    threshold = limits.minor("approval_threshold")
    if p.repeat_cap_minor is not None and total > min(p.repeat_cap_minor, threshold):
        return _ask(
            c,
            "over_repeat_cap",
            f"repeat order {fmt_gel(total)} > its cap {fmt_gel(p.repeat_cap_minor)}: the owner decides",
            amount=fmt_gel(total),
            cap=fmt_gel(p.repeat_cap_minor),
        )
    if total > threshold:
        return _ask(
            c,
            "over_approval_threshold",
            f"{fmt_gel(total)} > {fmt_gel(threshold)}",
            amount=fmt_gel(total),
            threshold=fmt_gel(threshold),
        )
    return _ok(c, "amount_ok", f"{fmt_gel(total)} is within limits", amount=fmt_gel(total))


def constraints(p: PolicyInput) -> CheckResult:
    c, cons, body = "constraints", p.mandate.body.terms.constraints, p.cart.body
    if body.delivery_days > cons.max_delivery_days:
        return _deny(
            c,
            "delivery_too_slow",
            f"delivery {body.delivery_days} d > {cons.max_delivery_days} d",
            days=body.delivery_days,
            max=cons.max_delivery_days,
        )
    low = [line.sku for line in body.lines if line.quality < cons.min_quality_score]
    if low:
        return _deny(c, "quality_too_low", "quality below minimum: " + ", ".join(low), skus=low)
    if cons.no_night_purchases and is_night(p):
        return _deny(c, "night_purchase", "night purchases are disabled by the mandate")
    return _ok(c, "constraints_ok", "delivery and quality constraints met")


def price_integrity(p: PolicyInput) -> CheckResult:
    c, body = "price_integrity", p.cart.body
    if p.now > body.price_valid_until:
        return _deny(c, "quote_expired", "merchant quote has expired")
    total, seen = to_minor(body.total), p.cart.search_total_minor
    if seen <= 0:
        return _deny(c, "no_search_price", "no search price to compare with")
    change = Decimal(total - seen) / Decimal(seen)
    pct = f"{(change * 100).quantize(Decimal('0.1'))}"
    if change > PRICE_TOLERANCE:
        return _deny(c, "price_changed", f"price changed by {pct}%", percent=pct)
    if change > 0:
        return _ask(c, "price_changed_minor", f"price changed by {pct}%", percent=pct)
    return _ok(c, "price_ok", "price unchanged", percent=pct)


def decision_binding(p: PolicyInput) -> CheckResult:
    c, b = "decision_binding", p.binding
    if b is None:
        return _deny(c, "binding_missing", "decision binding was not computed")
    params = {
        "score": b.recomputed_score,
        "agent_score": b.agent_score,
        "best": b.best_score,
        "gap": b.gap,
        "reasons": b.reasons,
    }
    if b.status == "violated":
        return _deny(c, "binding_violated", "; ".join(b.reasons) or "choice violates the rules", **params)
    if b.status == "drift":
        return _ask(c, "binding_drift", "; ".join(b.reasons), **params)
    return _ok(c, "binding_ok", f"agent's choice is #{b.rank}, gap {b.gap}", **params)


def rail(p: PolicyInput) -> CheckResult:
    """R1 method ready · R2 USDC budget · R3 payee only from the registry (spec-solana §4.1)."""
    c, body, terms = "rail", p.cart.body, p.mandate.body.terms
    st = body.settlement
    if st is None:
        if "tbc" not in terms.allowed_rails:
            return _deny(c, "rail_not_allowed", "the mandate does not allow the card", rail="tbc")
        return _ok(c, "rail_card", "paid by the bound card", rail="tbc")
    if "solana" not in terms.allowed_rails or terms.rails is None:
        return _deny(c, "rail_not_allowed", "the mandate does not allow Solana", rail="solana")
    reg = p.registry
    if reg is None or "solana" not in reg.accepted_rails or not reg.solana_wallet:
        return _deny(c, "rail_not_accepted", "merchant does not accept Solana in the registry")
    if st.to != reg.solana_wallet:  # R3: never an address from merchant text or the agent
        return _deny(
            c,
            "sol_payee_mismatch",
            "settlement address differs from the registry",
            expected=reg.solana_wallet,
        )
    sol = p.solana
    if st.mint != sol.mint or st.cluster != sol.cluster:
        return _deny(c, "sol_wrong_asset", "settlement mint or cluster is not the configured one")
    if sol.halted:
        return _deny(c, "rail_halted", "the Solana rail is halted")
    if not sol.method_active:  # R1
        return _deny(c, "sol_no_method", "no active Solana payment method")
    amount = _base(st.amount)
    left = _base(terms.rails.budget_usdc) - p.spend.usdc_spent_base
    if amount > left:  # R2
        return _deny(
            c,
            "over_usdc_budget",
            "USDC amount exceeds the mandate's remaining budget",
            amount=f"{st.amount}",
            left=_usdc(left),
        )
    if amount > sol.max_order_base:
        return _deny(
            c, "over_usdc_order_cap", "USDC amount exceeds the system per-order cap", amount=f"{st.amount}"
        )
    return _ok(
        c,
        "rail_solana",
        "Solana Devnet · USDC, payee from the registry",
        amount=f"{st.amount}",
        left=_usdc(left - amount),
    )


def _base(amount: Decimal) -> int:
    return int((amount * 1_000_000).to_integral_exact())


def _usdc(base: int) -> str:
    return f"{Decimal(base) / 1_000_000:.2f}"


def is_night(p: PolicyInput) -> bool:
    hour = clock.local(p.now).hour
    return hour >= 23 or hour < 7


CHECKS: tuple[Callable[[PolicyInput], CheckResult], ...] = (
    mandate_valid,
    chain_integrity,
    merchant_allowed,
    category_allowed,
    amount_limits,
    constraints,
    price_integrity,
    decision_binding,
    rail,
)
