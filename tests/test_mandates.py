"""Mandate schema and Ed25519 signing (spec §6, §12.1)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from control_plane.canonical import canonical_json
from control_plane.mandates.schema import Limits, Weights
from control_plane.mandates.signer import KeyStore, public_key_b64, sign_payload, verify_payload
from control_plane.money import fmt_gel, to_minor
from tests import factories as f


def test_sign_and_verify_roundtrip() -> None:
    payload = f.mandate().signing_payload()
    sig = sign_payload(f.OWNER_KEY, payload)
    assert verify_payload(public_key_b64(f.OWNER_KEY), payload, sig)


def test_changing_one_byte_invalidates_signature() -> None:
    payload = f.mandate().signing_payload()
    sig = sign_payload(f.OWNER_KEY, payload)
    text = canonical_json(payload)
    i = text.index("900.00")
    tampered = text[:i] + "8" + text[i + 1 :]
    assert not verify_payload(public_key_b64(f.OWNER_KEY), tampered, sig)


def test_garbage_signature_or_key_is_invalid_not_an_exception() -> None:
    payload = f.mandate().signing_payload()
    assert not verify_payload("not-base64!", payload, "AAAA")
    assert not verify_payload(public_key_b64(f.OWNER_KEY), payload, "AAAA")


def test_canonical_json_is_stable_and_keeps_georgian() -> None:
    assert canonical_json({"b": 1, "a": "ყავა"}) == '{"a":"ყავა","b":1}'


def test_bank_limits_cannot_be_raised() -> None:
    with pytest.raises(ValidationError):
        Limits(
            monthly_cap=Decimal(900),
            per_order_cap=Decimal(600),
            approval_threshold=Decimal(300),
            bank_tx_cap=Decimal("1500.01"),
        )


def test_limits_must_be_ordered() -> None:
    with pytest.raises(ValidationError):
        Limits(monthly_cap=Decimal(900), per_order_cap=Decimal(600), approval_threshold=Decimal(700))


def test_weights_must_sum_to_100() -> None:
    with pytest.raises(ValidationError):
        Weights(price=50, delivery=25, quality=20, trust=10)


def test_validity_requires_timezone() -> None:
    with pytest.raises(ValidationError):
        f.terms(valid_from=datetime(2026, 12, 1))


def test_categories_are_deduplicated_and_sorted() -> None:
    assert f.terms(allowed_categories=["milk", "cups", " milk "]).allowed_categories == ["cups", "milk"]


@pytest.mark.parametrize(
    ("value", "minor"), [("340.00", 34000), ("0.10", 10), (Decimal("16.2"), 1620), (5, 500)]
)
def test_money_conversion(value: object, minor: int) -> None:
    assert to_minor(value) == minor  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [1.5, "1.005", "abc", "NaN"])
def test_money_rejects_float_and_bad_precision(bad: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        to_minor(bad)  # type: ignore[arg-type]


def test_fmt_gel() -> None:
    assert fmt_gel(34000) == "340.00 ₾"


def test_keystore_generate_load(tmp_path) -> None:
    store = KeyStore(tmp_path)
    key = store.generate("nino-key-1")
    assert store.public_b64("nino-key-1") == public_key_b64(key)
    assert store.generate("nino-key-1") is not None  # idempotent: does not overwrite
    assert store.public_b64("nino-key-1") == public_key_b64(key)
    with pytest.raises(ValueError, match="invalid key id"):
        store.exists("../etc/passwd")
