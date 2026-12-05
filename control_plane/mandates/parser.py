"""Text → mandate proposal (spec §6.2). Whoever proposes (LLM or the deterministic extractor), code decides:
schema-valid, amounts > 0, bank limits written by code, unknown categories mean "nothing allowed".
"""

from __future__ import annotations

import calendar
import re
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import ValidationError

from control_plane import clock
from control_plane.errors import AppError
from control_plane.mandates.schema import BANK_DAILY_CAP, BANK_TX_CAP, Constraints, Limits, MandateTerms

CATEGORY_WORDS = {
    "coffee_beans": ["ყავ", "მარცვალ", "coffee", "beans"],
    "cups": ["ჭიქ", "cup"],
    "lids": ["სახურავ", "lid"],
    "milk": ["რძე", "რძის", "milk"],
    "sugar": ["შაქარ", "sugar"],
    "cement": ["ცემენტ", "cement"],
    "rebar": ["არმატურ", "rebar"],
    "drywall": ["თაბაშირ", "drywall", "plasterboard"],
    "aggregates": ["ქვიშ", "ღორღ", "sand", "gravel"],
}
_NUM = r"(\d[\d\s]*(?:[.,]\d{1,2})?)"
_MONTHLY = [
    rf"(?:თვეში|თვიურად|month(?:ly)?|a month|per month)\D{{0,25}}{_NUM}",
    rf"{_NUM}\s*(?:ლარ|₾|gel)\D{{0,20}}(?:თვე|month)",
]
_THRESHOLD = [
    rf"{_NUM}\s*(?:ლარ|₾|gel)?\S*\s*(?:ზე|-ზე)?\s*(?:მეტი|მეტზე|ზემოთ)",
    rf"(?:above|over|more than)\s*{_NUM}",
]
_DELIVERY = [r"(?:მიწოდება|delivery)\D{0,12}(\d{1,2})\s*(?:დღე|days?)", r"(\d{1,2})\s*(?:დღეში|days?)"]


def _amount(patterns: list[str], text: str) -> Decimal | None:
    for pattern in patterns:
        m = re.search(pattern, text, flags=re.IGNORECASE)
        if m:
            return Decimal(m.group(1).replace(" ", "").replace(",", "."))
    return None


def extract(text: str, known_merchants: list[str]) -> dict[str, Any]:
    """Deterministic extractor used when no LLM is configured (and as the LLM's fallback)."""
    low = text.lower()
    monthly = _amount(_MONTHLY, low) or _amount([rf"{_NUM}\s*(?:ლარ|₾|gel)"], low)
    threshold = _amount(_THRESHOLD, low)
    delivery = _amount(_DELIVERY, low)
    cats = [c for c, words in CATEGORY_WORDS.items() if any(w in low for w in words)]
    return {
        "monthly_cap": str(monthly) if monthly else None,
        "approval_threshold": str(threshold) if threshold else None,
        "per_order_cap": None,
        "allowed_categories": cats,
        "allowed_merchants": known_merchants,
        "max_delivery_days": int(delivery) if delivery else None,
        "no_night_purchases": any(w in low for w in ("ღამით არა", "ღამით არ", "no night", "not at night")),
    }


def _end_of_month(now: datetime) -> datetime:
    local = clock.local(now)
    last = calendar.monthrange(local.year, local.month)[1]
    return local.replace(day=last, hour=23, minute=59, second=59, microsecond=0)


def validate(
    proposal: dict[str, Any], text: str, known_categories: set[str], known_merchants: list[str], now: datetime
) -> tuple[MandateTerms, list[dict[str, Any]]]:
    """Turn any proposal into valid terms + a human diff ("what you wrote → what the system understood")."""
    notes: list[dict[str, Any]] = []
    monthly = Decimal(proposal.get("monthly_cap") or 0)
    if monthly <= 0:
        raise AppError(422, "mandate_no_budget", "could not find a monthly budget in the text")
    threshold = Decimal(proposal.get("approval_threshold") or min(monthly, Decimal(300)))
    per_order = Decimal(proposal.get("per_order_cap") or min(monthly, threshold * 2))
    cats = list(proposal.get("allowed_categories") or [])
    unknown = sorted(set(cats) - known_categories)
    if unknown:
        notes.append({"field": "allowed_categories", "code": "unknown_category_dropped", "values": unknown})
    cats = sorted(set(cats) & known_categories)
    if not cats:
        notes.append({"field": "allowed_categories", "code": "nothing_allowed"})
    merchants = sorted(set(proposal.get("allowed_merchants") or []) & set(known_merchants))
    try:
        terms = MandateTerms(
            source_text=text,
            limits=Limits(
                monthly_cap=monthly.quantize(Decimal("0.01")),
                per_order_cap=per_order.quantize(Decimal("0.01")),
                approval_threshold=threshold.quantize(Decimal("0.01")),
                bank_tx_cap=BANK_TX_CAP,
                bank_daily_cap=BANK_DAILY_CAP,
            ),  # always from code
            allowed_categories=cats,
            allowed_merchants=merchants,
            constraints=Constraints(
                max_delivery_days=int(proposal.get("max_delivery_days") or 3),
                no_night_purchases=bool(proposal.get("no_night_purchases")),
            ),
            valid_from=now,
            valid_until=_end_of_month(now)
            if _end_of_month(now) > now + timedelta(days=1)
            else now + timedelta(days=30),
        )
    except ValidationError as exc:
        raise AppError(
            422,
            "mandate_invalid",
            "proposal does not satisfy the mandate schema",
            errors=[e["msg"] for e in exc.errors()],
        ) from exc
    notes.append(
        {"field": "limits.bank_tx_cap", "code": "bank_limit_from_code", "values": [str(BANK_TX_CAP)]}
    )
    return terms, notes
