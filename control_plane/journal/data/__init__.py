"""Seed data for the journal (dictionaries, shared field definitions, which industry uses which field)."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any


@cache
def load() -> dict[str, Any]:
    return json.loads(Path(__file__).with_name("seed.json").read_text(encoding="utf-8"))
