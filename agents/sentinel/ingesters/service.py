"""Ingest service — the dedup → persist → announce → start-run pipeline.

An ingester produces an :class:`IncidentTrigger`; this service decides whether
it becomes a new incident. It applies the ADR 0007 rolling-window dedup, and
on a miss creates the incident (+ its manual report), emits the receipt event
and ``IncidentCreated`` in the same transaction, and — only after commit —
starts the graph run via the injected ``start_run`` callback (the API's
background scheduler). Deduped triggers return the existing incident and start
nothing.

The graph start is injected rather than called directly so the whole service
is unit-testable without a runtime.
"""

from collections.abc import Awaitable, Callable
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.db.repository import TenantScopedRepository
from sentinel.events.catalog import EventType, IncidentCreatedPayload, build_event
from sentinel.events.outbox import emit
from sentinel.events.registry import SubscriberRegistry
from sentinel.graph.state import IncidentState, TriggerRef, new_incident_state
from sentinel.ingesters.base import IncidentTrigger

StartRun = Callable[[UUID, IncidentState], Awaitable[None]]


class IngestResult(BaseModel):
    incident_id: UUID
    deduped: bool


class IngestService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        registry: SubscriberRegistry,
        tenant_id: UUID,
        start_run: StartRun,
    ) -> None:
        self._session_factory = session_factory
        self._registry = registry
        self._tenant_id = tenant_id
        self._start_run = start_run

    async def ingest(self, trigger: IncidentTrigger) -> IngestResult:
        async with self._session_factory() as session, session.begin():
            repo = TenantScopedRepository(session, self._tenant_id)

            existing = await repo.find_active_incident_by_fingerprint(trigger.fingerprint)
            if existing is not None:
                return IngestResult(incident_id=existing.id, deduped=True)

            incident = await repo.add_incident(
                correlation_id=trigger.correlation_id,
                status="open",
                alert_source=trigger.alert_source,
                alert_payload=trigger.alert_payload,
                reported_by=trigger.reported_by,
                fingerprint=trigger.fingerprint,
            )
            if trigger.manual_report is not None:
                await repo.add_manual_report(
                    incident_id=incident.id,
                    description=trigger.manual_report.description,
                    severity=trigger.manual_report.severity,
                    suspected_service=trigger.manual_report.suspected_service,
                    suspected_namespace=trigger.manual_report.suspected_namespace,
                    tags=trigger.manual_report.tags,
                )

            await emit(
                session,
                build_event(
                    trigger.receipt_event_type,
                    tenant_id=self._tenant_id,
                    correlation_id=trigger.correlation_id,
                    aggregate_type="incident",
                    aggregate_id=incident.id,
                    payload=trigger.receipt_payload,
                    actor=f"{trigger.alert_source}-ingester",
                ),
                self._registry,
            )
            await emit(
                session,
                build_event(
                    EventType.INCIDENT_CREATED,
                    tenant_id=self._tenant_id,
                    correlation_id=trigger.correlation_id,
                    aggregate_type="incident",
                    aggregate_id=incident.id,
                    payload=IncidentCreatedPayload(
                        incident_id=incident.id, alert_source=trigger.alert_source
                    ),
                    actor=f"{trigger.alert_source}-ingester",
                ),
                self._registry,
            )
            incident_id = incident.id

        kind: Literal["alert", "manual"] = (
            "manual" if trigger.manual_report is not None else "alert"
        )
        state = new_incident_state(
            tenant_id=self._tenant_id,
            incident_id=incident_id,
            correlation_id=trigger.correlation_id,
            trigger=TriggerRef(kind=kind, payload=trigger.alert_payload),
        )
        await self._start_run(incident_id, state)
        return IngestResult(incident_id=incident_id, deduped=False)
