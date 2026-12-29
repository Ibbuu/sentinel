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

import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.audit.collector import AuditCheckpoint
from sentinel.audit.record import (
    AuditAction,
    AuditReconciliation,
    AuditRecord,
    AuditVerificationError,
    verify_records,
)
from sentinel.db.models import (
    Approval,
    AuditArchive,
    AuditLedgerRecord,
    AuditRetention,
    AuditStream,
    Evidence,
    Hypothesis,
    Incident,
    LLMRateLock,
    LLMRatePermit,
    LLMUsage,
    ManualReport,
    ManualReportAttachment,
    Plan,
    Remediation,
    Verification,
    WriteGate,
)
from sentinel.ha.token import LeadershipToken
from sentinel.llm_usage import ModelPrices, MonthlyUsage, TokenUsage, price_usage

#: Incident statuses that are terminal — an incident in one of these is done.
_TERMINAL_INCIDENT_STATUSES = frozenset({"closed", "failed", "failed_awaiting_human", "rejected"})


class WriteGateConflict(Exception):
    """A gate transition is unsafe in the current state."""


class LLMUsageConflict(Exception):
    """Accounting events disagree with an existing ledger entry."""


class AuditLedgerConflict(Exception):
    """Audit stream identity, contents, or sequence is inconsistent."""


def _check_audit_backlog_age(recorded_at: datetime, now: datetime, max_age: timedelta) -> None:
    age = now - recorded_at
    if age < timedelta(0):
        raise AuditLedgerConflict("audit backlog timestamp is in the future")
    if age >= max_age:
        raise AuditLedgerConflict("audit checkpoint backlog overdue")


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

    async def initialize_audit_stream(self, stream_id: UUID) -> None:
        """Create a stream explicitly, or verify its previously bound identity."""
        await self._session.execute(
            insert(AuditStream)
            .values(
                tenant_id=self._tenant_id,
                stream_id=stream_id,
                head_sequence=0,
                head_digest="0" * 64,
            )
            .on_conflict_do_nothing(index_elements=[AuditStream.tenant_id])
        )
        stream = await self._audit_stream_for_update()
        if stream.stream_id != stream_id:
            raise AuditLedgerConflict("tenant is already bound to a different stream")

    async def _audit_stream_for_update(self) -> AuditStream:
        stream = (
            await self._session.execute(
                select(AuditStream)
                .where(AuditStream.tenant_id == self._tenant_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if stream is None:
            raise AuditLedgerConflict("audit stream is not initialized")
        return stream

    @staticmethod
    def _decode_audit_record(row: AuditLedgerRecord) -> AuditRecord:
        try:
            record = AuditRecord.model_validate_json(row.canonical_bytes)
        except ValueError as exc:
            raise AuditLedgerConflict("invalid persisted audit record") from exc
        if (
            record.tenant_id != row.tenant_id
            or record.stream_id != row.stream_id
            or record.sequence != row.sequence
            or record.action.event_id != row.event_id
            or record.canonical_bytes() != row.canonical_bytes
            or record.digest() != row.digest
        ):
            raise AuditLedgerConflict(
                "persisted audit record does not match stored identity or digest"
            )
        return record

    async def append_audit_action(self, action: AuditAction) -> AuditRecord:
        """Append inside the caller's transaction; exact event retries are idempotent."""
        stream = await self._audit_stream_for_update()
        last = (
            await self._session.execute(
                select(AuditLedgerRecord)
                .where(
                    AuditLedgerRecord.tenant_id == self._tenant_id,
                    AuditLedgerRecord.stream_id == stream.stream_id,
                )
                .order_by(AuditLedgerRecord.sequence.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if last is None:
            if stream.head_sequence != 0 or stream.head_digest != "0" * 64:
                raise AuditLedgerConflict("audit stream head does not match records")
        else:
            record = self._decode_audit_record(last)
            if last.sequence != stream.head_sequence or record.digest() != stream.head_digest:
                raise AuditLedgerConflict("audit stream head does not match records")

        existing = (
            await self._session.execute(
                select(AuditLedgerRecord).where(
                    AuditLedgerRecord.tenant_id == self._tenant_id,
                    AuditLedgerRecord.event_id == action.event_id,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            previous = self._decode_audit_record(existing)
            if previous.action != action or previous.stream_id != stream.stream_id:
                raise AuditLedgerConflict("conflicting audit action retry")
            return previous
        record = AuditRecord(
            version=1,
            tenant_id=self._tenant_id,
            stream_id=stream.stream_id,
            sequence=stream.head_sequence + 1,
            previous_digest=stream.head_digest,
            action=action,
        )
        self._session.add(
            AuditLedgerRecord(
                tenant_id=self._tenant_id,
                stream_id=stream.stream_id,
                sequence=record.sequence,
                event_id=action.event_id,
                canonical_bytes=record.canonical_bytes(),
                digest=record.digest(),
            )
        )
        stream.head_sequence = record.sequence
        stream.head_digest = record.digest()
        await self._session.flush()
        return record

    async def list_audit_records(self) -> list[AuditRecord]:
        """Read and validate the complete local stream; it is not externally anchored here."""
        stream = await self._audit_stream_for_update()
        rows = (
            (
                await self._session.execute(
                    select(AuditLedgerRecord)
                    .where(
                        AuditLedgerRecord.tenant_id == self._tenant_id,
                        AuditLedgerRecord.stream_id == stream.stream_id,
                    )
                    .order_by(AuditLedgerRecord.sequence)
                )
            )
            .scalars()
            .all()
        )
        records = [self._decode_audit_record(row) for row in rows]
        try:
            verify_records(records)
        except AuditVerificationError as exc:
            raise AuditLedgerConflict("invalid audit stream") from exc
        head = records[-1].digest() if records else "0" * 64
        if len(records) != stream.head_sequence or head != stream.head_digest:
            raise AuditLedgerConflict("audit stream head does not match records")
        return records

    async def reconcile_audit_checkpoint(
        self, checkpoint: AuditCheckpoint | None
    ) -> AuditReconciliation:
        """Compare a caller-supplied external head without changing local progress."""
        if checkpoint is None:
            raise AuditLedgerConflict("external checkpoint is required")
        stream = await self._audit_stream_for_update()
        records = await self.list_audit_records()
        try:
            verification = verify_records(records, checkpoint)
        except AuditVerificationError as exc:
            raise AuditLedgerConflict("external checkpoint does not match audit stream") from exc
        await self._audit_checkpoint_state(stream)
        if verification.anchored_sequence < stream.acknowledged_sequence:
            raise AuditLedgerConflict("external checkpoint is behind local acknowledgement")
        return AuditReconciliation(
            records=verification.records,
            external_sequence=verification.anchored_sequence,
            local_acknowledged_sequence=stream.acknowledged_sequence,
            unanchored_records=verification.unanchored_records,
        )

    async def reconcile_empty_audit_stream(self, stream_id: UUID) -> AuditReconciliation:
        """Check an independently enrolled empty stream against an empty local stream."""
        stream = await self._audit_stream_for_update()
        if stream.stream_id != stream_id:
            raise AuditLedgerConflict("audit stream identity does not match collector")
        records = await self.list_audit_records()
        await self._audit_checkpoint_state(stream)
        if records:
            raise AuditLedgerConflict("collector is empty but local audit stream is not")
        return AuditReconciliation(
            records=0, external_sequence=0, local_acknowledged_sequence=0, unanchored_records=0
        )

    async def _audit_checkpoint_state(
        self, stream: AuditStream
    ) -> tuple[AuditLedgerRecord, AuditCheckpoint] | None:
        if not 0 <= stream.acknowledged_sequence <= stream.head_sequence:
            raise AuditLedgerConflict("invalid audit acknowledgement sequence")
        if stream.acknowledged_sequence == 0:
            if stream.acknowledged_digest != "0" * 64:
                raise AuditLedgerConflict("invalid audit genesis acknowledgement")
        else:
            acknowledged = await self._session.get(
                AuditLedgerRecord,
                {
                    "tenant_id": self._tenant_id,
                    "stream_id": stream.stream_id,
                    "sequence": stream.acknowledged_sequence,
                },
            )
            if (
                acknowledged is None
                or self._decode_audit_record(acknowledged).digest() != stream.acknowledged_digest
            ):
                raise AuditLedgerConflict("audit acknowledgement does not match local record")
        if stream.acknowledged_sequence == stream.head_sequence:
            if stream.acknowledged_digest != stream.head_digest:
                raise AuditLedgerConflict("audit acknowledgement does not match head")
            return None
        row = await self._session.get(
            AuditLedgerRecord,
            {
                "tenant_id": self._tenant_id,
                "stream_id": stream.stream_id,
                "sequence": stream.acknowledged_sequence + 1,
            },
        )
        if row is None:
            raise AuditLedgerConflict("next audit checkpoint is missing")
        record = self._decode_audit_record(row)
        if record.previous_digest != stream.acknowledged_digest:
            raise AuditLedgerConflict("next audit checkpoint does not match acknowledgement")
        return row, record.checkpoint()

    async def next_audit_checkpoint(self) -> AuditCheckpoint | None:
        stream = await self._audit_stream_for_update()
        state = await self._audit_checkpoint_state(stream)
        return state[1] if state is not None else None

    async def acknowledge_audit_checkpoint(self, checkpoint: AuditCheckpoint) -> None:
        """Persist only exact, contiguous acknowledgements; identical repeats are safe."""
        stream = await self._audit_stream_for_update()
        if checkpoint.tenant_id != self._tenant_id or checkpoint.stream_id != stream.stream_id:
            raise AuditLedgerConflict("audit acknowledgement stream mismatch")
        state = await self._audit_checkpoint_state(stream)
        if checkpoint.sequence <= stream.acknowledged_sequence:
            row = await self._session.get(
                AuditLedgerRecord,
                {
                    "tenant_id": self._tenant_id,
                    "stream_id": stream.stream_id,
                    "sequence": checkpoint.sequence,
                },
            )
            if row is None or self._decode_audit_record(row).checkpoint() != checkpoint:
                raise AuditLedgerConflict("conflicting duplicate audit acknowledgement")
            return
        if state is None or state[1] != checkpoint:
            raise AuditLedgerConflict("audit acknowledgement is not the next checkpoint")
        stream.acknowledged_sequence = checkpoint.sequence
        stream.acknowledged_digest = checkpoint.digest
        await self._session.flush()

    async def require_audit_checkpoint_fresh(self, max_age: timedelta) -> None:
        """Check backlog age while retaining the stream lock until transaction end."""
        if max_age <= timedelta(0):
            raise ValueError("maximum audit checkpoint age must be positive")
        stream = await self._audit_stream_for_update()
        state = await self._audit_checkpoint_state(stream)
        if state is not None:
            now = (await self._session.execute(select(func.clock_timestamp()))).scalar_one()
            _check_audit_backlog_age(state[0].recorded_at, now, max_age)

    async def audit_uncheckpointed_count(self) -> int:
        """Return the count of local records after the acknowledged sequence."""
        stream = await self._audit_stream_for_update()
        await self._audit_checkpoint_state(stream)
        if stream.acknowledged_sequence >= stream.head_sequence:
            return 0
        result = await self._session.execute(
            select(func.count())
            .select_from(AuditLedgerRecord)
            .where(
                AuditLedgerRecord.tenant_id == self._tenant_id,
                AuditLedgerRecord.stream_id == stream.stream_id,
                AuditLedgerRecord.sequence > stream.acknowledged_sequence,
            )
        )
        return int(result.scalar_one())

    async def configure_audit_retention(
        self,
        *,
        retention_days: int,
        archive_uri: str | None,
        changed_by: str,
    ) -> AuditRetention:
        """Set protected retention metadata; this method never deletes audit rows."""
        if retention_days < 30 or retention_days > 3650:
            raise AuditLedgerConflict("audit retention must be between 30 and 3650 days")
        if not changed_by.strip():
            raise AuditLedgerConflict("audit retention requires an authorized changer")
        if archive_uri is not None and (
            len(archive_uri) > 2048
            or any(ord(char) < 32 or ord(char) == 127 for char in archive_uri)
        ):
            raise AuditLedgerConflict("invalid audit archive URI")
        row = await self._session.get(AuditRetention, {"tenant_id": self._tenant_id})
        if row is None:
            row = AuditRetention(
                tenant_id=self._tenant_id,
                retention_days=retention_days,
                archive_uri=archive_uri,
                changed_by=changed_by.strip(),
            )
            self._session.add(row)
        else:
            row.retention_days = retention_days
            row.archive_uri = archive_uri
            row.changed_by = changed_by.strip()
            row.changed_at = datetime.now(UTC)
        await self._session.flush()
        return row

    async def record_audit_archive(
        self,
        *,
        stream_id: UUID,
        from_sequence: int,
        to_sequence: int,
        archive_uri: str,
        sha256: str,
        external_checkpoint_digest: str,
        created_by: str,
    ) -> AuditArchive:
        """Record an externally protected archive; it does not delete local records."""
        if from_sequence < 1 or to_sequence < from_sequence:
            raise AuditLedgerConflict("invalid audit archive sequence range")
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise AuditLedgerConflict("audit archive SHA-256 is invalid")
        if not re.fullmatch(r"[0-9a-f]{64}", external_checkpoint_digest):
            raise AuditLedgerConflict("audit archive checkpoint digest is invalid")
        if len(archive_uri) > 2048 or any(
            ord(char) < 32 or ord(char) == 127 for char in archive_uri
        ):
            raise AuditLedgerConflict("invalid audit archive URI")
        if not created_by.strip():
            raise AuditLedgerConflict("audit archive requires an authorized creator")
        stream = await self._audit_stream_for_update()
        if stream.stream_id != stream_id:
            raise AuditLedgerConflict("audit archive stream does not match tenant")
        if to_sequence > stream.acknowledged_sequence:
            raise AuditLedgerConflict("audit archive range is not externally acknowledged")
        row = AuditArchive(
            tenant_id=self._tenant_id,
            stream_id=stream_id,
            from_sequence=from_sequence,
            to_sequence=to_sequence,
            archive_uri=archive_uri,
            sha256=sha256,
            external_checkpoint_digest=external_checkpoint_digest,
            created_by=created_by.strip(),
        )
        self._session.add(row)
        await self._session.flush()
        return row

    async def acquire_llm_permit(
        self, *, run_id: UUID, max_per_minute: int, max_concurrent: int, lease_seconds: int
    ) -> bool:
        if max_per_minute < 1 or max_concurrent < 1 or lease_seconds < 1:
            raise ValueError("model admission limits and lease must be positive")
        await self._session.execute(
            insert(LLMRateLock)
            .values(tenant_id=self._tenant_id)
            .on_conflict_do_nothing(index_elements=[LLMRateLock.tenant_id])
        )
        await self._session.execute(
            select(LLMRateLock).where(LLMRateLock.tenant_id == self._tenant_id).with_for_update()
        )
        now = (await self._session.execute(select(func.clock_timestamp()))).scalar_one()
        existing = await self._session.get(
            LLMRatePermit, {"tenant_id": self._tenant_id, "run_id": run_id}
        )
        if existing is not None:
            if existing.released_at is not None or existing.expires_at <= now:
                raise ValueError("model call permit has already expired or been released")
            return True
        await self._session.execute(
            delete(LLMRatePermit).where(
                LLMRatePermit.tenant_id == self._tenant_id,
                LLMRatePermit.started_at <= now - timedelta(minutes=1),
                or_(LLMRatePermit.released_at.is_not(None), LLMRatePermit.expires_at <= now),
            )
        )
        starts, active = (
            await self._session.execute(
                select(
                    func.count().filter(LLMRatePermit.started_at > now - timedelta(minutes=1)),
                    func.count().filter(
                        LLMRatePermit.released_at.is_(None), LLMRatePermit.expires_at > now
                    ),
                ).where(LLMRatePermit.tenant_id == self._tenant_id)
            )
        ).one()
        if starts >= max_per_minute or active >= max_concurrent:
            return False
        self._session.add(
            LLMRatePermit(
                tenant_id=self._tenant_id,
                run_id=run_id,
                started_at=now,
                expires_at=now + timedelta(seconds=lease_seconds),
            )
        )
        await self._session.flush()
        return True

    async def renew_llm_permit(self, run_id: UUID, *, lease_seconds: int) -> bool:
        if lease_seconds < 1:
            raise ValueError("model admission lease must be positive")
        await self._session.execute(
            select(LLMRateLock).where(LLMRateLock.tenant_id == self._tenant_id).with_for_update()
        )
        now = (await self._session.execute(select(func.clock_timestamp()))).scalar_one()
        result = await self._session.execute(
            update(LLMRatePermit)
            .where(
                LLMRatePermit.tenant_id == self._tenant_id,
                LLMRatePermit.run_id == run_id,
                LLMRatePermit.released_at.is_(None),
                LLMRatePermit.expires_at > now,
            )
            .values(expires_at=now + timedelta(seconds=lease_seconds))
            .returning(LLMRatePermit.run_id)
        )
        return result.scalar_one_or_none() is not None

    async def release_llm_permit(self, run_id: UUID) -> None:
        await self._session.execute(
            update(LLMRatePermit)
            .where(
                LLMRatePermit.tenant_id == self._tenant_id,
                LLMRatePermit.run_id == run_id,
                LLMRatePermit.released_at.is_(None),
            )
            .values(released_at=func.clock_timestamp())
        )

    async def start_llm_usage(
        self, *, run_id: UUID, epoch: int, provider: str, model: str, prices: ModelPrices | None
    ) -> None:
        values = {
            "tenant_id": self._tenant_id,
            "run_id": run_id,
            "epoch": epoch,
            "provider": provider,
            "model": model,
            "status": "pending",
            "input_price": prices.input_per_million if prices else None,
            "output_price": prices.output_per_million if prices else None,
            "cache_read_price": prices.cache_read_per_million if prices else None,
            "cache_creation_price": prices.cache_creation_per_million if prices else None,
        }
        await self._session.execute(
            insert(LLMUsage)
            .values(**values)
            .on_conflict_do_nothing(index_elements=[LLMUsage.tenant_id, LLMUsage.run_id])
        )
        row = await self._llm_usage_for_update(run_id)
        if any(getattr(row, key) != value for key, value in values.items() if key != "status"):
            raise LLMUsageConflict("model call identity or price changed")
        if row.status != "pending":
            raise LLMUsageConflict("model call was already finalized")

    async def _llm_usage_for_update(self, run_id: UUID) -> LLMUsage:
        row = (
            await self._session.execute(
                select(LLMUsage)
                .where(LLMUsage.tenant_id == self._tenant_id, LLMUsage.run_id == run_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if row is None:
            raise LLMUsageConflict("model call has no accounting start")
        return row

    async def complete_llm_usage(self, run_id: UUID, usage: TokenUsage) -> None:
        row = await self._llm_usage_for_update(run_id)
        prices = (
            ModelPrices(
                input_per_million=row.input_price,
                output_per_million=row.output_price,
                cache_read_per_million=row.cache_read_price,
                cache_creation_per_million=row.cache_creation_price,
            )
            if row.input_price is not None and row.output_price is not None
            else None
        )
        fields = {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "total_tokens": usage.total_tokens,
            "cache_read_tokens": usage.cache_read,
            "cache_creation_tokens": usage.cache_creation,
            "unsupported_details": usage.unsupported_details,
            "estimated_cost_usd": price_usage(usage, prices) if prices is not None else None,
        }
        if row.status == "completed":
            if any(getattr(row, key) != value for key, value in fields.items()):
                raise LLMUsageConflict("model call has conflicting usage")
            return
        if row.status != "pending":
            raise LLMUsageConflict("model call already finalized as unknown")
        for key, value in fields.items():
            setattr(row, key, value)
        row.status = "completed"
        row.finished_at = datetime.now(UTC)
        await self._session.flush()

    async def mark_llm_usage_unknown(self, run_id: UUID, reason: str) -> None:
        if reason not in {"missing_usage", "model_error", "leadership_lost", "interrupted"}:
            raise ValueError("invalid unknown usage reason")
        row = await self._llm_usage_for_update(run_id)
        if row.status == "unknown" and row.unknown_reason == reason:
            return
        if row.status != "pending":
            raise LLMUsageConflict("model call already finalized")
        row.status = "unknown"
        row.unknown_reason = reason
        row.finished_at = datetime.now(UTC)
        await self._session.flush()

    async def recover_llm_usage(self, *, current_epoch: int) -> int:
        result = await self._session.execute(
            update(LLMUsage)
            .where(
                LLMUsage.tenant_id == self._tenant_id,
                LLMUsage.status == "pending",
                LLMUsage.epoch < current_epoch,
            )
            .values(status="unknown", unknown_reason="leadership_lost", finished_at=func.now())
            .returning(LLMUsage.run_id)
        )
        return len(result.scalars().all())

    async def monthly_llm_usage(self, when: datetime) -> MonthlyUsage:
        if when.tzinfo is None or when.utcoffset() is None:
            raise ValueError("monthly usage requires a timezone-aware datetime")
        start = when.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        row = (
            await self._session.execute(
                select(
                    func.coalesce(func.sum(LLMUsage.input_tokens), 0),
                    func.coalesce(func.sum(LLMUsage.output_tokens), 0),
                    func.coalesce(func.sum(LLMUsage.estimated_cost_usd), 0),
                    func.count().filter(LLMUsage.status == "completed"),
                    func.count().filter(
                        LLMUsage.status == "completed", LLMUsage.estimated_cost_usd.is_(None)
                    ),
                    func.count().filter(LLMUsage.status == "unknown"),
                    func.count().filter(LLMUsage.status == "pending"),
                ).where(
                    LLMUsage.tenant_id == self._tenant_id,
                    LLMUsage.started_at >= start,
                    LLMUsage.started_at < end,
                )
            )
        ).one()
        return MonthlyUsage(start, end, int(row[0]), int(row[1]), Decimal(row[2]), *row[3:])

    async def read_write_gate(self) -> WriteGate | None:
        stmt = select(WriteGate).where(WriteGate.tenant_id == self._tenant_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def write_gate(self) -> WriteGate:
        await self._session.execute(
            insert(WriteGate)
            .values(
                tenant_id=self._tenant_id,
                paused=True,
                reason="gate not initialized",
                changed_by="system",
            )
            .on_conflict_do_nothing(index_elements=[WriteGate.tenant_id])
        )
        stmt = select(WriteGate).where(WriteGate.tenant_id == self._tenant_id).with_for_update()
        return (await self._session.execute(stmt)).scalar_one()

    async def pause_writes(self, *, actor: str, reason: str) -> None:
        gate = await self.write_gate()
        gate.paused = True
        gate.reason = reason
        gate.changed_by = actor
        gate.changed_at = datetime.now(UTC)
        await self._session.execute(
            update(Approval)
            .where(
                Approval.tenant_id == self._tenant_id,
                Approval.decision.is_(None),
                Approval.resume_dispatch == "queued",
                Approval.decision_request["decision"].astext == "approved",
            )
            .values(resume_dispatch="review")
        )
        await self._session.flush()

    async def unresolved_remediations(self) -> Sequence[Remediation]:
        stmt = select(Remediation).where(
            Remediation.tenant_id == self._tenant_id,
            Remediation.status.in_(("unknown", "executing")),
            Remediation.reconciled_at.is_(None),
        )
        return (await self._session.execute(stmt)).scalars().all()

    async def unpause_writes(self, *, actor: str, reason: str) -> None:
        gate = await self.write_gate()
        if await self.unresolved_remediations():
            raise WriteGateConflict("unreconciled or executing remediations prevent unpausing")
        gate.paused = False
        gate.reason = reason
        gate.changed_by = actor
        gate.changed_at = datetime.now(UTC)
        await self._session.flush()

    async def reconcile_remediation(self, remediation_id: UUID, *, actor: str, reason: str) -> bool:
        gate = await self.write_gate()
        if not gate.paused:
            raise WriteGateConflict("writes must be paused before reconciliation")
        stmt = (
            update(Remediation)
            .where(
                Remediation.tenant_id == self._tenant_id,
                Remediation.id == remediation_id,
                Remediation.status == "unknown",
                Remediation.reconciled_at.is_(None),
            )
            .values(reconciled_by=actor, reconciliation=reason, reconciled_at=func.now())
            .returning(Remediation.id)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none() is not None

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

    async def add_incident_unless_open(
        self,
        *,
        correlation_id: UUID,
        alert_source: str,
        alert_payload: dict[str, object],
        reported_by: str | None,
        fingerprint: str,
    ) -> Incident | None:
        """Insert an open incident, or return None on a fingerprint conflict."""
        stmt = (
            insert(Incident)
            .values(
                tenant_id=self._tenant_id,
                correlation_id=correlation_id,
                status="open",
                alert_source=alert_source,
                alert_payload=dict(alert_payload),
                reported_by=reported_by,
                fingerprint=fingerprint,
                start_dispatch="queued",
            )
            .on_conflict_do_nothing(
                index_elements=[Incident.tenant_id, Incident.fingerprint],
                index_where=Incident.closed_at.is_(None),
            )
            .returning(Incident)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def queued_incident_starts(self) -> Sequence[Incident]:
        stmt = (
            select(Incident)
            .where(
                Incident.tenant_id == self._tenant_id,
                Incident.start_dispatch == "queued",
                Incident.closed_at.is_(None),
            )
            .order_by(Incident.opened_at, Incident.id)
        )
        return (await self._session.execute(stmt)).scalars().all()

    async def claim_incident_start(self, incident_id: UUID) -> bool:
        stmt = (
            update(Incident)
            .where(
                Incident.tenant_id == self._tenant_id,
                Incident.id == incident_id,
                Incident.start_dispatch == "queued",
                Incident.closed_at.is_(None),
            )
            .values(start_dispatch="claimed")
            .returning(Incident.id)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none() is not None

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

    async def submit_approval_decision(
        self, approval_id: UUID, *, decision: str, decided_by: str, notes: str | None
    ) -> UUID | None:
        gate = await self.write_gate()
        dispatch = "review" if gate.paused and decision == "approved" else "queued"
        stmt = (
            update(Approval)
            .where(
                Approval.tenant_id == self._tenant_id,
                Approval.id == approval_id,
                Approval.decision.is_(None),
                Approval.resume_dispatch.is_(None),
            )
            .values(
                decision_request={"decision": decision, "decided_by": decided_by, "notes": notes},
                decision_submitted_at=func.now(),
                resume_dispatch=dispatch,
            )
            .returning(Approval.incident_id)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def queued_approval_resumes(self) -> Sequence[Approval]:
        stmt = (
            select(Approval)
            .where(
                Approval.tenant_id == self._tenant_id,
                Approval.resume_dispatch == "queued",
                Approval.decision.is_(None),
            )
            .order_by(Approval.requested_at, Approval.id)
        )
        return (await self._session.execute(stmt)).scalars().all()

    async def claim_approval_resume(self, approval_id: UUID) -> bool:
        gate = await self.write_gate()
        stmt = (
            update(Approval)
            .where(
                Approval.tenant_id == self._tenant_id,
                Approval.id == approval_id,
                Approval.resume_dispatch == "queued",
                Approval.decision.is_(None),
            )
            .values(resume_dispatch="claimed")
            .returning(Approval.id)
        )
        if gate.paused:
            stmt = stmt.where(Approval.decision_request["decision"].astext != "approved")
        return (await self._session.execute(stmt)).scalar_one_or_none() is not None

    async def require_approval_resume_review(self) -> None:
        await self._session.execute(
            update(Approval)
            .where(
                Approval.tenant_id == self._tenant_id,
                Approval.resume_dispatch == "queued",
                Approval.decision.is_(None),
            )
            .values(resume_dispatch="review")
        )

    async def confirm_approval_resume(
        self, approval_id: UUID, *, confirmed_by: str, justification: str
    ) -> UUID | None:
        gate = await self.write_gate()
        if gate.paused:
            return None
        stmt = (
            update(Approval)
            .where(
                Approval.tenant_id == self._tenant_id,
                Approval.id == approval_id,
                Approval.resume_dispatch == "review",
                Approval.decision.is_(None),
            )
            .values(
                resume_dispatch="queued",
                resume_confirmed_by=confirmed_by,
                resume_confirmation=justification,
                resume_confirmed_at=func.now(),
            )
            .returning(Approval.incident_id)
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

    async def create_remediation_intent(
        self,
        *,
        incident_id: UUID,
        approval_id: UUID,
        action_type: str,
        action_input: dict[str, Any],
    ) -> Remediation | None:
        gate = await self.write_gate()
        status = "blocked" if gate.paused else "executing"
        stmt = (
            insert(Remediation)
            .values(
                tenant_id=self._tenant_id,
                incident_id=incident_id,
                approval_id=approval_id,
                action_type=action_type,
                action_input=dict(action_input),
                status=status,
                started_at=func.now(),
                completed_at=func.now() if gate.paused else None,
                error_message="remediation writes are paused" if gate.paused else None,
                intent_guard=True,
            )
            .on_conflict_do_nothing(
                index_elements=[Remediation.tenant_id, Remediation.approval_id],
                index_where=Remediation.intent_guard.is_(True),
            )
            .returning(Remediation)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_remediation_intent(self, approval_id: UUID) -> Remediation | None:
        stmt = select(Remediation).where(
            Remediation.tenant_id == self._tenant_id,
            Remediation.approval_id == approval_id,
            Remediation.intent_guard.is_(True),
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def finish_remediation_intent(
        self, remediation_id: UUID, *, status: str, output: dict[str, Any]
    ) -> None:
        stmt = (
            update(Remediation)
            .where(
                Remediation.tenant_id == self._tenant_id,
                Remediation.id == remediation_id,
                Remediation.intent_guard.is_(True),
                Remediation.status == "executing",
            )
            .values(
                status=status,
                action_output=output,
                error_message=output.get("error"),
                completed_at=func.now(),
            )
            .returning(Remediation.id)
        )
        if (await self._session.execute(stmt)).scalar_one_or_none() is None:
            raise RuntimeError(f"remediation intent {remediation_id} is no longer executing")

    async def mark_interrupted_remediations_unknown(self) -> Sequence[Remediation]:
        stmt = (
            update(Remediation)
            .where(
                Remediation.tenant_id == self._tenant_id,
                Remediation.intent_guard.is_(True),
                Remediation.status == "executing",
            )
            .values(
                status="unknown",
                error_message="process stopped before recording the external write outcome",
                completed_at=func.now(),
            )
            .returning(Remediation)
        )
        return (await self._session.execute(stmt)).scalars().all()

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
            Incident.closed_at.is_(None),
            Incident.id.not_in(pending_incident_ids),
            or_(Incident.start_dispatch.is_(None), Incident.start_dispatch != "queued"),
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
        token = session.info.get("leadership_token")
        if token is not None and (
            not isinstance(token, LeadershipToken) or token.tenant_id != tenant_id
        ):
            raise RuntimeError("leadership token does not match the tenant")
        await session.execute(
            text("SELECT set_config('app.tenant_id', :tid, true)"),
            {"tid": str(tenant_id)},
        )
        yield session, TenantScopedRepository(session, tenant_id)
