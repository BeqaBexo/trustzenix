"""Pure pieces of the Solana rail: amounts, vault, verification, router, cluster guard (no database)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from solders.keypair import Keypair

from control_plane.rails import router
from control_plane.rails.solana import guard, verify
from control_plane.rails.solana.amounts import AmountError, fmt_usdc, from_base_units, to_base_units
from control_plane.rails.solana.client import TokenDelta, TxResult
from control_plane.rails.solana.vault import Sealed, VaultError, WalletVault

MINT = guard.DEVNET_USDC


def test_amounts_are_exact_integers() -> None:
    assert to_base_units("0.85") == 850_000
    assert to_base_units(Decimal("34")) == 34_000_000
    assert from_base_units(23_800_000) == Decimal("23.800000")
    assert fmt_usdc(850_000) == "0.85"
    assert fmt_usdc(1) == "0.000001"
    for bad in ("0.0000001", "-1", "NaN", "abc"):
        with pytest.raises(AmountError):
            to_base_units(bad)


def test_vault_binds_each_key_to_its_owner() -> None:
    vault = WalletVault(bytes(range(32)))
    kp = Keypair()
    sealed = vault.seal("managed", "usr_a", kp)
    assert vault.open("managed", "usr_a", sealed).pubkey() == kp.pubkey()
    assert "enc" not in repr(sealed)
    with pytest.raises(VaultError):  # another user cannot use it
        vault.open("managed", "usr_b", sealed)
    with pytest.raises(VaultError):  # another master key cannot open it
        WalletVault(bytes(32)).open("managed", "usr_a", sealed)
    tampered = Sealed(sealed.pubkey, sealed.enc_dek, sealed.enc_secret[:-1] + b"\0", sealed.nonce)
    with pytest.raises(VaultError):
        vault.open("managed", "usr_a", tampered)


def _tx(deltas: dict[str, int], memo: str = "tzx:v1:hold:p1", err: str | None = None) -> TxResult:
    return TxResult(
        "sig", 7, err, [memo], {a: TokenDelta(MINT, "o", 100, 100 + d) for a, d in deltas.items()}
    )


def test_verify_accepts_only_the_exact_deltas() -> None:
    expect = verify.Expect(MINT, "tzx:v1:hold:p1", {"buyer": -50, "escrow": 50})
    verify.check(_tx({"buyer": -50, "escrow": 50}), expect)
    for bad in (
        _tx({"buyer": -50, "escrow": 49}),
        _tx({"buyer": -50, "escrow": 50, "thief": 1}),
        _tx({"buyer": -50, "escrow": 50}, memo="tzx:v1:hold:p2"),
        _tx({"buyer": -50, "escrow": 50}, err="InstructionError"),
        None,
    ):
        with pytest.raises(verify.VerifyFailed):
            verify.check(bad, expect)


def _facts(**kw: object) -> router.RailFacts:
    base: dict = {
        "mandate_rails": ("tbc", "solana"),
        "merchant_rails": ("solana", "tbc"),
        "card_ready": True,
        "solana_ready": True,
        "has_usdc_price": True,
        "total_gel_minor": 50_000,
        "bank_tx_cap_minor": 150_000,
        "bank_day_left_minor": 400_000,
    }
    return router.RailFacts(**(base | kw))


@pytest.mark.parametrize(
    ("kw", "rail", "reason"),
    [
        ({}, "tbc", "mandate_order"),
        ({"preferred": "solana"}, "solana", "preferred"),
        ({"total_gel_minor": 156_000}, "solana", "card_limit"),
        ({"bank_day_left_minor": 10_000}, "solana", "card_limit"),
        ({"total_gel_minor": 156_000, "solana_ready": False}, None, "over_card_limit"),
        ({"merchant_rails": ("tbc",), "preferred": "solana"}, "tbc", "mandate_order"),
        ({"mandate_rails": ("tbc",), "total_gel_minor": 156_000}, None, "over_card_limit"),
        ({"card_ready": False, "solana_ready": False}, None, "no_rail"),
        ({"has_usdc_price": False, "card_ready": False}, None, "no_rail"),
    ],
)
def test_router_matrix(kw: dict, rail: str | None, reason: str) -> None:
    choice = router.choose(_facts(**kw))
    assert (choice.rail, choice.reason) == (rail, reason)


def test_cluster_guard_refuses_anything_but_devnet() -> None:
    guard.check_config("devnet", "https://api.devnet.solana.com", MINT, demo=False)
    guard.check_config("localnet", "", MINT, demo=True)
    for args, demo in (
        (("mainnet-beta", "https://api.mainnet-beta.solana.com", MINT), True),
        (("devnet", "https://mainnet.helius-rpc.com", MINT), True),
        (("devnet", "https://api.devnet.solana.com", "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"), True),
        (("localnet", "", MINT), False),
    ):
        with pytest.raises(guard.ClusterRefused):
            guard.check_config(*args, demo=demo)
