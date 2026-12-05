"""Journal tables (migration 0022). Company tables carry tenant_id and row-level security."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import BigInteger, Column, Date, DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from control_plane.models import _created, _tenant


def _jsonb(nullable: bool = False, **kw: Any) -> Any:
    """A JSONB column; pass default_factory for mutable defaults."""
    kw = kw or {"default": None}
    return Field(sa_column=Column(JSONB, nullable=nullable), **kw)


class Request(SQLModel, table=True):
    __tablename__ = "requests"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    number: str
    profile_code: str
    title: str
    status: str = "DRAFT"
    revision: int = 1
    purchase_mode: str = "SHOW_ME"
    priority: int = (
        2  # 1 low · 2 normal · 3 high · 4 urgent; ties go by created_at (first come, first served)
    )
    need_by: date | None = Field(default=None, sa_column=Column(Date, nullable=True))
    watch_until: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    budget_minor: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    currency: str | None = None
    criteria_json: dict = _jsonb(default_factory=dict)
    created_by: str | None = None
    created_at: datetime = _created()
    updated_at: datetime = _created()
    submitted_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )


class RequestRevision(SQLModel, table=True):
    __tablename__ = "request_revisions"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    request_id: int = Field(sa_column=Column(BigInteger, ForeignKey("requests.id"), nullable=False))
    revision: int
    criteria_json: dict = _jsonb()
    created_by: str | None = None
    created_at: datetime = _created()


class RequestLine(SQLModel, table=True):
    __tablename__ = "request_lines"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    request_id: int = Field(sa_column=Column(BigInteger, ForeignKey("requests.id"), nullable=False))
    revision: int
    line_no: int
    criteria_json: dict = _jsonb()
    qty: int = 1
    qty_bought: int = 0
    unit: str | None = None
    status: str = "OPEN"


class RequestEventRow(SQLModel, table=True):
    __tablename__ = "request_events"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    request_id: int = Field(sa_column=Column(BigInteger, ForeignKey("requests.id"), nullable=False))
    ts: datetime = _created()
    actor_type: str  # user | agent | system
    actor_id: str | None = None
    type: str
    data_json: dict = _jsonb(default_factory=dict)
    text_key: str


class RequestCounter(SQLModel, table=True):
    __tablename__ = "request_counters"
    tenant_id: str = Field(sa_column=Column(String, ForeignKey("tenants.id"), primary_key=True))
    last_number: int = 0


class Dictionary(SQLModel, table=True):
    __tablename__ = "dictionaries"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str | None = Field(
        default=None, sa_column=Column(String, ForeignKey("tenants.id"), nullable=True)
    )
    kind: str
    code: str
    label_ka: str
    label_en: str
    parent_code: str | None = None
    active: bool = True
    sort: int = 0


class FieldDefinition(SQLModel, table=True):
    __tablename__ = "field_definitions"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str | None = Field(
        default=None, sa_column=Column(String, ForeignKey("tenants.id"), nullable=True)
    )
    key: str
    value_type: str
    dictionary_kind: str | None = None
    tri_mode: bool = False
    label_ka: str
    label_en: str
    hint_ka: str = ""
    hint_en: str = ""
    placeholder_ka: str = ""
    placeholder_en: str = ""
    import_aliases: list = _jsonb(default_factory=list)
    match_mode: str | None = None  # how the agent compares it with an offer (migration 0027)
    created_by: str | None = None
    created_at: datetime = _created()


class IndustryField(SQLModel, table=True):
    __tablename__ = "industry_fields"
    id: int | None = Field(default=None, primary_key=True)
    profile_code: str
    field_key: str
    scope: str = "request"
    step: int | None = None
    required: bool = False
    min_value: str | None = None
    max_value: str | None = None
    max_length: int | None = None
    default_json: Any = _jsonb(nullable=True)
    sort: int = 0


class FieldConfig(SQLModel, table=True):
    __tablename__ = "field_configs"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    profile_code: str
    field_key: str
    visible: bool | None = None
    required: bool | None = None
    default_json: Any = _jsonb(nullable=True)
    hint_ka: str | None = None
    hint_en: str | None = None


class CompanyField(SQLModel, table=True):
    """A field a company added to its industry's journal form (migration 0025)."""

    __tablename__ = "company_fields"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    profile_code: str
    field_key: str
    scope: str = "request"
    step: int | None = None
    required: bool = False
    min_value: str | None = None
    max_value: str | None = None
    max_length: int | None = None
    default_json: Any = _jsonb(nullable=True)
    sort: int = 1000
    created_by: str | None = None
    created_at: datetime = _created()


class ImportBatch(SQLModel, table=True):
    __tablename__ = "import_batches"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    profile_code: str
    file_name: str
    file_sha256: str
    headers_json: list = _jsonb(default_factory=list)
    mapping_json: dict = _jsonb(default_factory=dict)
    rows_total: int = 0
    rows_valid: int = 0
    rows_skipped: int = 0
    status: str = "UPLOADED"
    request_ids: list = _jsonb(default_factory=list)
    created_by: str | None = None
    created_at: datetime = _created()


class ImportRow(SQLModel, table=True):
    __tablename__ = "import_rows"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    batch_id: int = Field(sa_column=Column(BigInteger, ForeignKey("import_batches.id"), nullable=False))
    row_no: int
    raw_json: dict = _jsonb(default_factory=dict)
    normalized_json: dict = _jsonb(default_factory=dict)
    errors_json: dict = _jsonb(default_factory=dict)
    suggestions_json: dict = _jsonb(default_factory=dict)


class ColumnMapping(SQLModel, table=True):
    __tablename__ = "column_mappings"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    profile_code: str
    header_alias: str
    target: str


class JournalOutbox(SQLModel, table=True):
    """Written in the submit transaction; the agent's worker picks it up (spec §4.1, transactional outbox)."""

    __tablename__ = "journal_outbox"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    topic: str
    payload_json: dict = _jsonb(default_factory=dict)
    created_at: datetime = _created()
    processed_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    attempts: int = 0


class Candidate(SQLModel, table=True):
    __tablename__ = "candidates"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    request_id: int = Field(sa_column=Column(BigInteger, ForeignKey("requests.id"), nullable=False))
    revision: int
    line_no: int = 0
    source: str
    external_ref: str
    offer_snapshot_json: dict = _jsonb(default_factory=dict)
    score: int
    match_json: list = _jsonb(default_factory=list)
    status: str = "NEW"
    reason: str | None = None
    found_at: datetime = _created()


class CandidateAssessment(SQLModel, table=True):
    """The analyst's advice on one candidate (ADR-0028 §B): rules or the LLM. Advice only, never a decision.

    Points are `{"code": str, "p": {...}}` (rule texts live in the database) or `{"text": {"ka", "en"}}`
    (the model's own words, length-capped)."""

    __tablename__ = "candidate_assessments"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    candidate_id: int = Field(sa_column=Column(BigInteger, ForeignKey("candidates.id"), nullable=False))
    mode: str  # rules | llm
    model: str | None = None
    recommendation: str  # BUY | WAIT | SKIP
    value_score: int
    confidence: int
    summary_json: dict = _jsonb(default_factory=dict)
    pros_json: list = _jsonb(default_factory=list)
    cons_json: list = _jsonb(default_factory=list)
    risks_json: list = _jsonb(default_factory=list)
    brief_hash: str
    created_at: datetime = _created()


class SourceOffer(SQLModel, table=True):
    """An offer the agent may match: a shared demo feed row (tenant_id NULL) or one a company's own connected
    source brought in (ADR-0025)."""

    __tablename__ = "source_offers"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str | None = Field(
        default=None, sa_column=Column(String, ForeignKey("tenants.id"), nullable=True)
    )
    profile_code: str
    source: str
    external_ref: str
    title: str
    price_minor: int = Field(sa_column=Column(BigInteger, nullable=False))
    currency: str
    attrs_json: dict = _jsonb(default_factory=dict)
    active: bool = True
    posted_at: datetime = _created()
    url: str | None = None
    fetched_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )


class AgentAdapter(SQLModel, table=True):
    """A source the agent can search for an industry (site, feed or API). Platform table."""

    __tablename__ = "agent_adapters"
    code: str = Field(primary_key=True)
    profile_code: str
    name_ka: str
    name_en: str
    kind: str
    base_url: str | None = None
    auth: str = "none"
    active: bool = True
    provider: str | None = None  # None: a demo feed; else a code in sources.registry (ADR-0025)
    config_json: dict = _jsonb(default_factory=dict)
    tenant_id: str | None = Field(  # None: offered to every company; else a company's own source (ADR-0028)
        default=None, sa_column=Column(String, ForeignKey("tenants.id"), nullable=True)
    )
    created_by: str | None = None


class AgentSettingDef(SQLModel, table=True):
    """One agent setting's description (the dictionary); company values live in company_agent_values."""

    __tablename__ = "agent_setting_defs"
    key: str = Field(primary_key=True)
    section: str
    value_type: str
    default_value: Any = _jsonb(nullable=True)
    unit: str | None = None
    min_value: str | None = None
    max_value: str | None = None
    options: list | None = _jsonb(nullable=True)
    is_locked: bool = False
    sum_group: str | None = None
    label_ka: str
    label_en: str
    hint_ka: str = ""
    hint_en: str = ""
    sort: int = 0


class CompanyAdapter(SQLModel, table=True):
    __tablename__ = "company_adapters"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    adapter_code: str
    enabled: bool
    updated_at: datetime = _created()
    environment: str | None = None
    settings_json: dict = _jsonb(default_factory=dict)
    status: str | None = None  # connected | error
    last_ok_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    last_fetch_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    last_error: str | None = None
    connected_by: str | None = None


class SourceCredential(SQLModel, table=True):
    """One secret a company gave for a source: encrypted, write-only (the last 4 characters come back)."""

    __tablename__ = "company_source_credentials"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    adapter_code: str
    field_key: str
    secret_enc: str
    last4: str
    updated_by: str | None = None
    updated_at: datetime = _created()


class CompanyAgentValue(SQLModel, table=True):
    __tablename__ = "company_agent_values"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: str = _tenant()
    setting_key: str
    value: Any = _jsonb()
    version: int
    created_by: str | None = None
    created_at: datetime = _created()
