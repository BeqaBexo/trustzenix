"""Outside text (titles, brands) before it is stored: trimmed, control characters gone, and screened by the
firewall's detectors. A title that tries to talk to an AI is replaced (CLAUDE.md: merchant text is
quarantined)."""

from __future__ import annotations

import unicodedata

from control_plane.firewall.detectors import detect

REMOVED = "[removed by firewall]"


def clean(value: object, limit: int = 160) -> str:
    text = "".join(ch for ch in str(value or "") if unicodedata.category(ch)[0] != "C" or ch == " ")
    text = " ".join(text.split())[:limit]
    return REMOVED if text and detect(text) else text


def code(value: object, limit: int = 40) -> str:
    """A short identifier from a source (option values, ids): letters, digits and - _ . / only."""
    raw = str(value or "").strip()[:limit]
    return "".join(ch for ch in raw if ch.isalnum() or ch in "-_./ ")
