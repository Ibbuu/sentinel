"""Tenant-scoped repository — the only place queries are built (design §2).

Every method is scoped by the ``tenant_id`` the repository was constructed
with. In Phase 1 that scoping is a discipline enforced here in the ORM
layer; a future phase adds Postgres row-level security so it is enforced by
the database too (ADR 0004 §1). Because of that, *no query anywhere else in
the codebase touches these tables directly* — they go through this class.

Chunk 1 implements the incident aggregate plus two children (plans,
evidence) to establish the pattern and prove tenant scoping. The remaining
aggregates get their repository methods in the chunks that first need them.
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.db.models import (
    Approval,
    Evidence,
    Hypothesis,
    Incident,
    ManualReport,
    ManualReportAttachment,
    Plan,
    Remediation,
    Verification,
)

#: Incident statuses that are terminal — an incident in one of these is done.
_TERMINAL_INCIDENT_STATUSES = frozenset({"closed", "failed", "failed_awaiting_human", "rejected"})


class TenantScopedRepository:
    """Data access for exactly one tenant.

    Construct it with the tenant id (under SHIC, ``settings.tenant_id`` — the
    one deployment tenant, ADR 0015/0017); every read filters on it and every
    write stamps it, so a caller cannot accidentally reach across tenants.
    Prefer the :func:`tenant_scoped` helper, which also binds the tenant for
    row-level security (ADR 0017 §5).
    """

    def __init__(self, session: AsyncSession, tenant_id: UUID) -> None:
        self._session = session
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> UUID:
        return self._tenant_id

    # --- incidents ---------------------------------------------------------

    async def add_incident(
        self,
        *,
        correlation_id: UUID,
        status: str,
        alert_source: str,
        alert_payload: dict[str, object],
        reported_by: str | None = None,
        fingerprint: str | None = None,
    ) -> Incident:
        """Insert an incident for this tenant and return the persisted row."""

        incident = Incident(
            tenant_id=self._tenant_id,
            correlation_id=correlation_id,
            status=status,
            alert_source=alert_source,
            alert_payload=dict(alert_payload),
            reported_by=reported_by,
            fingerprint=fingerprint,
        )
        self._session.add(incident)
        await self._session.flush()
        return incident

    #: Rolling dedup window (ADR 0007 §Decision 2). A re-fire within this
    #: window of an incident being opened is treated as the same incident.
    DEDUP_WINDOW = timedelta(hours=1)

    async def find_active_incident_by_fingerprint(self, fingerprint: str) -> Incident | None:
        """The rolling-window dedup lookup (ADR 0007): the most recent incident
        for this ``(tenant, fingerprint)`` that is still open **or** was opened
        within :attr:`DEDUP_WINDOW`. ``None`` means "safe to open a new one".

        The time comparison uses the database clock (``now()``) — it lives here
        in the query, not in the partial unique index, because an index
        predicate must be IMMUTABLE and ``now()`` is not."""

        stmt = (
            select(Incident)
            .where(
                Incident.tenant_id == self._tenant_id,
                Incident.fingerprint == fingerprint,
                or_(
                    Incident.closed_at.is_(None),
                    Incident.opened_at > func.now() - self.DEDUP_WINDOW,
                ),
            )
            .order_by(Incident.opened_at.desc())
            .limit(1)
        )
        return (await self._session.execute(stmt)).scalars().first()

    async def get_incident(self, incident_id: UUID) -> Incident | None:
        """Fetch one incident by id, scoped to this tenant. Returns ``None``
        if it does not exist *or* belongs to another tenant."""

        stmt = select(Incident).where(
            Incident.tenant_id == self._tenant_id,
            Incident.id == incident_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_incidents(
        self, *, status: str | None = None, reporter: str | None = None
    ) -> Sequence[Incident]:
        """List this tenant's incidents, newest first, optionally filtered by
        status and/or reporter (design §7 ``GET /incidents``)."""

        stmt = select(Incident).where(Incident.tenant_id == self._tenant_id)
        if status is not None:
            stmt = stmt.where(Incident.status == status)
        if reporter is not None:
            stmt = stmt.where(Incident.reported_by == reporter)
        stmt = stmt.order_by(Incident.opened_at.desc())
        return (await self._session.execute(stmt)).scalars().all()

    # --- manual reports ----------------------------------------------------

    async def add_manual_report(
        self,
        *,
        incident_id: UUID,
        description: str,
        severity: str,
        suspected_service: str | None,
        suspected_namespace: str | None,
        tags: list[str],
    ) -> ManualReport:
        report = ManualReport(
            tenant_id=self._tenant_id,
            incident_id=incident_id,
            description=description,
            severity=severity,
            suspected_service=suspected_service,
            suspected_namespace=suspected_namespace,
            tags=list(tags),
        )
        self._session.add(report)
        await self._session.flush()
        return report

    async def get_manual_report(self, incident_id: UUID) -> ManualReport | None:
        stmt = select(ManualReport).where(
            ManualReport.tenant_id == self._tenant_id,
            ManualReport.incident_id == incident_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def add_attachment(
        self,
        *,
        manual_report_id: UUID,
        filename: str,
        content_type: str,
        size_bytes: int,
        s3_key: str,
    ) -> ManualReportAttachment:
        attachment = ManualReportAttachment(
            tenant_id=self._tenant_id,
            manual_report_id=manual_report_id,
            filename=filename,
            content_type=content_type,
            size_bytes=size_bytes,
            s3_key=s3_key,
        )
        self._session.add(attachment)
        await self._session.flush()
        return attachment

    # --- plans -------------------------------------------------------------

    async def add_plan(self, *, incident_id: UUID, steps: dict[str, object]) -> Plan:
        """Insert a plan row for an incident owned by this tenant."""

        plan = Plan(tenant_id=self._tenant_id, incident_id=incident_id, steps=dict(steps))
        self._session.add(plan)
        await self._session.flush()
        return plan

    async def list_plans(self, incident_id: UUID) -> Sequence[Plan]:
        stmt = (
            select(Plan)
            .where(Plan.tenant_id == self._tenant_id, Plan.incident_id == incident_id)
            .order_by(Plan.created_at.asc())
        )
        return (await self._session.execute(stmt)).scalars().all()

    # --- evidence ----------------------------------------------------------

    async def add_evidence(
        self,
        *,
        incident_id: UUID,
        source: str,
        tool_name: str,
        payload: dict[str, object],
    ) -> Evidence:
        """Insert one evidence row (one per MCP tool call, in Phase 1)."""

        evidence = Evidence(
            tenant_id=self._tenant_id,
            incident_id=incident_id,
            source=source,
            tool_name=tool_name,
            payload=dict(payload),
        )
        self._session.add(evidence)
        await self._session.flush()
        return evidence

    async def list_evidence(self, incident_id: UUID) -> Sequence[Evidence]:
        stmt = (
            select(Evidence)
            .where(Evidence.tenant_id == self._tenant_id, Evidence.incident_id == incident_id)
            .order_by(Evidence.collected_at.asc())
        )
        return (await self._session.execute(stmt)).scalars().all()

    # --- hypotheses --------------------------------------------------------

    async def add_hypothesis(
        self,
        *,
        incident_id: UUID,
        description: str,
        confidence: float,
        supporting_evidence: Sequence[UUID],
    ) -> Hypothesis:
        hypothesis = Hypothesis(
            tenant_id=self._tenant_id,
            incident_id=incident_id,
            description=description,
            confidence=Decimal(str(confidence)),
            supporting_evidence=list(supporting_evidence),
        )
        self._session.add(hypothesis)
        await self._session.flush()
        return hypothesis

    async def list_hypotheses(self, incident_id: UUID) -> Sequence[Hypothesis]:
        stmt = (
            select(Hypothesis)
            .where(
                Hypothesis.tenant_id == self._tenant_id,
                Hypothesis.incident_id == incident_id,
            )
            .order_by(Hypothesis.confidence.desc())
        )
        return (await self._session.execute(stmt)).scalars().all()

    async def latest_hypothesis(self, incident_id: UUID) -> Hypothesis | None:
        stmt = (
            select(Hypothesis)
            .where(Hypothesis.tenant_id == self._tenant_id, Hypothesis.incident_id == incident_id)
            .order_by(Hypothesis.created_at.desc())
            .limit(1)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    # --- approvals ---------------------------------------------------------

    async def add_approval(
        self,
        *,
        incident_id: UUID,
        proposed_action: dict[str, Any],
        reason: str,
        expected_impact: str,
        risk_score: float,
        rollback_plan: str,
        verification: dict[str, Any],
    ) -> Approval:
        approval = Approval(
            tenant_id=self._tenant_id,
            incident_id=incident_id,
            proposed_action=dict(proposed_action),
            reason=reason,
            expected_impact=expected_impact,
            risk_score=Decimal(str(risk_score)),
            rollback_plan=rollback_plan,
            verification=dict(verification),
        )
        self._session.add(approval)
        await self._session.flush()
        return approval

    async def pending_approval(self, incident_id: UUID) -> Approval | None:
        """The undecided approval for an incident, if any. In Phase 1 there is
        at most one; the risk node uses this to stay idempotent across the
        interrupt re-execution."""
        stmt = select(Approval).where(
            Approval.tenant_id == self._tenant_id,
            Approval.incident_id == incident_id,
            Approval.decision.is_(None),
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_approval(self, approval_id: UUID) -> Approval | None:
        stmt = select(Approval).where(
            Approval.tenant_id == self._tenant_id, Approval.id == approval_id
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_pending_approvals(
        self, *, incident_id: UUID | None = None
    ) -> Sequence[Approval]:
        """Undecided approvals for this tenant, newest first (design §7
        ``GET /approvals?status=pending``), optionally scoped to one incident."""
        stmt = select(Approval).where(
            Approval.tenant_id == self._tenant_id, Approval.decision.is_(None)
        )
        if incident_id is not None:
            stmt = stmt.where(Approval.incident_id == incident_id)
        stmt = stmt.order_by(Approval.requested_at.desc())
        return (await self._session.execute(stmt)).scalars().all()

    async def list_approvals(self, incident_id: UUID) -> Sequence[Approval]:
        stmt = (
            select(Approval)
            .where(Approval.tenant_id == self._tenant_id, Approval.incident_id == incident_id)
            .order_by(Approval.requested_at.desc())
        )
        return (await self._session.execute(stmt)).scalars().all()

    async def mark_pending_approvals_resumeable(self) -> Sequence[Approval]:
        """The startup resume-scan (design §8, ADR 0007): flag every undecided
        approval ``resumeable`` and return them for logging. A pending approval
        is exactly a thread paused at the risk-node interrupt. We never
        auto-resume — the operator decides."""
        pending = (
            (
                await self._session.execute(
                    select(Approval).where(
                        Approval.tenant_id == self._tenant_id, Approval.decision.is_(None)
                    )
                )
            )
            .scalars()
            .all()
        )
        for approval in pending:
            approval.resumeable = True
        await self._session.flush()
        return pending

    async def decide_approval(
        self, *, approval_id: UUID, decision: str, decided_by: str, notes: str | None
    ) -> None:
        approval = await self.get_approval(approval_id)
        if approval is None:
            raise ValueError(f"approval {approval_id} not found for this tenant")
        approval.decision = decision
        approval.decided_by = decided_by
        approval.decision_notes = notes
        approval.decided_at = datetime.now(UTC)
        await self._session.flush()

    # --- remediations ------------------------------------------------------

    async def add_remediation(
        self,
        *,
        incident_id: UUID,
        approval_id: UUID,
        action_type: str,
        action_input: dict[str, Any],
        action_output: dict[str, Any] | None,
        status: str,
    ) -> Remediation:
        now = datetime.now(UTC)
        remediation = Remediation(
            tenant_id=self._tenant_id,
            incident_id=incident_id,
            approval_id=approval_id,
            action_type=action_type,
            action_input=dict(action_input),
            action_output=action_output,
            status=status,
            started_at=now,
            completed_at=now,
        )
        self._session.add(remediation)
        await self._session.flush()
        return remediation

    async def list_remediations(self, incident_id: UUID) -> Sequence[Remediation]:
        stmt = (
            select(Remediation)
            .where(
                Remediation.tenant_id == self._tenant_id,
                Remediation.incident_id == incident_id,
            )
            .order_by(Remediation.started_at.desc())
        )
        return (await self._session.execute(stmt)).scalars().all()

    # --- verifications -----------------------------------------------------

    async def add_verification(
        self,
        *,
        incident_id: UUID,
        remediation_id: UUID,
        outcome: str,
        checks_run: dict[str, Any],
    ) -> Verification:
        verification = Verification(
            tenant_id=self._tenant_id,
            incident_id=incident_id,
            remediation_id=remediation_id,
            outcome=outcome,
            checks_run=dict(checks_run),
        )
        self._session.add(verification)
        await self._session.flush()
        return verification

    async def list_verifications(self, incident_id: UUID) -> Sequence[Verification]:
        stmt = (
            select(Verification)
            .where(
                Verification.tenant_id == self._tenant_id,
                Verification.incident_id == incident_id,
            )
            .order_by(Verification.verified_at.desc())
        )
        return (await self._session.execute(stmt)).scalars().all()

    # --- incident lifecycle ------------------------------------------------

    async def close_incident(self, incident_id: UUID, *, status: str) -> None:
        incident = await self.get_incident(incident_id)
        if incident is None:
            raise ValueError(f"incident {incident_id} not found for this tenant")
        incident.status = status
        incident.closed_at = datetime.now(UTC)
        await self._session.flush()

    async def find_orphaned_incidents(self) -> Sequence[Incident]:
        """Non-terminal incidents with no undecided approval — graph runs whose
        process died before reaching (or after passing) the approval interrupt,
        so nothing will ever resume them. The startup scan fails these rather
        than leave them stranded at 'open' forever. Incidents that are awaiting a
        human decision (a pending approval) are deliberately excluded: those are
        resumeable, not orphaned."""
        pending_incident_ids = select(Approval.incident_id).where(
            Approval.tenant_id == self._tenant_id, Approval.decision.is_(None)
        )
        stmt = select(Incident).where(
            Incident.tenant_id == self._tenant_id,
            Incident.status.not_in(_TERMINAL_INCIDENT_STATUSES),
            Incident.id.not_in(pending_incident_ids),
        )
        return (await self._session.execute(stmt)).scalars().all()


@asynccontextmanager
async def tenant_scoped(
    session_factory: async_sessionmaker[AsyncSession], tenant_id: UUID
) -> AsyncIterator[tuple[AsyncSession, TenantScopedRepository]]:
    """Open a transaction, bind the tenant for row-level security, and yield the
    session plus a tenant-scoped repository (ADR 0017 §4-5).

    The single entry point for tenant-scoped DB work. It issues
    ``set_config('app.tenant_id', <uuid>, true)`` — the parameterizable form of
    ``SET LOCAL`` (plain ``SET`` takes no bind parameters) — inside the
    transaction, which is what the RLS policies read. RLS is **fail-closed**: any
    DB access that skips this path leaves ``app.tenant_id`` unset and the
    policies raise, so every tenant-scoped query must come through here. Yields
    the session too because callers emit events on it within the same
    transaction (the outbox rule)."""
    async with session_factory() as session, session.begin():
        await session.execute(
            text("SELECT set_config('app.tenant_id', :tid, true)"),
            {"tid": str(tenant_id)},
        )
        yield session, TenantScopedRepository(session, tenant_id)
