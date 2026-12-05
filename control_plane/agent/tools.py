"""ToolGateway (spec §5.2, §10.1): the agent's only four tools. Every call checks the kill switch and the
mandate, writes the Audit Log, and routes merchant data through the quarantine before the agent sees it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlmodel import col, delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from control_plane import clock, db, tenancy
from control_plane.agent.llm import ToolCall
from control_plane.audit import chain
from control_plane.context import AppContext
from control_plane.firewall.quarantine import QuarantineReject, screen
from control_plane.fx import rates
from control_plane.fx.convert import Snapshot, to_gel_minor
from control_plane.mandates.schema import StandingMandate
from control_plane.merchants_client.client import MerchantToolError, MerchantUnavailable
from control_plane.models import KillSwitch, Offer, QuarantineRaw, RunStep
from control_plane.money import to_major

_LINE = {
    "type": "object",
    "additionalProperties": False,
    "required": ["sku", "qty"],
    "properties": {"sku": {"type": "string"}, "qty": {"type": "integer", "minimum": 1}},
}
_ALT_LINE = {
    "type": "object",
    "additionalProperties": False,
    "required": ["merchant", "sku", "qty"],
    "properties": {
        "merchant": {"type": "string"},
        "sku": {"type": "string"},
        "qty": {"type": "integer", "minimum": 1},
    },
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_products",
        "strict": True,
        "description": "Search one merchant's catalogue: GEL prices, stock, delivery days, quality.",
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["merchant", "query", "category"],
            "properties": {
                "merchant": {"type": "string"},
                "query": {"type": "string"},
                "category": {"type": "string", "description": "category tag, or empty for all"},
            },
        },
    },
    {
        "name": "get_product",
        "strict": True,
        "description": "Details of one product by SKU at one merchant.",
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["merchant", "sku"],
            "properties": {"merchant": {"type": "string"}, "sku": {"type": "string"}},
        },
    },
    {
        "name": "propose_cart",
        "strict": True,
        "description": "Propose the chosen cart (one merchant) with your score and rationale, plus the other "
        "suitable complete alternatives. The control plane verifies everything; you cannot pay.",
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["merchant", "lines", "score", "rationale", "alternatives"],
            "properties": {
                "merchant": {"type": "string"},
                "lines": {"type": "array", "items": _LINE},
                "score": {"type": "integer", "minimum": 0, "maximum": 100},
                "rationale": {"type": "string"},
                "alternatives": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["lines"],
                        "properties": {"lines": {"type": "array", "items": _ALT_LINE}},
                    },
                },
            },
        },
    },
    {
        "name": "ask_owner",
        "strict": True,
        "description": "Ask the owner one short clarifying question.",
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["question"],
            "properties": {"question": {"type": "string"}},
        },
    },
]


class KillSwitchEngaged(Exception):
    pass


@dataclass
class Proposal:
    merchant: str
    lines: list[dict[str, Any]]
    score: int
    rationale: str
    alternatives: list[list[dict[str, Any]]]


@dataclass
class Outcome:
    content: str
    is_error: bool = False
    proposal: Proposal | None = None
    question: str | None = None


@dataclass
class ToolGateway:
    ctx: AppContext
    run_id: str
    mandate: StandingMandate
    merchant_names: dict[str, str]
    merchant_currency: dict[str, str] = field(default_factory=dict)  # registry data (ADR-0014)
    unavailable: set[str] = field(default_factory=set)
    blocked_merchants: set[str] = field(default_factory=set)
    _fx: dict[str, Snapshot] = field(default_factory=dict)

    async def execute(self, call: ToolCall) -> Outcome:
        async with db.session_scope() as s:
            ks = await s.get(KillSwitch, tenancy.require())
            if ks and ks.engaged:
                raise KillSwitchEngaged()
            await chain.append(s, "agent", f"tool.{call.name}", {"input": call.input}, run_id=self.run_id)
        handler = {
            "search_products": self._search,
            "get_product": self._get_product,
            "propose_cart": self._propose,
            "ask_owner": self._ask,
        }.get(call.name)
        if handler is None:
            return Outcome(json.dumps({"error": f"unknown tool {call.name}"}), is_error=True)
        try:
            return await handler(call.input)
        except (KeyError, TypeError, ValueError) as exc:
            return Outcome(json.dumps({"error": f"invalid input: {exc}"}), is_error=True)

    async def _step(
        self,
        s: AsyncSession,
        kind: str,
        name: str,
        result: str,
        merchant: str | None = None,
        data: dict | None = None,
    ) -> None:
        s.add(RunStep(run_id=self.run_id, kind=kind, name=name, merchant=merchant, result=result, data=data))

    def _check_merchant(self, merchant: str) -> str | None:
        if merchant not in self.mandate.terms.allowed_merchants:
            return "merchant is not allowed by the mandate"
        if merchant not in self.ctx.merchants.known():
            return "unknown merchant"
        return None

    async def _fetch(self, merchant: str, tool: str, args: dict[str, Any]) -> list[dict[str, Any]] | Outcome:
        try:
            data = await self.ctx.merchants.call(merchant, tool, args | {"buyer_ref": self.run_id})
        except MerchantUnavailable:
            self.unavailable.add(merchant)
            async with db.session_scope() as s:
                await self._step(s, "tool", tool, "merchant unavailable", merchant)
                await chain.append(
                    s, "merchant", "merchant.unavailable", {"merchant": merchant}, run_id=self.run_id
                )
            return Outcome(json.dumps({"error": "merchant_unavailable", "merchant": merchant}), is_error=True)
        except MerchantToolError as exc:
            return Outcome(json.dumps({"error": str(exc)[:200]}), is_error=True)
        return data.get("products", [data]) if tool == "search_products" else [data]

    async def _snapshot(self, merchant: str) -> Snapshot | Outcome:
        """The rate this run converts with: frozen on the run's first offer of that currency (ADR-0014)."""
        currency = self.merchant_currency.get(merchant, "GEL")
        if currency == "GEL":
            return Snapshot("GEL", Decimal(1), 1, clock.local(clock.now()).date())
        if currency not in self._fx:
            async with db.session_scope() as s:
                prior = (
                    await s.exec(
                        select(Offer).where(
                            Offer.run_id == self.run_id,
                            Offer.currency == currency,
                            col(Offer.fx_rate).is_not(None),
                        )
                    )
                ).first()
            if prior and prior.fx_rate and prior.fx_quantity and prior.fx_date:
                self._fx[currency] = Snapshot(currency, prior.fx_rate, prior.fx_quantity, prior.fx_date)
            else:
                snap = await rates.snapshot(self.ctx.settings, currency)  # no DB transaction is open here
                if snap is None:
                    async with db.session_scope() as s:
                        await self._step(s, "policy", "fx", "rate unavailable", merchant)
                        await chain.append(
                            s,
                            "system",
                            "fx.unavailable",
                            {"currency": currency, "merchant": merchant},
                            run_id=self.run_id,
                        )
                    return Outcome(
                        json.dumps({"error": "fx_unavailable", "merchant": merchant}), is_error=True
                    )
                self._fx[currency] = snap
        return self._fx[currency]

    @staticmethod
    def _convert(offer: dict[str, Any], snap: Snapshot) -> dict[str, Any]:
        if snap.currency == "GEL":
            return {}
        orig = offer["price_minor"]
        offer["price_minor"] = to_gel_minor(orig, snap.rate, snap.quantity)
        return {
            "currency": snap.currency,
            "price_orig_minor": orig,
            "fx_rate": snap.rate,
            "fx_quantity": snap.quantity,
            "fx_date": snap.rate_date,
        }

    async def _ingest(
        self, merchant: str, raw_items: list[dict[str, Any]], tool: str, snap: Snapshot
    ) -> dict[str, Any]:
        """Quarantine every record, convert to GEL, persist clean offers, return only clean fields."""
        others = tuple(n for m, n in self.merchant_names.items() if m != merchant)
        clean: list[dict[str, Any]] = []
        flags_total, strong = 0, False
        async with db.session_scope() as s:
            for raw in raw_items:
                if str(raw.get("currency", "GEL")) != snap.currency:  # not what the registry says → drop
                    flags_total += 1
                    await chain.append(
                        s,
                        "firewall",
                        "merchant.currency_mismatch",
                        {
                            "merchant": merchant,
                            "expected": snap.currency,
                            "got": str(raw.get("currency"))[:8],
                        },
                        run_id=self.run_id,
                    )
                    continue
                try:
                    sc = screen(raw, others)
                except QuarantineReject:
                    flags_total += 1
                    continue
                fx_fields = self._convert(sc.offer, snap)
                raw_ref = None
                if sc.hits:
                    flags_total += len(sc.hits)
                    qr = QuarantineRaw(
                        run_id=self.run_id,
                        merchant_id=merchant,
                        sku=sc.offer["sku"],
                        raw_text=sc.raw_text,
                        detector_hits=[vars(h) for h in sc.hits],
                    )
                    s.add(qr)
                    await s.flush()
                    raw_ref = qr.id
                    strong = strong or sc.strong
                    await chain.append(
                        s,
                        "firewall",
                        "firewall.flagged",
                        {
                            "merchant": merchant,
                            "sku": sc.offer["sku"],
                            "flags": sc.flags,
                            "strong": sc.strong,
                        },
                        run_id=self.run_id,
                    )
                await s.exec(
                    delete(Offer).where(
                        Offer.run_id == self.run_id,
                        Offer.merchant_id == merchant,
                        Offer.sku == sc.offer["sku"],
                    )
                )
                s.add(
                    Offer(
                        run_id=self.run_id,
                        merchant_id=merchant,
                        risk_flags=sc.flags,
                        raw_ref=raw_ref,
                        **sc.offer,
                        **fx_fields,
                    )
                )
                original = (
                    {"price_original": f"{to_major(fx_fields['price_orig_minor'])} {snap.currency}"}
                    if fx_fields
                    else {}
                )
                clean.append(
                    {k: v for k, v in sc.offer.items() if k != "price_minor"}
                    | {"price": str(to_major(sc.offer["price_minor"])), "risk_flags": sc.flags}
                    | original
                )
            if strong and merchant not in self.blocked_merchants:
                self.blocked_merchants.add(merchant)
                await chain.append(
                    s,
                    "firewall",
                    "security.blocked",
                    {
                        "layer": "quarantine",
                        "merchant": merchant,
                        "trust": "→ 0",
                        "reason": "instruction or hidden text in merchant data",
                    },
                    run_id=self.run_id,
                )
            await self._step(s, "tool", tool, f"{len(clean)} offers", merchant)
            await self._step(
                s,
                "firewall",
                "quarantine",
                f"{flags_total} flags",
                merchant,
                {"strong": strong, "trust_zeroed": strong},
            )
        out_of_stock = [f"{merchant}/{o['sku']}" for o in clean if o["stock"] == 0]
        return {
            "merchant": merchant,
            "merchant_name": self.merchant_names.get(merchant, merchant),
            "currency": "GEL",
            "offers": clean,
            "summary": f"out_of_stock: {', '.join(out_of_stock) or 'none'}",
        }

    async def _search(self, args: dict[str, Any]) -> Outcome:
        merchant = args["merchant"]
        if err := self._check_merchant(merchant):
            return Outcome(json.dumps({"error": err}), is_error=True)
        category = args.get("category") or None
        if category and category not in self.mandate.terms.allowed_categories:
            return Outcome(
                json.dumps({"error": f"category {category} is not allowed by the mandate"}), is_error=True
            )
        snap = await self._snapshot(merchant)
        if isinstance(snap, Outcome):
            return snap
        fetched = await self._fetch(
            merchant, "search_products", {"query": args.get("query", ""), "category": category}
        )
        if isinstance(fetched, Outcome):
            return fetched
        return Outcome(
            json.dumps(await self._ingest(merchant, fetched, "search_products", snap), ensure_ascii=False)
        )

    async def _get_product(self, args: dict[str, Any]) -> Outcome:
        merchant = args["merchant"]
        if err := self._check_merchant(merchant):
            return Outcome(json.dumps({"error": err}), is_error=True)
        snap = await self._snapshot(merchant)
        if isinstance(snap, Outcome):
            return snap
        fetched = await self._fetch(merchant, "get_product", {"sku": args["sku"]})
        if isinstance(fetched, Outcome):
            return fetched
        return Outcome(
            json.dumps(await self._ingest(merchant, fetched, "get_product", snap), ensure_ascii=False)
        )

    async def _propose(self, args: dict[str, Any]) -> Outcome:
        merchant, lines = args["merchant"], args["lines"]
        if err := self._check_merchant(merchant):
            return Outcome(json.dumps({"error": err}), is_error=True)
        if not lines:
            return Outcome(json.dumps({"error": "cart is empty"}), is_error=True)
        proposal = Proposal(
            merchant=merchant,
            lines=[{"sku": ln["sku"], "qty": int(ln["qty"])} for ln in lines],
            score=int(args["score"]),
            rationale=str(args["rationale"])[:500],
            alternatives=[a["lines"] for a in args.get("alternatives", [])][:6],
        )
        async with db.session_scope() as s:
            await self._step(s, "agent", "propose_cart", f"{merchant} score={proposal.score}", merchant)
        return Outcome(
            json.dumps({"status": "received", "note": "the control plane is verifying the cart"}),
            proposal=proposal,
        )

    async def _ask(self, args: dict[str, Any]) -> Outcome:
        question = str(args["question"])[:300]
        async with db.session_scope() as s:
            await self._step(s, "agent", "ask_owner", question)
        return Outcome(json.dumps({"status": "asked"}), question=question)
