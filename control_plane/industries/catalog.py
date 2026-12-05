"""The industry profiles and the demo companies, as data (spec v2.1 §2.1, §4.1). Migration 0016 and the seed
both load this file; changing a name or adding a demo company is a data change, not a code change."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

PATH = Path(__file__).with_name("catalog.json")


@cache
def load() -> dict[str, list[dict[str, Any]]]:
    return json.loads(PATH.read_text(encoding="utf-8"))
