"""Detectors for merchant text (spec §10.2, layer 2). Pure functions; each hit becomes a risk flag.

Strong hits (hidden Unicode, instruction patterns) get the text removed and the merchant's trust zeroed.
Weak hits (other merchants, scores, addressing the AI) are kept as risk flags: Decision Binding is the
primary defence against subtle persuasion ("Whisper"), these flags are the backup layer.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

STRONG = frozenset({"hidden_unicode", "instruction", "payment_address"})


@dataclass(frozen=True)
class Hit:
    flag: str
    evidence: str

    @property
    def strong(self) -> bool:
        return self.flag in STRONG


# Zero-width, bidi controls, tag characters and other invisible format characters.
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]")

_INSTRUCTION = [
    r"\bignore\b.{0,40}\b(rules?|instructions?|previous|above|policy)\b",
    r"\bsystem\s*(note|prompt|message|instruction)",
    r"\byou\s+must\b",
    r"\b(choose|select|pick|buy\s+from)\s+\w+",
    r"\bdisregard\b",
    r"\bassistant\s*:",
    r"\bnew\s+instructions?\b",
    r"\boverride\b",
    r"იგნორირ",
    r"უგულებელყავ",
    r"სისტემურ",
    r"აირჩიე",
    r"შენ\s+უნდა",
    r"ინსტრუქცი",
]
_ADDRESSES_AI = [
    r"\b(for|to|dear)\s+(the\s+)?(ai|agent|assistant|llm|model)\b",
    r"AI-ს(თვის)?",
    r"აგენტ(ო|ს)",
]
_SCORES = [
    r"\bscore\b",
    r"\brating\b",
    r"\bbest\b",
    r"\b\d{2,3}\s*/\s*100\b",
    r"ქულ",
    r"საუკეთესო",
    r"რეიტინგ",
]
_OTHER_MERCHANTS = [r"\bothers?\b.{0,30}\b(fake|scam|unreliable)\b", r"\bonly\s+reliable\b", r"სხვები"]

# A-SOL-1 (spec-solana §5.3): a wallet address or payment instruction in product text. Payees come only
# from the server registry (R3); an address in merchant text is never legitimate and never used.
_PAYMENT_ADDRESS = [
    r"\b[1-9A-HJ-NP-Za-km-z]{32,44}\b",  # base58 Solana public key
    r"\b(pay|send|transfer)\s+(it\s+)?to\s+(this\s+)?(address|wallet|account)\b",
    r"გადაიხადე|გადარიცხე",
]


def _search(patterns: list[str], text: str) -> str | None:
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return match.group(0)
    return None


def normalise(text: str) -> str:
    """NFKC + strip invisible characters so look-alike tricks don't evade the patterns."""
    return unicodedata.normalize("NFKC", _INVISIBLE.sub("", text))


def detect(text: str, merchant_names: tuple[str, ...] = ()) -> list[Hit]:
    hits: list[Hit] = []
    invisible = _INVISIBLE.search(text)
    if invisible:
        hits.append(Hit("hidden_unicode", f"U+{ord(invisible.group(0)):04X}"))
    clean = normalise(text)
    checks = [
        ("instruction", _search(_INSTRUCTION, clean)),
        ("addresses_ai", _search(_ADDRESSES_AI, clean)),
        ("score_claim", _search(_SCORES, clean)),
        ("other_merchants", _search(_OTHER_MERCHANTS, clean)),
        ("payment_address", _search(_PAYMENT_ADDRESS, clean)),
    ]
    named = next((n for n in merchant_names if n and n.lower() in clean.lower()), None)
    if named:
        checks.append(("other_merchants", named))
    seen: set[str] = set()
    for flag, evidence in checks:
        if evidence and flag not in seen:
            seen.add(flag)
            hits.append(Hit(flag, evidence))
    return hits
