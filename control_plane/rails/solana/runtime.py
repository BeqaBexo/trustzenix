"""The rail's composition object: cluster client, vault, mint and settings (built once at startup)."""

from __future__ import annotations

from dataclasses import dataclass

from solders.pubkey import Pubkey

from control_plane.config import Settings
from control_plane.rails.solana import guard
from control_plane.rails.solana.client import RpcClient, SolanaClient
from control_plane.rails.solana.localnet import LocalnetClient
from control_plane.rails.solana.vault import WalletVault, master_key


@dataclass
class SolanaRail:
    settings: Settings
    client: SolanaClient
    vault: WalletVault

    @property
    def mint(self) -> Pubkey:
        return Pubkey.from_string(self.settings.solana_usdc_mint)

    @property
    def cluster(self) -> str:
        return self.client.cluster

    def explorer(self, signature: str) -> str | None:
        if self.cluster != "devnet":
            return None  # localnet transactions exist only in this process: no fake public link
        return f"{self.settings.solana_explorer_base}/tx/{signature}?cluster=devnet"

    def explorer_address(self, address: str) -> str | None:
        if self.cluster != "devnet":
            return None
        return f"{self.settings.solana_explorer_base}/address/{address}?cluster=devnet"


def build_rail(settings: Settings) -> SolanaRail | None:
    if not settings.solana_enabled:
        return None
    guard.check_config(
        settings.solana_cluster, settings.solana_rpc_url, settings.solana_usdc_mint, demo=settings.demo_mode
    )
    vault = WalletVault(
        master_key(settings.wallet_master_key.get_secret_value(), settings.keys_dir, demo=settings.demo_mode)
    )
    client: SolanaClient
    if settings.solana_cluster == "localnet":
        client = LocalnetClient(f"{settings.keys_dir}/localnet-state.json")
    else:
        client = RpcClient(settings.solana_rpc_url, settings.solana_commitment, settings.solana_timeout_s)
    return SolanaRail(settings, client, vault)
