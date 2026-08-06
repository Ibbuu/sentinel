"""Unit tests for the event envelope."""

from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from sentinel.events.envelope import Event


def _event(**overrides: Any) -> Event:
    base: dict[str, Any] = {
        "event_type": "IncidentCreated",
        "tenant_id": uuid4(),
        "correlation_id": uuid4(),
        "aggregate_type": "incident",
        "aggregate_id": uuid4(),
    }
    base.update(overrides)
    return Event(**base)


def test_defaults_and_dispatch_key() -> None:
    event = _event()
    assert event.event_version == 1
    assert event.dispatch_key == ("IncidentCreated", 1)
    assert event.payload == {}
    assert event.metadata == {}
    assert event.occurred_at.tzinfo is not None


def test_event_is_frozen() -> None:
    event = _event()
    with pytest.raises(ValidationError):
        event.event_type = "SomethingElse"  # type: ignore[misc]


def test_json_round_trip() -> None:
    event = _event(payload={"incident_id": str(uuid4()), "alert_source": "manual"})
    restored = Event.model_validate(event.model_dump(mode="json"))
    assert restored == event
