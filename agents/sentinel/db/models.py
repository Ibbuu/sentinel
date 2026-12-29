"""SQLAlchemy ORM models mirroring the ADR 0004 schema (Phase 1).

These map the tables the ``0001_phase1_core`` migration creates. The models
are the *query* surface; the migration is the source of truth for the DDL
(indexes, CHECK constraints, defaults, seed rows). Column names, types, and
nullability here are kept 1:1 with ADR 0004 so the ORM and the migration
never disagree — the integration tests prove that alignment against a real
Postgres.

Design rule (§2): raw SQL only in the migration. So these models declare
columns, primary keys, and foreign keys (needed to map and join), but not
indexes or CHECK constraints — those belong to the migration alone.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    LargeBinary,
    Numeric,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, ENUM, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base for every Sentinel table."""


class TenantScoped:
    """Mixin adding the ``tenant_id`` column present on every table but
    ``tenants`` (ADR 0004 §1). Declared once here; the repository layer is
    what enforces that every query filters on it."""

    tenant_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("tenants.id"), nullable=False)


# UUID primary keys are generated client-side (ADR 0004: an id is known
# before the DB round-trip, which is what makes correlation ids natural).
# Declared inline per model rather than via a helper so the ``Mapped[...]``
# typing stays unambiguous for mypy.


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class LeadershipEpoch(TenantScoped, Base):
    __tablename__ = "leadership_epochs"

    tenant_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("tenants.id"), primary_key=True)
    epoch: Mapped[int] = mapped_column(BigInteger, nullable=False)


class AuditStream(TenantScoped, Base):
    __tablename__ = "audit_streams"

    tenant_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("tenants.id"), primary_key=True)
    stream_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    head_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    head_digest: Mapped[str] = mapped_column(Text, nullable=False)
    acknowledged_sequence: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    acknowledged_digest: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("repeat('0', 64)")
    )


class AuditLedgerRecord(TenantScoped, Base):
    __tablename__ = "audit_records"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "stream_id"], ["audit_streams.tenant_id", "audit_streams.stream_id"]
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    stream_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    canonical_bytes: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    digest: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )


class AuditRetention(TenantScoped, Base):
    __tablename__ = "audit_retention"

    tenant_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("tenants.id"), primary_key=True)
    retention_days: Mapped[int] = mapped_column(Integer, nullable=False)
    archive_uri: Mapped[str | None] = mapped_column(Text)
    changed_by: Mapped[str] = mapped_column(Text, nullable=False)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )


class AuditArchive(TenantScoped, Base):
    __tablename__ = "audit_archives"
    __table_args__ = ()

    tenant_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("tenants.id"), primary_key=True)
    stream_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    from_sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    to_sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    archive_uri: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    external_checkpoint_digest: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )


class LLMUsage(TenantScoped, Base):
    __tablename__ = "llm_usage"

    tenant_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("tenants.id"), primary_key=True)
    run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    epoch: Mapped[int] = mapped_column(BigInteger, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, nullable=False)
    unknown_reason: Mapped[str | None] = mapped_column(Text)
    input_price: Mapped[Decimal | None] = mapped_column(Numeric)
    output_price: Mapped[Decimal | None] = mapped_column(Numeric)
    cache_read_price: Mapped[Decimal | None] = mapped_column(Numeric)
    cache_creation_price: Mapped[Decimal | None] = mapped_column(Numeric)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    total_tokens: Mapped[int | None] = mapped_column(BigInteger)
    cache_read_tokens: Mapped[int | None] = mapped_column(BigInteger)
    cache_creation_tokens: Mapped[int | None] = mapped_column(BigInteger)
    unsupported_details: Mapped[bool | None] = mapped_column(Boolean)
    estimated_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric)


class LLMRateLock(TenantScoped, Base):
    __tablename__ = "llm_rate_locks"

    tenant_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("tenants.id"), primary_key=True)


class LLMRatePermit(TenantScoped, Base):
    __tablename__ = "llm_rate_permits"

    tenant_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("tenants.id"), primary_key=True)
    run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WriteGate(TenantScoped, Base):
    __tablename__ = "write_gates"

    tenant_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("tenants.id"), primary_key=True)
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    changed_by: Mapped[str] = mapped_column(Text, nullable=False)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Incident(TenantScoped, Base):
    __tablename__ = "incidents"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    correlation_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    alert_source: Mapped[str] = mapped_column(Text, nullable=False)
    alert_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    reported_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # Ingestion dedup identity (ADR 0007). Nullable: added to a live table in
    # 0004; the ingesters always populate it going forward. The partial unique
    # index ix_incidents_dedup_active enforces one OPEN incident per
    # (tenant_id, fingerprint).
    fingerprint: Mapped[str | None] = mapped_column(Text, nullable=True)
    start_dispatch: Mapped[str | None] = mapped_column(Text, nullable=True)


class ManualReport(TenantScoped, Base):
    __tablename__ = "manual_reports"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    incident_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("incidents.id"), nullable=False, unique=True
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    suspected_service: Mapped[str | None] = mapped_column(Text, nullable=True)
    suspected_namespace: Mapped[str | None] = mapped_column(Text, nullable=True)
    severity: Mapped[str] = mapped_column(Text, nullable=False)
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ManualReportAttachment(TenantScoped, Base):
    __tablename__ = "manual_report_attachments"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    manual_report_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("manual_reports.id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    content_type: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    s3_key: Mapped[str] = mapped_column(Text, nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Plan(TenantScoped, Base):
    __tablename__ = "plans"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    incident_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("incidents.id"), nullable=False)
    steps: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    superseded_by: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("plans.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Evidence(TenantScoped, Base):
    __tablename__ = "evidence"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    incident_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("incidents.id"), nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Hypothesis(TenantScoped, Base):
    __tablename__ = "hypotheses"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    incident_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("incidents.id"), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[Decimal] = mapped_column(Numeric(3, 2), nullable=False)
    supporting_evidence: Mapped[list[UUID]] = mapped_column(ARRAY(Uuid), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Approval(TenantScoped, Base):
    __tablename__ = "approvals"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    incident_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("incidents.id"), nullable=False)
    proposed_action: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    expected_impact: Mapped[str] = mapped_column(Text, nullable=False)
    risk_score: Mapped[Decimal] = mapped_column(Numeric(3, 2), nullable=False)
    rollback_plan: Mapped[str] = mapped_column(Text, nullable=False)
    # Structured verification checks (ADR 0004 §Amendment). TEXT in 0001,
    # migrated to JSONB in 0003.
    verification: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    decision: Mapped[str | None] = mapped_column(Text, nullable=True)
    decision_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Set TRUE by the startup interrupted-thread scan (design §8, ADR 0007);
    # never auto-resumed. 0004 adds it NOT NULL DEFAULT FALSE.
    resumeable: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    decision_request: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    decision_submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resume_dispatch: Mapped[str | None] = mapped_column(Text, nullable=True)
    resume_confirmed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    resume_confirmation: Mapped[str | None] = mapped_column(Text, nullable=True)
    resume_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Remediation(TenantScoped, Base):
    __tablename__ = "remediations"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    incident_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("incidents.id"), nullable=False)
    approval_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("approvals.id"), nullable=False)
    action_type: Mapped[str] = mapped_column(Text, nullable=False)
    action_input: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    action_output: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    intent_guard: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    reconciled_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    reconciliation: Mapped[str | None] = mapped_column(Text, nullable=True)
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Verification(TenantScoped, Base):
    __tablename__ = "verifications"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    incident_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("incidents.id"), nullable=False)
    remediation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("remediations.id"), nullable=False
    )
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    checks_run: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    verified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Event(TenantScoped, Base):
    """The append-only events log / outbox (ADR 0004 §2, §3).

    ``BIGSERIAL`` primary key because insertion order is what the relay
    orders by. ``event_metadata`` maps to the ``metadata`` column — the
    attribute is renamed because ``metadata`` is reserved on the declarative
    base.
    """

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[UUID] = mapped_column(Uuid, nullable=False, unique=True)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    event_version: Mapped[int] = mapped_column(Integer, nullable=False)
    correlation_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    aggregate_type: Mapped[str] = mapped_column(Text, nullable=False)
    aggregate_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    event_metadata: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# The event_delivery_status ENUM type is created by the 0002 migration;
# create_type=False so the ORM references it without trying to (re)create it.
event_delivery_status = ENUM(
    "pending",
    "delivered",
    "dead_lettered",
    name="event_delivery_status",
    create_type=False,
)


class EventDelivery(TenantScoped, Base):
    """Per-subscriber delivery tracking for the outbox relay (ADR 0004
    amendment). One row per ``(event_id, subscriber)`` pair the outbox
    committed to deliver, with its own attempts, backoff, and dead-letter
    state. The 0002 migration owns this table's DDL.
    """

    __tablename__ = "event_deliveries"

    event_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("events.event_id", ondelete="CASCADE"), primary_key=True
    )
    subscriber: Mapped[str] = mapped_column(Text, primary_key=True)
    status: Mapped[str] = mapped_column(
        event_delivery_status, nullable=False, server_default="pending"
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    dead_lettered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


#: Every table name the migrations are expected to create. Used by the unit
#: test that proves the ORM covers the full ADR 0004 table set (0001 + 0002).
ALL_TABLES: tuple[str, ...] = (
    "tenants",
    "leadership_epochs",
    "audit_streams",
    "audit_records",
    "audit_retention",
    "audit_archives",
    "write_gates",
    "incidents",
    "manual_reports",
    "manual_report_attachments",
    "plans",
    "evidence",
    "hypotheses",
    "approvals",
    "remediations",
    "verifications",
    "events",
    "event_deliveries",
)
