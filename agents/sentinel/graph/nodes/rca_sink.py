"""RCA & Memory sink (design §4.7).

The terminal node. Writes a plain-text RCA to the events log and to S3,
emits ``RCAGenerated`` / ``IncidentClosed`` / ``MemoryUpdated``, and sets the
incident's final status. It **never fails the incident**: if the LLM errors,
it writes a placeholder and still closes; if S3 is unavailable, it logs and
still closes (the RCA is in the events log regardless).

Final status is derived from how we got here:
- operator rejected the remediation → ``failed_awaiting_human``
- verification did not succeed → ``failed``
- otherwise → ``closed``
"""

from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from sentinel.db.repository import TenantScopedRepository
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.graph.deps import ReadOnlyNodeDeps
from sentinel.graph.state import IncidentState
from sentinel.log import get_logger

log = get_logger(__name__)

_PLACEHOLDER = "RCA generation failed, see the event log for details."


def _final_status(state: IncidentState) -> str:
    approval = state.get("approval")
    verification = state.get("verification_result")
    if approval is not None and approval.decision == "rejected":
        return "failed_awaiting_human"
    if verification is not None and verification.outcome != "succeeded":
        return "failed"
    return "closed"


async def _generate_rca(deps: ReadOnlyNodeDeps, state: IncidentState, status: str) -> str:
    hypothesis = state.get("hypothesis")
    proposed = state.get("proposed_action")
    messages = [
        SystemMessage(
            "You are the documentation agent. Write a concise plain-text root "
            "cause analysis (RCA) in Markdown for the incident below."
        ),
        HumanMessage(
            f"Incident {state['incident_id']} closed with status={status}.\n"
            f"Hypothesis: {hypothesis.description if hypothesis else 'n/a'}\n"
            f"Remediation: {proposed.action_type if proposed else 'none'}\n"
            f"Evidence items: {len(state.get('evidence', []))}"
        ),
    ]
    response = await deps.chat_model.ainvoke(messages)
    return response.content if isinstance(response.content, str) else str(response.content)


async def rca_sink(state: IncidentState, deps: ReadOnlyNodeDeps) -> dict[str, Any]:
    incident_id = state["incident_id"]
    correlation_id = state["correlation_id"]
    status = _final_status(state)

    try:
        rca_text = await _generate_rca(deps, state, status)
    except Exception:  # noqa: BLE001 — the sink must never fail the incident
        log.exception("rca.generation_failed", incident_id=str(incident_id))
        rca_text = _PLACEHOLDER

    s3_key = f"rca/{deps.tenant_id}/{incident_id}.md"
    if deps.archiver is not None:
        try:
            await deps.archiver.archive(key=s3_key, body=rca_text.encode("utf-8"))
        except Exception:  # noqa: BLE001 — S3 failure must not fail the incident
            log.exception("rca.s3_write_failed", incident_id=str(incident_id), s3_key=s3_key)

    async with deps.session_factory() as session, session.begin():
        repo = TenantScopedRepository(session, deps.tenant_id)
        await emit(
            session,
            build_event(
                EventType.RCA_GENERATED,
                tenant_id=deps.tenant_id,
                correlation_id=correlation_id,
                aggregate_type="incident",
                aggregate_id=incident_id,
                payload={"incident_id": str(incident_id), "s3_key": s3_key, "rca": rca_text},
                actor="documentation-agent",
            ),
            deps.registry,
        )
        await emit(
            session,
            build_event(
                EventType.INCIDENT_CLOSED,
                tenant_id=deps.tenant_id,
                correlation_id=correlation_id,
                aggregate_type="incident",
                aggregate_id=incident_id,
                payload={"incident_id": str(incident_id), "status": status},
                actor="documentation-agent",
            ),
            deps.registry,
        )
        await emit(
            session,
            build_event(
                EventType.MEMORY_UPDATED,
                tenant_id=deps.tenant_id,
                correlation_id=correlation_id,
                aggregate_type="incident",
                aggregate_id=incident_id,
                payload={"incident_id": str(incident_id)},
                actor="memory-agent",
            ),
            deps.registry,
        )
        await repo.close_incident(incident_id, status=status)

    return {}
