"""In-process subscriber registry (ADR 0004 amendment §How new subscribers
get their delivery rows).

Subscribers declare which ``event_type`` values they care about when they
register. The outbox asks :meth:`SubscriberRegistry.matching` which
subscribers want a given event, and inserts a delivery row for each — so the
``event_deliveries`` table records exactly what each subscriber committed to
consume, nothing more. The relay asks :meth:`SubscriberRegistry.get` to find
the handler for a delivery row's subscriber name.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from sentinel.egress.base import EgressAdapter


@dataclass(frozen=True)
class Subscriber:
    name: str
    event_types: frozenset[str]
    handler: EgressAdapter


class SubscriberRegistry:
    """Maps subscriber name → its declared interest + handler."""

    def __init__(self) -> None:
        self._subscribers: dict[str, Subscriber] = {}

    def register(
        self,
        name: str,
        *,
        event_types: Iterable[str],
        handler: EgressAdapter,
    ) -> None:
        """Register (or replace) a subscriber and the event types it wants.

        Registration is not retroactive: a subscriber added after an event
        was emitted gets no delivery row for that event (ADR 0004 amendment).
        """

        self._subscribers[name] = Subscriber(
            name=name,
            event_types=frozenset(event_types),
            handler=handler,
        )

    def matching(self, event_type: str) -> list[Subscriber]:
        """Subscribers that declared interest in ``event_type``."""

        return [s for s in self._subscribers.values() if event_type in s.event_types]

    def get(self, name: str) -> Subscriber | None:
        return self._subscribers.get(name)

    def names(self) -> frozenset[str]:
        return frozenset(self._subscribers)
