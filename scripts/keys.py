"""`make keys`: Ed25519 keys for the owner and every merchant, plus the data-encryption key (spec §14.2)."""

from __future__ import annotations

from pathlib import Path

import yaml
from cryptography.fernet import Fernet

from control_plane.config import get_settings
from control_plane.context import OWNER_KEY_ID
from control_plane.mandates.signer import KeyStore


def main() -> None:
    settings = get_settings()
    store = KeyStore(settings.keys_dir)
    meta_files = sorted(Path("merchants").glob("*/merchant.yaml"))
    ids = [OWNER_KEY_ID] + [yaml.safe_load(p.read_text(encoding="utf-8"))["id"] for p in meta_files]
    for key_id in ids:
        existed = store.exists(key_id)
        store.generate(key_id)
        print(f"{key_id:20} {'kept' if existed else 'created'}  public={store.public_b64(key_id)[:16]}…")
    fernet = store.directory / "data.fernet"
    if not fernet.exists():
        fernet.write_bytes(Fernet.generate_key())
        print("data.fernet          created")


if __name__ == "__main__":
    main()
