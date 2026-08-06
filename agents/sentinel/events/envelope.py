"""The versioned event envelope (ADR 0004 §Event envelope).

Every event that lands in the ``events`` table shares this shape. The
envelope is immutable (``frozen``) — events are facts about the past, not
mutable records. ``payload`` and ``metadata`` are free-form dicts stored as
JSONB; the catalog (:mod:`sentinel.events.catalog`) is what gives specific
event types typed, validated payloads.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


def utcnow() -> datetime:
    """Timezone-aware UTC now — the single clock the event layer uses."""

    return datetime.now(UTC)


class Event(BaseModel):
    """An immutable event envelope.

    Handlers dispatch on ``(event_type, event_version)`` so a v2 payload
    never reaches a v1 consumer (ADR 0004). ``occurred_at`` is the logical
    event time; it is persisted into ``events.created_at`` so the envelope
    round-trips exactly.
    """

    model_config = ConfigDict(frozen=True)

    event_id: UUID = Field(default_factory=uuid4)
    event_type: str
    event_version: int = 1
    tenant_id: UUID
    correlation_id: UUID
    aggregate_type: str
    aggregate_id: UUID
    occurred_at: datetime = Field(default_factory=utcnow)
    payload: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def dispatch_key(self) -> tuple[str, int]:
        return (self.event_type, self.event_version)
