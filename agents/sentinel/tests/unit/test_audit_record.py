"""Canonical audit record and independently supplied checkpoint checks."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from sentinel.audit.collector import AuditCheckpoint
from sentinel.audit.record import AuditAction, AuditRecord, AuditVerificationError, verify_records


def _action() -> AuditAction:
    return AuditAction(
        event_id=uuid4(),
        action="approval.decision_submitted",
        actor="operator@example.test",
        resource_type="approval",
        resource_id=uuid4(),
        incident_id=uuid4(),
        outcome="approved",
        occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _record(sequence: int = 1, previous_digest: str = "0" * 64) -> AuditRecord:
    return AuditRecord(
        version=1,
        tenant_id=uuid4(),
        stream_id=uuid4(),
        sequence=sequence,
        previous_digest=previous_digest,
        action=_action(),
    )


def test_canonical_format_is_stable_and_roundtrips() -> None:
    record = _record()
    encoded = record.canonical_bytes()
    assert AuditRecord.model_validate_json(encoded) == record
    assert AuditRecord.model_validate_json(encoded).canonical_bytes() == encoded
    assert len(record.digest()) == 64
    assert record.checkpoint().digest == record.digest()


def test_version_one_canonical_test_vector() -> None:
    record = AuditRecord(
        version=1,
        tenant_id=UUID(int=1),
        stream_id=UUID(int=2),
        sequence=1,
        previous_digest="0" * 64,
        action=AuditAction(
            event_id=UUID(int=3),
            action="approval.submitted",
            actor="operator",
            resource_type="approval",
            resource_id=UUID(int=4),
            outcome="approved",
            occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
    )
    assert record.canonical_bytes() == (
        b'{"action":{"action":"approval.submitted","actor":"operator",'
        b'"event_id":"00000000-0000-0000-0000-000000000003","incident_id":null,'
        b'"occurred_at":"2026-01-01T00:00:00Z","outcome":"approved",'
        b'"resource_id":"00000000-0000-0000-0000-000000000004","resource_type":"approval"},'
        b'"previous_digest":"0000000000000000000000000000000000000000000000000000000000000000",'
        b'"sequence":1,"stream_id":"00000000-0000-0000-0000-000000000002",'
        b'"tenant_id":"00000000-0000-0000-0000-000000000001","version":1}'
    )
    assert record.digest() == "d864088ea86d0175e345fc722b968828c0b2c71d1e88249eb81156f0ec5cd50e"


def test_verify_chain_with_external_checkpoint() -> None:
    first = _record()
    second = first.model_copy(
        update={"sequence": 2, "previous_digest": first.digest(), "action": _action()}
    )
    checkpoint = first.checkpoint()
    result = verify_records([first, second], checkpoint)
    assert result.records == 2
    assert result.anchored_sequence == 1
    assert result.unanchored_records == 1


def test_verification_rejects_mutation_gap_fork_and_truncation() -> None:
    first = _record()
    second = first.model_copy(
        update={"sequence": 2, "previous_digest": first.digest(), "action": _action()}
    )
    altered = first.model_copy(
        update={"action": first.action.model_copy(update={"actor": "other"})}
    )
    for records, checkpoint in (
        ([altered, second], second.checkpoint()),
        ([first], second.checkpoint()),
        ([second], None),
        ([first, second.model_copy(update={"tenant_id": uuid4()})], None),
        ([first, second.model_copy(update={"stream_id": uuid4()})], None),
        ([first, second.model_copy(update={"previous_digest": "f" * 64})], None),
    ):
        with pytest.raises(AuditVerificationError):
            verify_records(records, checkpoint)


def test_external_checkpoint_must_match_stream_and_digest() -> None:
    first = _record()
    for checkpoint in (
        first.checkpoint().model_copy(update={"digest": "f" * 64}),
        first.checkpoint().model_copy(update={"tenant_id": uuid4()}),
        first.checkpoint().model_copy(update={"stream_id": uuid4()}),
    ):
        with pytest.raises(AuditVerificationError):
            verify_records([first], checkpoint)
    with pytest.raises(AuditVerificationError):
        verify_records([], AuditCheckpoint.model_validate(first.checkpoint().model_dump()))


def test_action_has_no_unstructured_payload_or_naive_timestamp() -> None:
    action = _action().model_dump()
    action["payload"] = {"prompt": "not permitted"}
    with pytest.raises(ValidationError):
        AuditAction.model_validate(action)
    action.pop("payload")
    action["occurred_at"] = datetime(2026, 1, 1)
    with pytest.raises(ValidationError):
        AuditAction.model_validate(action)
