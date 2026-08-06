"""The egress/subscriber Protocol (ADR 0005 §Egress abstraction).

An ``EgressAdapter`` is any object that can receive an event. The relay calls
``on_event`` once per ``(event, subscriber)`` delivery. In-process
subscribers (e.g. a future memory agent) satisfy the same Protocol — despite
the "egress" name, it is the general subscriber contract for Phase 1.

Which event types a subscriber receives is declared at *registration* time
(:mod:`sentinel.events.registry`), not on the adapter — so the outbox only
writes delivery rows for events a subscriber actually asked for.
"""

from typing import Protocol, runtime_checkable

from sentinel.events.envelope import Event


@runtime_checkable
class EgressAdapter(Protocol):
    async def on_event(self, event: Event) -> None:
        """Handle one delivered event. Raising signals delivery failure; the
        relay records the error and schedules a retry (or dead-letters)."""
        ...
