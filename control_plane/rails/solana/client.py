"""Cluster access (spec-solana §2.1, §4.4). One protocol, two implementations: the Devnet JSON-RPC (here) and
the in-process localnet (`localnet.py`). Everything above this layer sees the same normalised results.

Errors: `RpcUnavailable` = the outcome is unknown (never treat it as failed or landed: look the signature
up); `RpcRejected` = the cluster refused the transaction definitively (it cannot land).
"""

from __future__ import annotations

import asyncio
import base64
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
from solders.hash import Hash
from solders.transaction import Transaction

log = logging.getLogger("solana.rpc")
RETRY_DELAYS = (0.5, 1.0, 2.0)


class RpcError(Exception):
    unknown = False


class RpcUnavailable(RpcError):
    """Timeout, network error, 5xx, rate limit after retries (E11). The outcome is unknown."""

    unknown = True


class RpcRejected(RpcError):
    """Preflight/simulation failed (insufficient funds, bad allowance, expired blockhash…)."""

    def __init__(self, reason: str, data: Any = None) -> None:
        super().__init__(reason)
        self.reason, self.data = reason, data


@dataclass(frozen=True)
class TokenDelta:
    mint: str
    owner: str
    pre: int
    post: int

    @property
    def change(self) -> int:
        return self.post - self.pre


@dataclass(frozen=True)
class TxResult:
    """What getTransaction says, normalised: the only source of truth for a status change."""

    signature: str
    slot: int
    err: str | None
    memos: list[str]
    tokens: dict[str, TokenDelta] = field(default_factory=dict)  # token account → balance change


@dataclass(frozen=True)
class SigStatus:
    confirmation: str | None  # processed | confirmed | finalized
    err: str | None


@dataclass(frozen=True)
class TokenAccountInfo:
    address: str
    mint: str
    owner: str
    amount: int
    delegate: str | None
    delegated_amount: int


class SolanaClient(Protocol):
    cluster: str

    async def genesis_hash(self) -> str: ...
    async def latest_blockhash(self) -> tuple[Hash, int]: ...
    async def block_height(self) -> int: ...
    async def send(self, tx: Transaction) -> str: ...
    async def status(self, signature: str) -> SigStatus | None: ...
    async def transaction(self, signature: str) -> TxResult | None: ...
    async def token_account(self, address: str) -> TokenAccountInfo | None: ...
    async def mint_decimals(self, mint: str) -> int | None: ...
    async def sol_balance(self, pubkey: str) -> int: ...
    async def signatures_for(self, address: str, limit: int = 50) -> list[str]: ...


def _amount(entry: dict | None) -> int:
    return int(((entry or {}).get("uiTokenAmount") or {}).get("amount", "0"))


def parse_transaction(signature: str, result: dict) -> TxResult:
    """jsonParsed getTransaction → TxResult (balances by token account, memos, error)."""
    meta, message = result.get("meta") or {}, result["transaction"]["message"]
    keys = [k["pubkey"] if isinstance(k, dict) else k for k in message["accountKeys"]]
    pre = {b["accountIndex"]: b for b in meta.get("preTokenBalances") or []}
    post = {b["accountIndex"]: b for b in meta.get("postTokenBalances") or []}
    tokens = {}
    for index in sorted(set(pre) | set(post)):
        ref = post.get(index) or pre[index]
        tokens[keys[index]] = TokenDelta(
            ref["mint"], ref.get("owner", ""), _amount(pre.get(index)), _amount(post.get(index))
        )
    memos = []
    for ix in message.get("instructions", []):
        if ix.get("program") == "spl-memo" and isinstance(ix.get("parsed"), str):
            memos.append(ix["parsed"])
    err = meta.get("err")
    return TxResult(signature, int(result.get("slot", 0)), None if err is None else str(err), memos, tokens)


class RpcClient:
    """Devnet JSON-RPC over httpx: timeouts, 3 retries with back-off, nothing secret on the wire."""

    def __init__(self, url: str, commitment: str, timeout_s: float, cluster: str = "devnet") -> None:
        self.cluster, self._url, self._commitment = cluster, url, commitment
        self._http = httpx.AsyncClient(timeout=timeout_s)
        self._id = 0

    async def _call(self, method: str, params: list[Any]) -> Any:
        last: Exception | None = None
        for attempt, delay in enumerate((0.0, *RETRY_DELAYS)):
            if delay:
                await asyncio.sleep(delay)
            self._id += 1
            try:
                r = await self._http.post(
                    self._url, json={"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
                )
            except httpx.HTTPError as exc:
                last = exc
                continue
            if r.status_code == 429 or r.status_code >= 500:
                last = RpcUnavailable(f"{method}: HTTP {r.status_code}")
                continue
            body = r.json()
            if "error" in body:
                err = body["error"]
                if err.get("code") in (-32002, -32003):  # preflight / signature failure: cannot land
                    raise RpcRejected(str(err.get("message", "rejected")), err.get("data"))
                raise RpcUnavailable(f"{method}: {err.get('message')}")
            log.debug("rpc %s ok (attempt %d)", method, attempt + 1)
            return body.get("result")
        raise RpcUnavailable(f"{method}: {last}")

    async def genesis_hash(self) -> str:
        return str(await self._call("getGenesisHash", []))

    async def latest_blockhash(self) -> tuple[Hash, int]:
        v = (await self._call("getLatestBlockhash", [{"commitment": self._commitment}]))["value"]
        return Hash.from_string(v["blockhash"]), int(v["lastValidBlockHeight"])

    async def block_height(self) -> int:
        return int(await self._call("getBlockHeight", [{"commitment": self._commitment}]))

    async def send(self, tx: Transaction) -> str:
        encoded = base64.b64encode(bytes(tx)).decode()
        options = {"encoding": "base64", "preflightCommitment": self._commitment, "maxRetries": 0}
        return str(await self._call("sendTransaction", [encoded, options]))

    async def status(self, signature: str) -> SigStatus | None:
        value = (await self._call("getSignatureStatuses", [[signature], {"searchTransactionHistory": True}]))[
            "value"
        ][0]
        if value is None:
            return None
        err = value.get("err")
        return SigStatus(value.get("confirmationStatus"), None if err is None else str(err))

    async def transaction(self, signature: str) -> TxResult | None:
        options = {
            "encoding": "jsonParsed",
            "commitment": self._commitment,
            "maxSupportedTransactionVersion": 0,
        }
        result = await self._call("getTransaction", [signature, options])
        return None if result is None else parse_transaction(signature, result)

    async def token_account(self, address: str) -> TokenAccountInfo | None:
        value = (
            await self._call(
                "getAccountInfo", [address, {"encoding": "jsonParsed", "commitment": self._commitment}]
            )
        )["value"]
        if not value or not isinstance(value.get("data"), dict):
            return None
        info = value["data"].get("parsed", {}).get("info", {})
        if "tokenAmount" not in info:
            return None
        return TokenAccountInfo(
            address,
            info["mint"],
            info["owner"],
            int(info["tokenAmount"]["amount"]),
            info.get("delegate"),
            int((info.get("delegatedAmount") or {}).get("amount", "0")),
        )

    async def mint_decimals(self, mint: str) -> int | None:
        value = (await self._call("getAccountInfo", [mint, {"encoding": "jsonParsed"}]))["value"]
        try:
            return int(value["data"]["parsed"]["info"]["decimals"])
        except (TypeError, KeyError):
            return None

    async def sol_balance(self, pubkey: str) -> int:
        return int((await self._call("getBalance", [pubkey, {"commitment": self._commitment}]))["value"])

    async def signatures_for(self, address: str, limit: int = 50) -> list[str]:
        rows = await self._call("getSignaturesForAddress", [address, {"limit": limit}])
        return [r["signature"] for r in rows or []]

    async def aclose(self) -> None:
        await self._http.aclose()
