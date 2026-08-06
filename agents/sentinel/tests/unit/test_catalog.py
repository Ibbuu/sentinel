"""Unit tests for the event catalog."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from sentinel.events.catalog import (
    PAYLOAD_MODELS,
    EventType,
    IncidentCreatedPayload,
    build_event,
)


def test_every_event_type_has_a_payload_model() -> None:
    assert set(PAYLOAD_MODELS) == set(EventType)


def test_build_event_sets_type_validates_payload_and_metadata() -> None:
    incident_id = uuid4()
    event = build_event(
        EventType.INCIDENT_CREATED,
        tenant_id=uuid4(),
        correlation_id=uuid4(),
        aggregate_type="incident",
        aggregate_id=incident_id,
        payload={"incident_id": str(incident_id), "alert_source": "manual"},
        actor="supervisor-agent",
        trace_id="trace-123",
    )
    assert event.event_type == "IncidentCreated"
    assert event.payload["alert_source"] == "manual"
    assert event.metadata == {"actor": "supervisor-agent", "trace_id": "trace-123"}


def test_build_event_rejects_invalid_payload() -> None:
    with pytest.raises(ValidationError):
        build_event(
            EventType.INCIDENT_CREATED,
            tenant_id=uuid4(),
            correlation_id=uuid4(),
            aggregate_type="incident",
            aggregate_id=uuid4(),
            payload={"unexpected": "field"},
        )


def test_build_event_accepts_a_payload_model_instance() -> None:
    incident_id = uuid4()
    event = build_event(
        EventType.INCIDENT_CREATED,
        tenant_id=uuid4(),
        correlation_id=uuid4(),
        aggregate_type="incident",
        aggregate_id=incident_id,
        payload=IncidentCreatedPayload(incident_id=incident_id, alert_source="alertmanager"),
    )
    assert event.payload["alert_source"] == "alertmanager"
    assert event.metadata == {}
