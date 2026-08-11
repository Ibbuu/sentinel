"""Unit tests for the Slack egress adapter (offline — injected transport)."""

from typing import Any
from uuid import uuid4

import pytest

from sentinel.egress.slack import SlackDeliveryError, SlackEgressAdapter
from sentinel.events.catalog import EventType
from sentinel.events.envelope import Event
from sentinel.tenancy import DEFAULT_TENANT_ID


def _event(event_type: str, payload: dict[str, Any]) -> Event:
    return Event(
        event_type=event_type,
        tenant_id=DEFAULT_TENANT_ID,
        correlation_id=uuid4(),
        aggregate_type="approval",
        aggregate_id=uuid4(),
        payload=payload,
    )


def _approval_event() -> Event:
    return _event(
        EventType.APPROVAL_REQUESTED.value,
        {
            "approval_id": str(uuid4()),
            "incident_id": str(uuid4()),
            "risk_score": 0.42,
        },
    )


async def test_posts_formatted_message_on_approval_requested() -> None:
    sent: list[tuple[str, dict[str, Any]]] = []

    async def transport(url: str, body: dict[str, Any]) -> int:
        sent.append((url, body))
        return 200

    adapter = SlackEgressAdapter("https://hooks.slack.test/x", transport=transport)
    event = _approval_event()
    await adapter.on_event(event)

    assert len(sent) == 1
    url, body = sent[0]
    assert url == "https://hooks.slack.test/x"
    assert "Approval requested" in body["text"]
    assert f"sentinel approvals show {event.payload['approval_id']}" in body["text"]


async def test_non_2xx_raises_so_the_relay_retries() -> None:
    async def transport(url: str, body: dict[str, Any]) -> int:
        return 500

    adapter = SlackEgressAdapter("https://hooks.slack.test/x", transport=transport)
    with pytest.raises(SlackDeliveryError):
        await adapter.on_event(_approval_event())


async def test_ignores_unrelated_event_types() -> None:
    called = False

    async def transport(url: str, body: dict[str, Any]) -> int:
        nonlocal called
        called = True
        return 200

    adapter = SlackEgressAdapter("https://hooks.slack.test/x", transport=transport)
    await adapter.on_event(_event(EventType.INCIDENT_CLOSED.value, {}))
    assert called is False
