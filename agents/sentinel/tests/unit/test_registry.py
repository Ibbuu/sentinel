"""Unit tests for the subscriber registry."""

from sentinel.events.envelope import Event
from sentinel.events.registry import SubscriberRegistry


class _Recorder:
    def __init__(self) -> None:
        self.seen: list[Event] = []

    async def on_event(self, event: Event) -> None:
        self.seen.append(event)


def test_matching_returns_only_interested_subscribers() -> None:
    registry = SubscriberRegistry()
    registry.register("slack", event_types={"ApprovalRequested"}, handler=_Recorder())
    registry.register("memory", event_types={"IncidentClosed", "RCAGenerated"}, handler=_Recorder())

    assert [s.name for s in registry.matching("ApprovalRequested")] == ["slack"]
    assert [s.name for s in registry.matching("IncidentClosed")] == ["memory"]
    # A type nobody subscribed to yields nothing — a legitimate outcome.
    assert registry.matching("EvidenceCollected") == []


def test_get_and_names() -> None:
    registry = SubscriberRegistry()
    handler = _Recorder()
    registry.register("slack", event_types={"ApprovalRequested"}, handler=handler)

    found = registry.get("slack")
    assert found is not None
    assert found.handler is handler
    assert registry.get("nobody") is None
    assert registry.names() == frozenset({"slack"})


def test_register_replaces_existing() -> None:
    registry = SubscriberRegistry()
    registry.register("slack", event_types={"ApprovalRequested"}, handler=_Recorder())
    registry.register("slack", event_types={"IncidentClosed"}, handler=_Recorder())
    assert registry.matching("ApprovalRequested") == []
    assert [s.name for s in registry.matching("IncidentClosed")] == ["slack"]
