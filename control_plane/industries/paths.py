"""Read and write one setting inside a company's industry settings by its template path (pure functions).

Paths: `a` · `a.b` (nested) · `items[*].x` (one value for every item: read from the first, written to all)
· `items[].x` (a read-only list of x) · `items[?flag].x` (the x of items whose flag is on; writing a list
turns the flag on exactly for those).
"""

from __future__ import annotations

import copy
import re
from typing import Any

_LIST = re.compile(r"^(\w+)\[(\*|\?\w+|)\]\.(\w+)$")


class PathError(ValueError):
    pass


def _parts(path: str) -> list[str]:
    return path.split(".")


def read(settings: dict[str, Any], path: str) -> Any:
    m = _LIST.match(path)
    if m:
        name, mode, key = m.groups()
        items = settings.get(name) or []
        if mode == "*":
            values = [i.get(key) for i in items]
            return values[0] if values else None
        if mode.startswith("?"):
            return [i.get(key) for i in items if i.get(mode[1:])]
        return [i.get(key) for i in items]
    node: Any = settings
    for part in _parts(path):
        node = node.get(part) if isinstance(node, dict) else None
    return node


def write(settings: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    """A changed copy; the original is untouched. Read-only list paths (`items[].x`) cannot be written."""
    out = copy.deepcopy(settings)
    m = _LIST.match(path)
    if m:
        name, mode, key = m.groups()
        items = out.get(name) or []
        if mode == "*":
            for item in items:
                item[key] = value
        elif mode.startswith("?"):
            if not isinstance(value, list):
                raise PathError("expected a list")
            unknown = set(value) - {i.get(key) for i in items}
            if unknown:
                raise PathError("unknown option")
            for item in items:
                item[mode[1:]] = item.get(key) in value
        else:
            raise PathError("read-only")
        return out
    parts = _parts(path)
    node = out
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value
    return out
