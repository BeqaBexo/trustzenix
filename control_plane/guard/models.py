"""Guard Service tables (ADR-0024, migration 0030): transactions, append-only ledger, status log."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Numeric, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from control_plane.models import _created, _tenant


def _jsonb(default: Any) -> Any:
    return Field(default_factory=default, sa_column=Column(JSONB, nullable=False))


def _when(nullable: bool = True) -> Any:
    return Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=nullable))


def _minor() -> Any:
    return Field(default=0, sa_column=Column(BigInteger, nullable=False))


class PaymentTransaction(SQLModel, table=True):
    __tablename__ = "payment_transactions"
    id: str = Field(primary_key=True)  # transaction_id (UUID), the same through 110 → 0 and 120 → retry
    tenant_id: str = _tenant()
    request_id: int = Field(sa_column=Column(BigInteger, ForeignKey("requests.id"), nullable=False))
    line_no: int = 0
    candidate_id: int = Field(sa_column=Column(BigInteger, ForeignKey("candidates.id"), nullable=False))
    profile_code: str
    title: str
    source: str
    external_ref: str
    qty: int = 1
    amount_minor: int = _minor()  # base currency (limits and the bank)
    currency: str
    offer_amount_minor: int = _minor()  # in the offer's own currency
    offer_currency: str
    fx_rate: Decimal | None = Field(default=None, sa_column=Column(Numeric(18, 6), nullable=True))
    status: int = -1
    reason: str | None = None
    expires_at: datetime | None = _when()
    settled_at: datetime | None = _when()
    next_check_at: datetime | None = _when()
    rail: str = "tbc"
    bank_pay_id: str | None = None
    bank_status: str | None = None
    initiated_by: str = "user"  # user | agent
    created_by: str | None = None
    idempotency_key: str
    checks_json: list = _jsonb(list)
    rail_json: dict = _jsonb(dict)  # what a non-card rail needs later (Solana: order, buyer, payee, USDC)
    created_at: datetime = _created()
    updated_at: datetime = _created()


class LedgerEntry(SQLModel, table=True):
    __tablename__ = "ledger_entries"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    transaction_id: str = Field(
        sa_column=Column(String, ForeignKey("payment_transactions.id"), nullable=False, index=True)
    )
    kind: str  # RESERVE | RELEASE | SETTLE | ADJUST
    amount_minor: int = _minor()
    qty: int = 0
    tags_json: dict = _jsonb(dict)
    at: datetime = _created()


class TransactionLog(SQLModel, table=True):
    __tablename__ = "transaction_audit_logs"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    transaction_id: str = Field(
        sa_column=Column(String, ForeignKey("payment_transactions.id"), nullable=False, index=True)
    )
    from_status: int | None = None
    to_status: int
    event: str
    actor_type: str  # user | agent | system | bank
    actor_id: str | None = None
    data_json: dict = _jsonb(dict)
    at: datetime = _created()
