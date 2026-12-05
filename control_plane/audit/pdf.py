"""Server-side PDF of the explanation receipt and the dispute pack (spec §8 `?format=pdf`, ADR-0017).

fpdf2 with a vendored DejaVu Sans (Latin + Georgian in one static font, permissive licence). Labels come from
the same `web/src/locales/*.json` as the UI, so ka and en stay in one place. The PDF renders the JSON
receipt: the JSON (and its hashes) stays the source of truth, and the PDF prints the hashes so it can be
checked against the audit chain. Characters the font lacks (e.g. ₾) are replaced, never dropped silently.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from fontTools.ttLib import TTFont
from fpdf import FPDF
from fpdf.enums import XPos, YPos
from fpdf.fonts import FontFace

from control_plane import clock

ROOT = Path(__file__).resolve().parents[2]
FONTS = Path(__file__).resolve().parents[1] / "assets" / "fonts"
LOCALES = ROOT / "web" / "src" / "locales"
INK, MUTED, GOLD, LINE = (22, 22, 24), (110, 110, 118), (176, 141, 66), (225, 225, 230)
_PARAM = re.compile(r"\{(\w+)\}")


@lru_cache
def _labels(lang: str) -> dict[str, str]:
    return json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))


@lru_cache
def _glyphs() -> frozenset[int]:
    return frozenset(TTFont(FONTS / "DejaVuSans.ttf").getBestCmap())


def safe(text: object) -> str:
    """Only characters the font can draw; ₾ becomes GEL, anything else unknown becomes '?'."""
    s = str(text if text is not None else "—").replace("₾", "GEL")
    glyphs = _glyphs()
    return "".join(ch if ord(ch) in glyphs or ch in "\n\t" else "?" for ch in s)


class _Doc(FPDF):
    def __init__(self, lang: str, title: str, ref: str) -> None:
        super().__init__(format="A4")
        self.lang, self.title_text, self.ref = lang, title, ref
        self.add_font("dv", "", str(FONTS / "DejaVuSans.ttf"))
        self.add_font("dv", "B", str(FONTS / "DejaVuSans-Bold.ttf"))
        self.set_auto_page_break(True, 18)
        self.set_margins(16, 16, 16)
        self.set_title(safe(title))
        self.set_creator("TrustZenix")
        self.alias_nb_pages()

    def t(self, key: str, **params: object) -> str:
        text = _labels(self.lang).get(key) or _labels("en").get(key) or key
        return safe(_PARAM.sub(lambda m: str(params.get(m.group(1), m.group(0))), text))

    def header(self) -> None:
        self.set_font("dv", "B", 9)
        self.set_text_color(*GOLD)
        self.cell(0, 5, "TRUSTZENIX", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_font("dv", "B", 15)
        self.set_text_color(*INK)
        self.cell(0, 8, safe(self.title_text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_font("dv", "", 8.5)
        self.set_text_color(*MUTED)
        self.cell(0, 5, safe(self.ref), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_draw_color(*LINE)
        self.line(16, self.get_y() + 2, 194, self.get_y() + 2)
        self.ln(5)

    def footer(self) -> None:
        self.set_y(-13)
        self.set_font("dv", "", 7.5)
        self.set_text_color(*MUTED)
        self.cell(0, 5, self.t("pdf.footer"), align="L")
        self.set_x(16)
        self.cell(0, 5, f"{self.page_no()}/{{nb}}", align="R")

    def section(self, title: str) -> None:
        if self.get_y() > 250:
            self.add_page()
        self.ln(2)
        self.set_font("dv", "B", 11)
        self.set_text_color(*INK)
        self.cell(0, 7, safe(title), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def kv(self, rows: list[tuple[str, object]]) -> None:
        for label, value in rows:
            if value is None or value == "":
                continue
            self.set_font("dv", "", 8.5)
            self.set_text_color(*MUTED)
            y = self.get_y()
            self.multi_cell(50, 5, safe(label), new_x=XPos.RIGHT, new_y=YPos.TOP)
            self.set_text_color(*INK)
            text = safe(value)
            self.set_font("dv", "", 7.6 if text.startswith("sha256:") else 9)
            self.multi_cell(0, 5, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            self.set_y(max(self.get_y(), y + 5))

    def para(self, text: object, italic_quote: bool = False) -> None:
        self.set_font("dv", "", 9.5)
        self.set_text_color(*INK)
        self.multi_cell(
            0, 5.2, safe(f"„{text}“" if italic_quote else text), new_x=XPos.LMARGIN, new_y=YPos.NEXT
        )

    def grid(self, head: list[str], rows: list[list[object]], widths: list[float], align: list[str]) -> None:
        with self.table(
            col_widths=widths,
            text_align=align,
            line_height=5.5,
            borders_layout="HORIZONTAL_LINES",
            headings_style=FontFace(emphasis="BOLD", color=MUTED, size_pt=8),
        ) as tbl:
            hr = tbl.row()
            for h in head:
                hr.cell(safe(h))
            self.set_font("dv", "", 8.5)
            for r in rows:
                row = tbl.row()
                for v in r:
                    row.cell(safe(v))
        self.ln(1)


def _when(value: object) -> str | None:
    """ISO timestamp → Tbilisi local `YYYY-MM-DD HH:MM`."""
    if not value:
        return None
    try:
        return clock.local(datetime.fromisoformat(str(value))).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(value)


def _gel(value: object) -> str:
    return f"{value} GEL" if value not in (None, "") else "—"


def _status(doc: _Doc, prefix: str, value: str | None) -> str:
    key = f"{prefix}.{value}"
    label = doc.t(key)
    return label if label != key else safe(value)


def _check_rows(doc: _Doc, checks: list[dict[str, Any]]) -> list[list[object]]:
    rows: list[list[object]] = []
    for c in checks:
        key = f"policy.{c['code']}"
        msg = doc.t(key, **(c.get("params") or {}))
        rows.append(
            [
                doc.t(f"check.{c['id']}"),
                _status(doc, "pdf.check", c["status"]),
                msg if msg != key else c.get("detail"),
            ]
        )
    return rows


def receipt(r: dict[str, Any], lang: str, generated_at: str) -> bytes:
    doc = _Doc(lang, "", "")
    doc.title_text = doc.t("pdf.receipt.title")
    doc.ref = f"{r['run_id']} · {doc.t('pdf.generated')} {generated_at}"
    doc.add_page()
    _receipt_body(doc, r)
    return bytes(doc.output())


def _receipt_body(doc: _Doc, r: dict[str, Any]) -> None:
    doc.kv(
        [
            (doc.t("pdf.status"), _status(doc, "status", r["status"])),
            (doc.t("pdf.mode"), doc.t("mode.hnp") if r.get("mode") == "hnp" else doc.t("pdf.mode.hp")),
            (doc.t("pdf.blocked"), r.get("blocked_reason")),
        ]
    )
    doc.section(doc.t("pdf.request"))
    doc.para(r["request"], italic_quote=True)
    if m := r.get("mandate"):
        doc.section(doc.t("pdf.mandate"))
        doc.para(m["source_text"], italic_quote=True)
        doc.kv(
            [
                (doc.t("pdf.mandate.id"), f"{m['id']} · v{m['version']}"),
                (doc.t("pdf.hash"), m["body_hash"]),
                (doc.t("pdf.key"), m["key_id"]),
                (doc.t("pdf.card"), m.get("card")),
            ]
        )
    if c := r.get("cart"):
        doc.section(doc.t("pdf.cart"))
        rows: list[list[object]] = [
            [ln["title"], doc.t(f"cat.{ln['category']}"), ln["qty"], _gel(ln["unit_price"])]
            for ln in c["lines"]
        ]
        doc.grid(
            [doc.t("pdf.item"), doc.t("pdf.category"), doc.t("pdf.qty"), doc.t("pdf.price")],
            rows,
            [70, 50, 20, 38],
            ["LEFT", "LEFT", "RIGHT", "RIGHT"],
        )
        doc.kv(
            [
                (doc.t("pdf.merchant"), c["merchant_id"]),
                (doc.t("pdf.total"), _gel(c["total"])),
                (doc.t("pdf.delivery_days"), c.get("delivery_days")),
                (doc.t("pdf.why"), c.get("rationale")),
                (doc.t("pdf.binding"), _binding(doc, c.get("binding"))),
                (doc.t("pdf.cart_hash"), c["cart_hash"]),
            ]
        )
    if p := r.get("policy"):
        doc.section(doc.t("pdf.policy", risk=p.get("risk_score")))
        doc.grid(
            [doc.t("pdf.check"), doc.t("pdf.result"), doc.t("pdf.detail")],
            _check_rows(doc, p["checks"]),
            [52, 28, 98],
            ["LEFT", "LEFT", "LEFT"],
        )
    if a := r.get("approval"):
        doc.section(doc.t("pdf.approval"))
        doc.kv(
            [
                (doc.t("pdf.status"), _status(doc, "pdf.approval", a["status"])),
                (doc.t("pdf.channel"), doc.t(f"channel.{a['channel']}")),
                (doc.t("pdf.signed_hash"), a.get("signed_hash")),
                (doc.t("pdf.decided_at"), _when(a.get("decided_at"))),
            ]
        )
    if pay := r.get("payment"):
        _payment(doc, pay)
    if d := r.get("delivery"):
        doc.section(doc.t("pdf.delivery"))
        doc.kv([(doc.t("pdf.verdict"), d.get("verdict"))])
    audit = r.get("audit") or {}
    ch = audit.get("chain") or {}
    doc.section(doc.t("pdf.audit"))
    doc.kv(
        [
            (
                doc.t("pdf.chain"),
                doc.t("pdf.chain.ok", n=ch.get("length"))
                if ch.get("valid")
                else doc.t("pdf.chain.broken", at=ch.get("broken_at")),
            ),
            (
                doc.t("pdf.events"),
                f"{audit.get('run_events')} · #{audit.get('first_seq')}–#{audit.get('last_seq')}",
            ),
            (doc.t("pdf.chain_of_mandates"), " → ".join(r.get("chain_of_mandates") or [])),
        ]
    )


def _binding(doc: _Doc, binding: dict[str, Any] | None) -> str | None:
    if not binding:
        return None
    return doc.t(
        "pdf.binding.value",
        status=_status(doc, "pdf.binding", binding.get("status")),
        agent=binding.get("agent_score", "—"),
        code=binding.get("recomputed_score", "—"),
    )


def _payment(doc: _Doc, pay: dict[str, Any]) -> None:
    doc.section(doc.t("pdf.payment"))
    sol = pay.get("solana") or {}
    unit = "USDC" if pay.get("rail") == "solana" else "GEL"
    doc.kv(
        [
            (doc.t("pdf.rail"), doc.t(f"pdf.rail.{pay.get('rail', 'tbc')}")),
            (doc.t("pdf.status"), pay.get("status")),
            (doc.t("pdf.held"), _gel(pay.get("held"))),
            (doc.t("pdf.captured"), _gel(pay.get("captured"))),
            (doc.t("pdf.returned"), _gel(pay.get("returned"))),
            (doc.t("pdf.payment_id"), pay.get("merchant_payment_id") or pay.get("id")),
            (doc.t("pdf.order"), pay.get("order_id")),
            (doc.t("pdf.settlement"), f"{sol.get('amount')} {unit} → {sol.get('to')}" if sol else None),
        ]
    )
    for tx in sol.get("transactions") or []:
        doc.kv([(f"{tx.get('kind')} · {tx.get('status')}", tx.get("signature"))])


def dispute_pack(pack: dict[str, Any], lang: str, generated_at: str) -> bytes:
    """The receipt with a refund/dispute cover page."""
    doc = _Doc(lang, "", "")
    doc.title_text = doc.t("pdf.dispute.title")
    doc.ref = f"{pack['payment_id']} · {doc.t('pdf.generated')} {generated_at}"
    doc.add_page()
    doc.kv(
        [
            (doc.t("pdf.payment_id"), pack.get("pay_id") or pack["payment_id"]),
            (doc.t("pdf.refund"), _gel(pack.get("refund_amount"))),
            (doc.t("pdf.reason"), pack.get("reason")),
        ]
    )
    doc.para(doc.t("pdf.dispute.note"))
    if inner := pack.get("receipt"):
        doc.add_page()
        _receipt_body(doc, inner)
    return bytes(doc.output())
