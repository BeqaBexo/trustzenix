"""On-chain verification (spec-solana §4.1 step 4, §6.1): a status changes only when getTransaction shows
no error, the right memo, and token balance deltas that match exactly — never from a send response.
"""

from __future__ import annotations

from dataclasses import dataclass

from control_plane.rails.solana.client import TxResult


class VerifyFailed(Exception):
    """The transaction landed but does not do what we expected: never mark it done."""


@dataclass(frozen=True)
class Expect:
    """Token account → exact signed change in base units (e.g. escrow +amount, buyer −amount)."""

    mint: str
    memo: str
    deltas: dict[str, int]


def check(result: TxResult | None, expect: Expect) -> None:
    if result is None:
        raise VerifyFailed("transaction not found")
    if result.err is not None:
        raise VerifyFailed(f"transaction failed on-chain: {result.err}")
    if expect.memo not in result.memos:
        raise VerifyFailed("memo does not match")
    for account, change in expect.deltas.items():
        got = result.tokens.get(account)
        if got is None and change == 0:
            continue
        if got is None or got.mint != expect.mint or got.change != change:
            seen = None if got is None else (got.mint, got.change)
            raise VerifyFailed(f"balance change of {account[:6]}… is {seen}, expected {change}")
    unexpected = [a for a, d in result.tokens.items() if d.change and a not in expect.deltas]
    if unexpected:
        raise VerifyFailed("unexpected balance change on " + ", ".join(a[:6] + "…" for a in unexpected))
