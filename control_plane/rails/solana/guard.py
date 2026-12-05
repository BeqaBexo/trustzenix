"""Cluster guard (spec-solana §6.1, E16): the rail refuses to start anywhere but Devnet (or the in-process
localnet in demo/tests). Checked once at startup and before every hold."""

from __future__ import annotations

from control_plane.rails.solana.client import SolanaClient
from control_plane.rails.solana.programs import DEVNET_GENESIS

DEVNET_USDC = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"


class ClusterRefused(RuntimeError):
    """E16: wrong cluster, mainnet URL or wrong mint. The app does not start the rail."""


def check_config(cluster: str, rpc_url: str, mint: str, *, demo: bool) -> None:
    if cluster not in ("devnet", "localnet"):
        raise ClusterRefused(f"E16: SOLANA_CLUSTER must be devnet (got {cluster!r})")
    if cluster == "localnet" and not demo:
        raise ClusterRefused("E16: localnet is for the demo and tests only")
    if "mainnet" in rpc_url.lower():
        raise ClusterRefused("E16: SOLANA_RPC_URL points at mainnet")
    if cluster == "devnet" and mint != DEVNET_USDC:
        raise ClusterRefused("E16: SOLANA_USDC_MINT is not Circle's devnet USDC")


async def assert_cluster(client: SolanaClient, mint: str) -> None:
    if client.cluster == "devnet" and await client.genesis_hash() != DEVNET_GENESIS:
        raise ClusterRefused("E16: the RPC is not Solana Devnet (genesis hash differs)")
    if await client.mint_decimals(mint) != 6:
        raise ClusterRefused("E16: USDC mint not found or decimals ≠ 6")
