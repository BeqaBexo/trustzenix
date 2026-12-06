"""Database tables (spec §7). Amounts are BIGINT tetri; timestamps are timezone-aware."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Identity, Index, Numeric, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from control_plane import clock, tenancy


def _ts(nullable: bool = False, index: bool = False) -> Any:
    return Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=nullable, index=index),
    )


def _json(nullable: bool = False) -> Any:
    return Field(default=None, sa_column=Column(JSONB, nullable=nullable))


def _money(nullable: bool = False) -> Any:
    return Field(default=None if nullable else 0, sa_column=Column(BigInteger, nullable=nullable))


def _tenant() -> Any:
    """Company that owns the row (ADR-0020 §1): taken from the current context, never from the caller."""
    return Field(
        default_factory=tenancy.require,
        sa_column=Column(String, ForeignKey("tenants.id"), nullable=False, index=True),
    )


def _tenant_or_platform() -> Any:
    """NULL = a platform row (shared merchants, the platform audit chain)."""
    return Field(
        default_factory=tenancy.current,
        sa_column=Column(String, ForeignKey("tenants.id"), nullable=True, index=True),
    )


def _created() -> Any:
    return Field(
        default_factory=clock.now,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=text("now()")),
    )


class IndustryProfile(SQLModel, table=True):
    """An industry plugin registered as data (spec v2.1 §3.4, migration 0016). Platform table."""

    __tablename__ = "industry_profiles"
    code: str = Field(primary_key=True)
    version: int = 1
    lifecycle: str  # INSTANT_PAY | INSTANT_WALLET_TRANSFER (migration 0019)
    name_ka: str
    name_en: str
    attribute_schema_json: dict = _json()
    rule_schema_json: dict = _json()
    template_json: dict = _json()  # 24 h limit + source kind (parameters: industry_parameters)
    default_settings_json: dict = _json()  # a new company of this type starts here (migration 0020)


class IndustryParameter(SQLModel, table=True):
    """The dictionary: one parameter an industry type needs (migration 0021). Platform table."""

    __tablename__ = "industry_parameters"
    id: int | None = Field(default=None, primary_key=True)
    profile_code: str = Field(foreign_key="industry_profiles.code")
    key: str
    value_type: str  # money | percent | int | number | list | labels | label | bool
    unit: str | None = None
    options: list | None = Field(default=None, sa_column=Column(JSONB, nullable=True))
    path: str  # where the industry plugin's settings keep it (industries/paths.py)
    section: str = "more"  # main | more
    is_editable: bool = True
    is_locked: bool = False
    sort: int = 0
    default_value: Any = Field(default=None, sa_column=Column(JSONB, nullable=True))


class IndustryParameterValue(SQLModel, table=True):
    """A company's value for one parameter (key → value); a change is a new row with the next version."""

    __tablename__ = "industry_parameter_values"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    profile_code: str
    parameter_key: str
    value: Any = Field(default=None, sa_column=Column(JSONB, nullable=False))
    version: int
    created_by: str | None = None
    created_at: datetime = _created()


class DemoCompany(SQLModel, table=True):
    """One company a demo visitor gets a private copy of (spec v2.1 §2.1). Platform table."""

    __tablename__ = "demo_companies"
    key: str = Field(primary_key=True)
    profile_code: str = Field(foreign_key="industry_profiles.code")
    business: str
    business_ka: str
    website: str | None = None
    base_currency: str = "GEL"
    sort: int = 0
    show_in_demo: bool = True  # the demo shows only flagged rows (migration 0018)


class PlatformSetting(SQLModel, table=True):
    """Platform-wide values an admin changes in the database (migration 0015). No RLS, app role reads only."""

    __tablename__ = "platform_settings"
    key: str = Field(primary_key=True)
    value: str = ""
    note: str = ""


class Plan(SQLModel, table=True):
    __tablename__ = "plans"
    id: str = Field(primary_key=True)
    name: str
    limits_json: dict = _json()


class Tenant(SQLModel, table=True):
    """A company (ADR-0020). Platform table: readable without a company context, no RLS."""

    __tablename__ = "tenants"
    id: str = Field(primary_key=True)
    slug: str = Field(sa_column=Column(String, nullable=False, unique=True))  # the /c/{slug} in URLs
    business: str  # legal name, English
    business_ka: str | None = None  # legal name, Georgian
    person: str  # contact person shown on receipts
    role: str
    plan_id: str = Field(foreign_key="plans.id")
    legal_form: str | None = None  # llc | ie | jsc | lp | coop | ngo | other
    id_code: str | None = None  # 9-digit company ID, or the 11-digit personal number of an IE
    legal_address: str | None = None
    phone: str | None = None
    vat_payer: bool = False
    status: str = "unverified"  # unverified | verified | suspended (ADR-0020 §3a)
    kind: str = "company"  # company | individual (a personal workspace, ADR-0021 §5)
    industry: str | None = None
    size_band: str | None = None  # 1-10 | 11-50 | 51-200 | 200+
    verified_at: datetime | None = _ts(nullable=True)
    representative_confirmed_at: datetime | None = _ts(nullable=True)
    is_demo: bool = False  # a visitor's temporary demo company, purged after expires_at
    expires_at: datetime | None = _ts(nullable=True)
    profile_code: str | None = Field(default=None, foreign_key="industry_profiles.code")  # spec v2.1 §4.1
    base_currency: str = "GEL"  # limits are counted in this currency (§6.4)
    timezone: str = "Asia/Tbilisi"  # calendar limit windows use it (§1)
    website: str | None = None
    demo_key: str | None = None  # which demo_companies row a visitor's copy came from
    created_at: datetime = _created()


class Merchant(SQLModel, table=True):
    """Registry merchant_id → public key + payee (§9.2). Payee changes need a new registry entry."""

    __tablename__ = "merchants"
    tenant_id: str | None = _tenant_or_platform()
    id: str = Field(primary_key=True)
    name_ka: str
    name_en: str
    url: str
    public_key_b64: str
    payee: str
    trust: int = 90
    active: bool = True
    currency: str = "GEL"  # GEL | USD — prices in other currencies are converted at the NBG rate (ADR-0014)
    accepted_rails: list = Field(default_factory=lambda: ["tbc"], sa_column=Column(JSONB, nullable=False))
    solana_wallet: str | None = None  # payee public key, from the server registry only (R3, ADR-0016)
    created_at: datetime = _created()


class MerchantCatalog(SQLModel, table=True):
    """Hosted merchant's current price list (ADR-0013); earlier versions live on in the audit chain."""

    __tablename__ = "merchant_catalogs"
    tenant_id: str | None = _tenant_or_platform()
    merchant_id: str = Field(primary_key=True)
    version: int = 1
    csv_sha256: str
    rows_json: list = Field(default=None, sa_column=Column(JSONB, nullable=False))
    imported_at: datetime = _created()


class Mandate(SQLModel, table=True):
    __tablename__ = "mandates"
    __table_args__ = (
        Index(
            "uq_one_active_mandate_per_agent",
            "tenant_id",
            "agent_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )
    tenant_id: str = _tenant()
    pk: int | None = Field(default=None, primary_key=True)
    id: str = Field(index=True)
    version: int
    agent_id: str
    status: str  # draft | pending_card | active | superseded | revoked
    body_json: dict = _json()
    body_hash: str
    signature: str
    key_id: str
    rec_id_enc: str | None = None
    card_mask: str | None = None
    binding_pay_id: str | None = None
    flitt_token_enc: str | None = None  # Flitt rectoken of a card bound through Flitt (ADR-0028)
    flitt_card_mask: str | None = None
    flitt_binding_id: str | None = None  # the Flitt checkout order of a binding in progress (ADR-0031)
    created_at: datetime = _created()
    activated_at: datetime | None = _ts(nullable=True)


class Run(SQLModel, table=True):
    __tablename__ = "runs"
    tenant_id: str = _tenant()
    id: str = Field(primary_key=True)
    mandate_id: str = Field(index=True)
    mandate_version: int
    request_text: str
    lang: str = "ka"
    # running | awaiting_owner | awaiting_approval | paying | paid_hold | completed | blocked
    # | cancelled | payment_failed | pending_bank
    status: str = "running"
    blocked_reason: str | None = None
    attack_scenario: str | None = None
    mode: str = "hp"  # hp = the owner asked now · hnp = a repeat order ran without the owner (US-16)
    repeat_id: str | None = Field(default=None, index=True)
    agent_question: str | None = None
    unavailable_merchants: list = _json(nullable=True)
    created_at: datetime = _created()
    updated_at: datetime = _created()


class RunStep(SQLModel, table=True):
    __tablename__ = "run_steps"
    tenant_id: str = _tenant()
    id: int | None = Field(default=None, primary_key=True)
    run_id: str = Field(index=True)
    at: datetime = _created()
    kind: str  # tool | firewall | agent | policy | approval | payment | delivery | system
    name: str
    merchant: str | None = None
    result: str
    data: dict | None = _json(nullable=True)


class Intent(SQLModel, table=True):
    __tablename__ = "intents"
    tenant_id: str = _tenant()
    id: str = Field(primary_key=True)
    run_id: str = Field(index=True)
    mandate_id: str
    parent_hash: str
    body_json: dict = _json()
    body_hash: str
    expires_at: datetime = _ts()


class Offer(SQLModel, table=True):
    """Clean, typed fields after the quarantine (§10.2). Never contains raw merchant text."""

    __tablename__ = "offers"
    tenant_id: str = _tenant()
    id: int | None = Field(default=None, primary_key=True)
    run_id: str = Field(index=True)
    merchant_id: str
    sku: str
    title: str
    category: str
    unit: str
    price_minor: int = _money()
    stock: int
    delivery_days: int
    quality: int
    description: str
    risk_flags: list = _json()
    raw_ref: int | None = None
    # Foreign-currency offers (ADR-0014): price_minor is GEL; the original and the frozen rate are kept
    currency: str = "GEL"
    price_orig_minor: int | None = _money(nullable=True)
    fx_rate: Decimal | None = Field(default=None, sa_column=Column(Numeric(14, 6), nullable=True))
    fx_quantity: int | None = None
    fx_date: date | None = None


class QuarantineRaw(SQLModel, table=True):
    """Raw merchant text that tripped a detector. Never reaches the agent."""

    __tablename__ = "quarantine_raw"
    tenant_id: str = _tenant()
    id: int | None = Field(default=None, primary_key=True)
    run_id: str = Field(index=True)
    merchant_id: str
    sku: str
    raw_text: str
    detector_hits: list = _json()
    created_at: datetime = _created()


class Cart(SQLModel, table=True):
    __tablename__ = "carts"
    tenant_id: str = _tenant()
    id: str = Field(primary_key=True)
    run_id: str = Field(index=True)
    intent_id: str
    merchant_id: str
    payee: str
    body_json: dict = _json()
    total_minor: int = _money()
    search_total_minor: int = _money()
    quote_id: str
    merchant_sig: str
    price_valid_until: datetime = _ts()
    delivery_days: int
    agent_score: int
    rationale: str
    binding_json: dict = _json()
    cart_hash: str = Field(index=True)
    created_at: datetime = _created()


class PolicyDecision(SQLModel, table=True):
    __tablename__ = "policy_decisions"
    tenant_id: str = _tenant()
    id: int | None = Field(default=None, primary_key=True)
    cart_id: str = Field(index=True)
    decision: str  # allow | needs_approval | deny
    checks_json: list = _json()
    risk_score: int
    created_at: datetime = _created()


class Approval(SQLModel, table=True):
    __tablename__ = "approvals"
    tenant_id: str = _tenant()
    id: str = Field(primary_key=True)
    cart_id: str = Field(index=True)
    run_id: str = Field(index=True)
    channel: str  # web | telegram | sms | ciba_mock
    status: str = "pending"  # pending | approved | rejected | expired
    signed_hash: str | None = None
    signature: str | None = None
    reason: str | None = None
    decided_at: datetime | None = _ts(nullable=True)
    expires_at: datetime = _ts()
    created_at: datetime = _created()
    # TBC ID CIBA (US-17): the bank's backchannel request while the owner decides in the bank app
    ciba_auth_req_id: str | None = None
    ciba_interval_s: int | None = None
    ciba_next_poll_at: datetime | None = _ts(nullable=True)
    ciba_expires_at: datetime | None = _ts(nullable=True)


class ApprovalLink(SQLModel, table=True):
    __tablename__ = "approval_links"
    tenant_id: str = _tenant()
    id: int | None = Field(default=None, primary_key=True)
    approval_id: str = Field(index=True)
    code_sha256: str = Field(unique=True)
    expires_at: datetime = _ts()
    used_at: datetime | None = _ts(nullable=True)
    attempts: int = 0
    otp_sha256: str | None = None  # set when the link opened a step-up approval (risk ≥ 60)


class PaymentToken(SQLModel, table=True):
    __tablename__ = "payment_tokens"
    tenant_id: str = _tenant()
    id: str = Field(primary_key=True)
    cart_id: str = Field(index=True)
    cart_hash: str
    mandate_id: str
    amount_minor: int = _money()
    payee: str
    body_json: dict = _json()
    expires_at: datetime = _ts()
    used_at: datetime | None = _ts(nullable=True)
    revoked_at: datetime | None = _ts(nullable=True)
    created_at: datetime = _created()


class Payment(SQLModel, table=True):
    __tablename__ = "payments"
    tenant_id: str = _tenant()
    id: str = Field(primary_key=True)
    run_id: str | None = Field(default=None, index=True)
    token_id: str | None = None
    cart_id: str | None = None
    mandate_id: str | None = None
    purpose: str = "purchase"  # purchase | card_binding | seed
    provider: str
    pay_id: str | None = Field(default=None, index=True)
    merchant_payment_id: str = Field(index=True)
    currency: str = "GEL"  # GEL (tetri) | USDC (6-decimal base units, Solana rail — never in the bank caps)
    status: str  # local: creating | pending_bank, then TPay statuses (§2.2)
    amount_minor: int = _money()
    confirmed_minor: int = _money()
    returned_minor: int = _money()
    order_id: str | None = None
    raw_last_json: dict | None = _json(nullable=True)
    hold_deadline: datetime | None = _ts(nullable=True)
    created_at: datetime = _created()
    updated_at: datetime = _created()


class Delivery(SQLModel, table=True):
    __tablename__ = "deliveries"
    tenant_id: str = _tenant()
    id: int | None = Field(default=None, primary_key=True)
    payment_id: str = Field(index=True)
    expected_json: list = _json()
    delivered_json: list = _json()
    evidence_ref: str | None = None
    verdict: str  # full | partial | none
    captured_minor: int = _money()
    created_at: datetime = _created()


class Refund(SQLModel, table=True):
    __tablename__ = "refunds"
    tenant_id: str = _tenant()
    id: str = Field(primary_key=True)
    payment_id: str = Field(index=True)
    amount_minor: int = _money()
    reason: str
    status: str
    dispute_pack_json: dict | None = _json(nullable=True)
    created_at: datetime = _created()


class NotificationPrefs(SQLModel, table=True):
    __tablename__ = "notification_prefs"
    tenant_id: str = Field(
        default_factory=tenancy.require,
        sa_column=Column(String, ForeignKey("tenants.id"), primary_key=True),
    )
    phone: str | None = None
    phone_verified: bool = False
    quiet_hours_json: dict = _json()
    events_json: dict = _json()
    pending_otp_sha256: str | None = None
    pending_phone: str | None = None
    otp_expires_at: datetime | None = _ts(nullable=True)


class NotificationEvent(SQLModel, table=True):
    """What a company can be told about (migrations 0029, 0034): when it is sent, by which channels,
    whether it ignores quiet hours, whether a minimum amount applies. Platform table (notify/events.json)."""

    __tablename__ = "notification_events"
    code: str = Field(primary_key=True)
    label_ka: str
    label_en: str
    sort: int = 0
    group_code: str = "agent"
    desc_ka: str = ""
    desc_en: str = ""
    channels: list = Field(default_factory=list, sa_column=Column(JSONB, nullable=False, server_default="[]"))
    default_channels: list = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False, server_default="[]")
    )
    urgent: bool = False  # sent in quiet hours too
    amount_based: bool = False  # a company may set a minimum amount


class NotificationGroup(SQLModel, table=True):
    """A heading for events in the settings screen (migration 0034). Platform table."""

    __tablename__ = "notification_groups"
    code: str = Field(primary_key=True)
    name_ka: str
    name_en: str
    sort: int = 0


class NotificationTemplate(SQLModel, table=True):
    """A company's own wording of one message (ADR-0028 amendment): ka + en; no row = the platform default
    (content_texts `nt.msg.<code>`). Checked before saving: only the default's placeholders, no links."""

    __tablename__ = "notification_templates"
    tenant_id: str = Field(
        default_factory=tenancy.require,
        sa_column=Column(String, ForeignKey("tenants.id"), primary_key=True),
    )
    code: str = Field(primary_key=True)
    ka: str
    en: str
    updated_by: str | None = None
    updated_at: datetime = _created()


class NotificationRule(SQLModel, table=True):
    """A company's rule for one event (migration 0034): on or off, which channels for the company's own number
    and the listed recipients, and the minimum amount below which nothing but the web notice is sent."""

    __tablename__ = "notification_rules"
    tenant_id: str = Field(
        default_factory=tenancy.require,
        sa_column=Column(String, ForeignKey("tenants.id"), primary_key=True),
    )
    event: str = Field(primary_key=True, foreign_key="notification_events.code")
    enabled: bool = True
    channels: list = Field(default_factory=list, sa_column=Column(JSONB, nullable=False, server_default="[]"))
    min_amount_minor: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    updated_by: str | None = None
    updated_at: datetime = _created()


class NotificationRecipient(SQLModel, table=True):
    """A phone number or e-mail address that receives one event (migration 0029)."""

    __tablename__ = "notification_recipients"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    event: str
    channel: str  # sms | email
    address: str
    label: str | None = None
    active: bool = True
    created_by: str | None = None
    created_at: datetime = _created()


class Notification(SQLModel, table=True):
    __tablename__ = "notifications"
    tenant_id: str = _tenant()
    id: int | None = Field(default=None, primary_key=True)
    event: str
    channel: str
    status: str
    destination_masked: str | None = None
    provider_msg_id: str | None = None
    cost_minor: int = _money()
    created_at: datetime = _created()
    # Outbox fields (ADR-0012): queued rows are sent by a worker outside any DB transaction
    payload_json: dict | None = _json(nullable=True)
    approval_id: str | None = Field(default=None, index=True)
    attempts: int = 0
    next_attempt_at: datetime | None = _ts(nullable=True)
    sent_at: datetime | None = _ts(nullable=True)
    last_error: str | None = None


class TelegramState(SQLModel, table=True):
    """getUpdates offset (ADR-0012), one row."""

    __tablename__ = "telegram_state"
    id: int = Field(default=1, primary_key=True)
    update_offset: int = Field(default=0, sa_column=Column(BigInteger, nullable=False, server_default="0"))


class AuditLog(SQLModel, table=True):
    """Append-only hash chain (§7). UPDATE/DELETE are rejected by a database trigger."""

    __tablename__ = "audit_log"
    __table_args__ = (Index("uq_audit_chain_seq", text("coalesce(tenant_id, '')"), "seq", unique=True),)
    id: int | None = Field(
        default=None, sa_column=Column(BigInteger, Identity(always=True), primary_key=True)
    )
    tenant_id: str | None = _tenant_or_platform()  # one chain per company; NULL = the platform chain
    seq: int
    ts: datetime = _ts()
    actor: str  # agent | policy | human | bank | system | firewall | merchant
    event: str
    run_id: str | None = Field(default=None, index=True)
    payload_json: dict = _json()
    prev_hash: str
    hash: str


class KillSwitch(SQLModel, table=True):
    """One per company (ADR-0020 §1)."""

    __tablename__ = "kill_switch"
    tenant_id: str = Field(
        default_factory=tenancy.require,
        sa_column=Column(String, ForeignKey("tenants.id"), primary_key=True),
    )
    engaged: bool = False
    engaged_by: str | None = None
    engaged_at: datetime | None = _ts(nullable=True)
    reason: str | None = None


class IdempotencyKey(SQLModel, table=True):
    __tablename__ = "idempotency_keys"
    tenant_id: str = Field(
        default_factory=tenancy.require,
        sa_column=Column(String, ForeignKey("tenants.id"), primary_key=True),
    )
    key: str = Field(primary_key=True)
    endpoint: str = Field(primary_key=True)
    request_hash: str
    status_code: int
    response_json: dict | list | None = _json(nullable=True)
    created_at: datetime = _created()


class ReceiptDocument(SQLModel, table=True):
    """An issued receipt (ADR-0011): numbered once, frozen, its sha256 recorded in the audit chain."""

    __tablename__ = "receipt_documents"
    __table_args__ = (Index("uq_receipt_number_per_tenant", "tenant_id", "number", unique=True),)
    tenant_id: str = _tenant()
    seq: int | None = Field(
        default=None, sa_column=Column(BigInteger, Identity(always=True), primary_key=True)
    )
    number: str
    kind: str  # payment | refund | verification
    source_id: str
    run_id: str | None = None
    amount_minor: int = _money()
    operation_at: datetime = _ts()
    issued_at: datetime = _created()
    doc_json: dict = _json()
    doc_hash: str


class FxRate(SQLModel, table=True):
    """National Bank of Georgia official rate, cached per day (informational equivalents only)."""

    __tablename__ = "fx_rates"
    rate_date: date = Field(primary_key=True)
    code: str = Field(primary_key=True)
    quantity: int
    rate: Decimal = Field(sa_column=Column(Numeric(14, 6), nullable=False))
    fetched_at: datetime = _created()


class FxSync(SQLModel, table=True):
    """One NBG sync per Tbilisi day (ADR-0014): a lease so several instances fetch once."""

    __tablename__ = "fx_sync"
    sync_date: date = Field(primary_key=True)
    status: str  # running | ok | failed
    attempts: int = 0
    rates: int = 0
    lease_until: datetime | None = _ts(nullable=True)
    finished_at: datetime | None = _ts(nullable=True)


# ── Accounts (ADR-0015) ────────────────────────────────────────────────────────────────────────────────
class User(SQLModel, table=True):
    __tablename__ = "users"
    id: str = Field(primary_key=True)
    tenant_id: str | None = Field(default=None, index=True)  # the company in use (switcher: ADR-0020 §3)
    email: str = Field(sa_column=Column(String, nullable=False, unique=True))  # case-folded
    role: str = "owner"
    password_hash: str | None = None
    password_changed_at: datetime | None = _ts(nullable=True)
    email_verified_at: datetime | None = _ts(nullable=True)
    totp_secret_enc: str | None = None
    totp_enabled_at: datetime | None = _ts(nullable=True)
    totp_last_step: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    preferred_rail: str = "tbc"  # tbc | solana (RailRouter, ADR-0016)
    # Profile and onboarding (ADR-0021)
    first_name: str | None = None
    last_name: str | None = None
    lang: str = "ka"
    phone_e164: str | None = None  # unique once verified (partial unique index)
    phone_verified_at: datetime | None = _ts(nullable=True)
    birth_date: date | None = None
    personal_no_enc: str | None = None  # Fernet; shown as its last 3 digits only
    account_type: str | None = None  # company | individual
    google_sub: str | None = Field(default=None, sa_column=Column(String, nullable=True, unique=True))
    is_demo: bool = False
    onboarding_step: int = 1
    onboarding_done_at: datetime | None = _ts(nullable=True)
    status: str = "active"  # active | frozen | deleting
    created_at: datetime = _created()


class Membership(SQLModel, table=True):
    """A person in a company. One role: every member is a manager (ADR-0021 §6)."""

    __tablename__ = "memberships"
    user_id: str = Field(foreign_key="users.id", primary_key=True)
    tenant_id: str = Field(foreign_key="tenants.id", primary_key=True)
    job_title: str | None = None  # profile only: director | owner | finance | procurement | other
    status: str = "active"
    created_at: datetime = _created()


class OneTimeCode(SQLModel, table=True):
    """6-digit codes sent by email or SMS; only an HMAC is stored (ADR-0021 §4, §5)."""

    __tablename__ = "one_time_codes"
    id: int | None = Field(
        default=None, sa_column=Column(BigInteger, Identity(always=True), primary_key=True)
    )
    user_id: str = Field(foreign_key="users.id", index=True)
    purpose: str  # email_verify | phone_verify
    code_hmac: str
    target: str | None = None
    attempts: int = 0
    expires_at: datetime = _ts()
    used_at: datetime | None = _ts(nullable=True)
    created_at: datetime = _created()


class Consent(SQLModel, table=True):
    """What the person agreed to, which version, when and from where (Law on Personal Data Protection)."""

    __tablename__ = "consents"
    id: int | None = Field(
        default=None, sa_column=Column(BigInteger, Identity(always=True), primary_key=True)
    )
    user_id: str = Field(foreign_key="users.id", index=True)
    kind: str  # terms | privacy | marketing
    doc_version: str
    granted_at: datetime = _ts()
    withdrawn_at: datetime | None = _ts(nullable=True)
    ip: str | None = None
    user_agent: str | None = None


class RecoveryCode(SQLModel, table=True):
    __tablename__ = "recovery_codes"
    id: int | None = Field(default=None, primary_key=True)
    user_id: str = Field(index=True)
    code_hash: str
    used_at: datetime | None = _ts(nullable=True)


class UserSession(SQLModel, table=True):
    """Server-side session: only the SHA-256 of the cookie value is stored."""

    __tablename__ = "user_sessions"
    id_hash: str = Field(primary_key=True)
    user_id: str = Field(index=True)
    csrf_token: str
    mfa_pending: bool = False  # kept in step with stage == "mfa"
    stage: str = "full"  # mfa | onboarding | full (ADR-0021 §2): what this session may do
    created_at: datetime = _created()
    last_seen_at: datetime = _ts()
    expires_at: datetime = _ts()
    stepup_at: datetime | None = _ts(nullable=True)
    revoked_at: datetime | None = _ts(nullable=True)
    ip: str | None = None
    user_agent: str | None = None


class AuthToken(SQLModel, table=True):
    """Single-use email tokens (verify_email | reset_password); only the SHA-256 is stored."""

    __tablename__ = "auth_tokens"
    token_sha256: str = Field(primary_key=True)
    user_id: str = Field(index=True)
    purpose: str
    expires_at: datetime = _ts()
    used_at: datetime | None = _ts(nullable=True)
    created_at: datetime = _created()


class AuthThrottle(SQLModel, table=True):
    """Failed sign-ins per account and per IP (keys are hashes, never raw emails)."""

    __tablename__ = "auth_throttle"
    key: str = Field(primary_key=True)
    failures: int = 0
    window_start: datetime = _ts()
    lockouts: int = 0
    locked_until: datetime | None = _ts(nullable=True)


# ── Solana rail (spec-solana §5.1, ADR-0016) ──────────────────────────────────────────────────────────
class WalletKey(SQLModel, table=True):
    """A key sealed by the WalletVault (AES-256-GCM envelope). Never plaintext, never logged."""

    __tablename__ = "wallet_keys"
    id: int | None = Field(default=None, primary_key=True)
    kind: str  # fee_payer | escrow | agent | managed | faucet (localnet)
    user_id: str | None = Field(default=None, index=True)
    pubkey: str = Field(sa_column=Column(String, nullable=False, unique=True))
    enc_dek: bytes
    enc_secret: bytes
    nonce: bytes
    created_at: datetime = _created()
    destroyed_at: datetime | None = _ts(nullable=True)


class PaymentMethod(SQLModel, table=True):
    __tablename__ = "payment_methods"
    tenant_id: str = _tenant()
    id: str = Field(primary_key=True)
    user_id: str = Field(index=True)
    rail: str  # solana (the card stays on the mandate, main spec §6)
    mode: str  # delegate | managed
    display: str  # 7xKX…9fQ2
    sol_owner: str  # wallet that owns the USDC account
    sol_ata: str
    agent_pubkey: str | None = None  # delegate mode: the agent key the allowance is granted to
    delegated_base: int = _money()
    status: str  # pending | active | revoked
    approve_signature: str | None = None
    created_at: datetime = _created()
    updated_at: datetime = _created()
    last_used_at: datetime | None = _ts(nullable=True)


class SolanaTx(SQLModel, table=True):
    """Every transaction we build: the signature is stored before it is sent (spec §4.4)."""

    __tablename__ = "solana_txs"
    tenant_id: str | None = _tenant_or_platform()  # NULL = platform transactions (faucet, fee payer)
    id: int | None = Field(default=None, primary_key=True)
    order_id: str = Field(index=True)  # payment id, or the payment method id for approve/revoke
    kind: str  # approve | revoke | hold | settle | refund | faucet
    signature: str = Field(sa_column=Column(String, nullable=False, unique=True))
    amount_base: int = _money()
    refund_base: int = _money()
    memo: str
    blockhash: str
    last_valid_block_height: int = Field(sa_column=Column(BigInteger, nullable=False))
    status: str  # built | sent | confirmed | failed | expired
    slot: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    error: str | None = None
    created_at: datetime = _created()
    updated_at: datetime = _created()


class WalletChallenge(SQLModel, table=True):
    """Single-use, 5-minute challenges: SIWS nonce, or the message hash of a transaction we built."""

    __tablename__ = "wallet_challenges"
    id: str = Field(primary_key=True)
    user_id: str = Field(index=True)
    purpose: str  # siws | approve | revoke
    address: str
    value: str  # the message text (siws) or sha256 of the message bytes we built
    method_id: str | None = None
    expires_at: datetime = _ts()
    used_at: datetime | None = _ts(nullable=True)
    created_at: datetime = _created()


class RailState(SQLModel, table=True):
    """Per-rail kill switch, raised by the escrow reconciler (spec §2.3) or by the owner."""

    __tablename__ = "rail_state"
    rail: str = Field(primary_key=True)
    halted: bool = False
    reason: str | None = None
    last_check_json: dict | None = _json(nullable=True)
    updated_at: datetime = _created()


class RepeatOrder(SQLModel, table=True):
    """US-16 Human-Not-Present repeat purchase: the same task on a schedule, paid autonomously only up to
    min(max_total, mandate approval threshold); anything above asks the owner as usual."""

    __tablename__ = "repeat_orders"
    tenant_id: str = _tenant()
    id: str = Field(primary_key=True)
    request_text: str
    lang: str = "ka"
    weekdays: list = Field(default_factory=list, sa_column=Column(JSONB, nullable=False))  # 0 = Monday
    at_time: str  # HH:MM, Asia/Tbilisi
    max_total_minor: int = _money()
    active: bool = True
    next_run_at: datetime | None = _ts(nullable=True, index=True)
    last_run_id: str | None = None
    last_run_at: datetime | None = _ts(nullable=True)
    created_at: datetime = _created()
    updated_at: datetime = _created()
