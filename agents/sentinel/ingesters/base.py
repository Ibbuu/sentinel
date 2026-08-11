"""Ingester protocol + the normalized trigger it produces (ADR 0005, 0007).

An ingester's only job is to turn one source-specific payload into an
:class:`IncidentTrigger` — a normalized description of "an incident wants to
start", including its dedup fingerprint and the receipt event to emit. It does
**no** I/O: no DB, no graph, no dedup query. The ingest service (wired in the
API) takes the trigger, runs the ADR 0007 dedup, persists, and starts the
graph. Keeping parse pure is what lets every ingester be unit-tested offline.
"""

from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel, Field

from sentinel.events.catalog import EventType


class ManualReportData(BaseModel):
    """The extra ``manual_reports`` row a manual trigger carries."""

    description: str
    severity: str
    suspected_service: str | None = None
    suspected_namespace: str | None = None
    tags: list[str] = Field(default_factory=list)


class IncidentTrigger(BaseModel):
    """Everything the ingest service needs to dedup, persist, and announce a
    new incident — with no reference back to the raw transport."""

    alert_source: str
    fingerprint: str
    correlation_id: UUID
    alert_payload: dict[str, Any]
    reported_by: str | None = None
    receipt_event_type: EventType
    receipt_payload: dict[str, Any]
    manual_report: ManualReportData | None = None


class Ingester(Protocol):
    """Turns one raw payload into an :class:`IncidentTrigger`. Implementations
    are pure and side-effect-free."""

    source: str

    def parse(self, raw: dict[str, Any]) -> IncidentTrigger: ...
