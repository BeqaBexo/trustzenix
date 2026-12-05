"""Canonical JSON + hashing shared by mandates, carts and the audit chain (§6)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from typing import Any


def _default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"not canonical-JSON serialisable: {type(value).__name__}")


def canonical_json(data: Any) -> str:
    """json.dumps(sort_keys=True, separators=(',',':'), ensure_ascii=False) per §6."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_default)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(data: Any) -> str:
    """'sha256:<hex>' of the canonical JSON."""
    return "sha256:" + sha256_hex(canonical_json(data))
