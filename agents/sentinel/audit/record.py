"""Versioned audit record format; not yet persisted by the runtime."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from sentinel.audit.collector import AuditCheckpoint
from sentinel.events.envelope import Event

_GENESIS = "0" * 64
_DOMAIN = b"sentinel.audit.record.v1\x00"


class AuditAction(BaseModel):
    """Bounded action metadata, with no free-form event payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: UUID
    action: str = Field(min_length=1, max_length=128, pattern=r"^[a-z][a-z0-9_.-]*$")
    actor: str = Field(min_length=1, max_length=512)
    resource_type: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_.-]*$")
    resource_id: UUID
    incident_id: UUID | None = None
    outcome: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_.-]*$")
    occurred_at: datetime

    @field_validator("actor")
    @classmethod
    def validate_actor(cls, value: str) -> str:
        if value != value.strip() or any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("actor must not contain control characters or surrounding whitespace")
        return value

    @field_validator("occurred_at")
    @classmethod
    def normalize_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("audit time must be timezone aware")
        return value.astimezone(UTC)


def event_audit_action(
    *,
    event: Event,
) -> AuditAction:
    """Map a bounded operational event to structured audit metadata."""
    payload = event.payload
    incident_id = payload.get("incident_id")
    try:
        incident = UUID(str(incident_id)) if incident_id is not None else None
    except (ValueError, AttributeError):
        incident = None
    resource_type = re.sub(r"[^a-z0-9]+", "-", event.aggregate_type.lower()).strip("-")
    if not resource_type or len(resource_type) > 64:
        resource_type = "event"
    name = re.sub(r"[^a-zA-Z0-9]+", "-", str(event.event_type).lower()).strip("-")
    action_name = f"event.{name}"[:128]
    outcome = payload.get("decision") or payload.get("status") or str(event.event_type)
    outcome = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(outcome)).strip("-").lower()[:64]
    if not outcome:
        outcome = "recorded"
    actor = event.metadata.get("actor") if event.metadata else None
    return AuditAction(
        event_id=event.event_id,
        action=action_name,
        actor=str(actor) if actor is not None else "system",
        resource_type=resource_type,
        resource_id=event.aggregate_id,
        incident_id=incident,
        outcome=outcome,
        occurred_at=event.occurred_at,
    )


class AuditRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = Field(strict=True, ge=1, le=1)
    tenant_id: UUID
    stream_id: UUID
    sequence: int = Field(strict=True, ge=1, le=2**63 - 1)
    previous_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    action: AuditAction

    @model_validator(mode="after")
    def validate_genesis(self) -> "AuditRecord":
        if self.sequence == 1 and self.previous_digest != _GENESIS:
            raise ValueError("first record must reference the genesis digest")
        return self

    def canonical_bytes(self) -> bytes:
        return json.dumps(
            self.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")

    def digest(self) -> str:
        return hashlib.sha256(_DOMAIN + self.canonical_bytes()).hexdigest()

    def checkpoint(self) -> AuditCheckpoint:
        return AuditCheckpoint(
            version=1,
            tenant_id=self.tenant_id,
            stream_id=self.stream_id,
            sequence=self.sequence,
            digest=self.digest(),
            previous_digest=self.previous_digest,
        )


class AuditVerificationError(ValueError):
    """An audit stream does not match its chain or external checkpoint."""


@dataclass(frozen=True)
class AuditVerification:
    records: int
    anchored_sequence: int
    unanchored_records: int


@dataclass(frozen=True)
class AuditReconciliation:
    records: int
    external_sequence: int
    local_acknowledged_sequence: int
    unanchored_records: int


def verify_records(
    records: list[AuditRecord], checkpoint: AuditCheckpoint | None = None
) -> AuditVerification:
    """Verify a complete stream from genesis; an external anchor may be older than its head."""
    try:
        checked = [AuditRecord.model_validate(record.model_dump()) for record in records]
        anchor = (
            AuditCheckpoint.model_validate(checkpoint.model_dump())
            if checkpoint is not None
            else None
        )
    except ValidationError as exc:
        raise AuditVerificationError("invalid audit record or checkpoint") from exc
    previous = _GENESIS
    for sequence, record in enumerate(checked, start=1):
        if (
            record.sequence != sequence
            or record.previous_digest != previous
            or record.tenant_id != checked[0].tenant_id
            or record.stream_id != checked[0].stream_id
        ):
            raise AuditVerificationError("audit stream ordering or identity mismatch")
        previous = record.digest()
    anchored_sequence = 0
    if anchor is not None:
        if anchor.sequence > len(checked) or checked[anchor.sequence - 1].checkpoint() != anchor:
            raise AuditVerificationError("external checkpoint does not match audit stream")
        anchored_sequence = anchor.sequence
    return AuditVerification(
        records=len(checked),
        anchored_sequence=anchored_sequence,
        unanchored_records=len(checked) - anchored_sequence,
    )
