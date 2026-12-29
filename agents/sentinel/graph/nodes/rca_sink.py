"""RCA & Memory sink (design §4.7).

The terminal node. Writes a plain-text RCA to the events log and to S3,
emits ``RCAGenerated`` / ``IncidentClosed`` / ``MemoryUpdated``, and sets the
incident's final status. It **never fails the incident**: if the LLM errors,
it writes a placeholder and still closes; if S3 is unavailable, it logs and
still closes (the RCA is in the events log regardless).

Final status is derived from how we got here:
- operator rejected the remediation → ``failed_awaiting_human``
- the agent could not safely auto-fix and handed back a recommendation
  (no approval) → ``escalated``
- verification / remediation did not succeed → ``failed``
- otherwise → ``closed``

Either way the RCA always carries a "Recommended remediation" section (ADR 0012).
"""

from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from sentinel.db.repository import tenant_scoped
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.graph.deps import ReadOnlyNodeDeps
from sentinel.graph.state import IncidentState
from sentinel.log import get_logger

log = get_logger(__name__)

_PLACEHOLDER = "RCA generation failed, see the event log for details."


def _final_status(state: IncidentState) -> str:
    if state.get("remediation_policy_blocked"):
        return "escalated"
    approval = state.get("approval")
    verification = state.get("verification_result")
    remediation = state.get("remediation_result")
    if approval is not None and approval.decision == "rejected":
        return "failed_awaiting_human"
    if remediation is not None and remediation.status in {"unknown", "executing", "blocked"}:
        return "escalated"
    # No approval was created (the agent proposed no action). Either the service
    # was already healthy — a transient alarm, so the incident is resolved — or
    # the fix needs a human, so it is escalated with the recommendation (ADR 0012).
    if approval is None:
        return "closed" if state.get("resolved") else "escalated"
    # An approved remediation whose recovery verified → resolved.
    if verification is not None and verification.outcome == "succeeded":
        return "closed"
    # Reached the sink with an approved action that did not verify: the loop
    # exhausted its attempts (the agent tried what it could). Escalate to a human
    # with the recommendation rather than pretend success or report a bare failure.
    return "escalated"


async def _generate_rca(deps: ReadOnlyNodeDeps, state: IncidentState, status: str) -> str:
    hypothesis = state.get("hypothesis")
    proposed = state.get("proposed_action")
    recommendation = state.get("recommendation")
    remediation = state.get("remediation_result")
    if state.get("remediation_policy_blocked"):
        attempted = "not by this run; a previous executor may have sent a request"
    else:
        attempted = proposed.action_type if proposed else "none"
    messages = [
        SystemMessage(
            "You are the SRE documentation agent. Write a concise plain-text root "
            "cause analysis (RCA) in Markdown for the incident below, with these "
            "sections: Root cause; What was done; Outcome; Recommended remediation "
            "(the human-actionable fix); and Prevention — concrete measures to stop "
            "this class of incident from recurring (e.g. set resource "
            "requests/limits, add readiness/liveness probes, pin/verify image tags, "
            "add a PodDisruptionBudget or autoscaling, add monitoring/alerts, or a "
            "CI check). Prevention is required, just as a real SRE would follow up."
        ),
        HumanMessage(
            f"Incident {state['incident_id']} ended with status={status}.\n"
            f"Hypothesis / root cause: {hypothesis.description if hypothesis else 'n/a'}\n"
            f"Automated remediation attempted: {attempted}\n"
            f"Remediation outcome: "
            f"{remediation.status if remediation else 'none'}\n"
            f"Recommended remediation: {recommendation or 'n/a'}\n"
            f"Evidence items: {len(state.get('evidence', []))}"
        ),
    ]
    response = (
        await deps.llm_rate_limiter.invoke(deps.model_for("rca"), messages)
        if deps.llm_rate_limiter is not None
        else await deps.model_for("rca").ainvoke(messages)
    )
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

    # Always attach the agent's recommendation verbatim — the operator's takeaway
    # must not depend on the RCA narrator remembering to include it (ADR 0012).
    recommendation = state.get("recommendation")
    remediation = state.get("remediation_result")
    if state.get("remediation_policy_blocked"):
        rca_text += (
            "\n\n## Remediation disabled\n"
            "This run did not execute the approved action. A previous executor "
            "may already have sent a request; reconcile its outcome.\n"
        )
    if remediation is not None and remediation.status == "unknown":
        rca_text += (
            "\n\n## Remediation outcome unknown\n"
            "The external write may have taken effect. Investigate and reconcile "
            "before any further remediation.\n"
        )
    if remediation is not None and remediation.status == "blocked":
        rca_text += "\n\n## Remediation blocked\nWrites were paused; no write was sent.\n"
    if recommendation:
        rca_text = f"{rca_text}\n\n## Recommended remediation\n{recommendation}\n"

    s3_key = f"rca/{deps.tenant_id}/{incident_id}.md"
    if deps.archiver is not None:
        try:
            await deps.archiver.archive(key=s3_key, body=rca_text.encode("utf-8"))
        except Exception:  # noqa: BLE001 — S3 failure must not fail the incident
            log.exception("rca.s3_write_failed", incident_id=str(incident_id), s3_key=s3_key)

    async with tenant_scoped(deps.session_factory, deps.tenant_id) as (session, repo):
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
