"""P2 monitoring, logging and correlation nodes."""

from typing import Any
from uuid import uuid4

from sentinel.db.repository import tenant_scoped
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.graph.context import incident_namespace
from sentinel.graph.deps import ReadOnlyNodeDeps
from sentinel.graph.state import (
    CorrelationResult,
    EvidenceRef,
    IncidentState,
)


def _service(state: IncidentState) -> str:
    payload = state["trigger"].payload
    labels_value = payload.get("labels")
    labels = labels_value if isinstance(labels_value, dict) else payload
    return str(labels.get("pod") or labels.get("service") or "unknown")


def correlate_runtime_evidence(
    service: str,
    namespace: str,
    monitoring: list[dict[str, object]],
    logging: list[dict[str, object]],
) -> tuple[list[str], float]:
    findings: list[str] = []
    for metrics in monitoring:
        values = metrics.get("values")
        if isinstance(values, dict):
            degraded = [
                str(key)
                for key, value in values.items()
                if isinstance(value, (int, float))
                and key.lower() in {"error_rate", "latency_p95", "restarts", "saturation"}
                and value > 0
            ]
            if degraded:
                findings.append(
                    f"monitoring signals for {service}/{namespace}: {', '.join(degraded)}"
                )
    for log_window in logging:
        lines = log_window.get("lines")
        if isinstance(lines, list):
            error_lines = [
                str(line)[:300]
                for line in lines
                if any(
                    word in str(line).lower() for word in ("error", "exception", "timeout", "fatal")
                )
            ]
            if error_lines:
                findings.append(
                    f"logging signals for {service}/{namespace}: "
                    f"{len(error_lines)} error-like lines"
                )
    confidence = 1.0 if findings else 0.0
    return findings, confidence


async def monitoring(state: IncidentState, deps: ReadOnlyNodeDeps) -> dict[str, Any]:
    if deps.runtime_evidence is None:
        return {}
    service = _service(state)
    namespace = incident_namespace(state["trigger"]) or "default"
    snapshot = await deps.runtime_evidence.metrics(
        service=service,
        namespace=namespace,
        window="15m",
    )
    payload: dict[str, object] = {
        "service": snapshot.service,
        "namespace": snapshot.namespace,
        "window": snapshot.window,
        "values": snapshot.values,
    }
    async with tenant_scoped(deps.session_factory, deps.tenant_id) as (session, repo):
        evidence = await repo.add_evidence(
            incident_id=state["incident_id"],
            source="monitoring",
            tool_name="runtime_metrics",
            payload=payload,
        )
        await emit(
            session,
            build_event(
                EventType.METRIC_SNAPSHOT_QUERY_COMPLETED,
                tenant_id=deps.tenant_id,
                correlation_id=state["correlation_id"],
                aggregate_type="evidence",
                aggregate_id=evidence.id,
                payload=payload,
                actor="monitoring-agent",
            ),
            deps.registry,
        )
    return {
        "evidence": state.get("evidence", [])
        + [
            EvidenceRef(
                evidence_id=evidence.id,
                source="monitoring",
                tool_name="runtime_metrics",
            )
        ]
    }


async def logging(state: IncidentState, deps: ReadOnlyNodeDeps) -> dict[str, Any]:
    if deps.runtime_evidence is None:
        return {}
    service = _service(state)
    namespace = incident_namespace(state["trigger"]) or "default"
    window = await deps.runtime_evidence.logs(
        service=service,
        namespace=namespace,
        window="15m",
    )
    payload: dict[str, object] = {
        "service": window.service,
        "namespace": window.namespace,
        "window": window.window,
        "lines": list(window.lines),
    }
    async with tenant_scoped(deps.session_factory, deps.tenant_id) as (session, repo):
        evidence = await repo.add_evidence(
            incident_id=state["incident_id"],
            source="logging",
            tool_name="runtime_logs",
            payload=payload,
        )
        await emit(
            session,
            build_event(
                EventType.LOG_WINDOW_QUERY_COMPLETED,
                tenant_id=deps.tenant_id,
                correlation_id=state["correlation_id"],
                aggregate_type="evidence",
                aggregate_id=evidence.id,
                payload=payload,
                actor="logging-agent",
            ),
            deps.registry,
        )
    return {
        "evidence": state.get("evidence", [])
        + [
            EvidenceRef(
                evidence_id=evidence.id,
                source="logging",
                tool_name="runtime_logs",
            )
        ]
    }


async def correlation(state: IncidentState, deps: ReadOnlyNodeDeps) -> dict[str, Any]:
    async with tenant_scoped(deps.session_factory, deps.tenant_id) as (_, repo):
        evidence_rows = await repo.list_evidence(state["incident_id"])
    monitoring = [row.payload for row in evidence_rows if row.source == "monitoring"]
    logging = [row.payload for row in evidence_rows if row.source == "logging"]
    service = _service(state)
    namespace = incident_namespace(state["trigger"]) or "default"
    findings, confidence = correlate_runtime_evidence(
        service,
        namespace,
        monitoring,
        logging,
    )
    result = CorrelationResult(
        correlation_id=uuid4(),
        service=service,
        namespace=namespace,
        findings=findings,
        confidence=1.0 if findings else 0.0,
    )
    async with tenant_scoped(deps.session_factory, deps.tenant_id) as (session, _):
        await emit(
            session,
            build_event(
                EventType.CORRELATION_COMPLETED,
                tenant_id=deps.tenant_id,
                correlation_id=state["correlation_id"],
                aggregate_type="incident",
                aggregate_id=state["incident_id"],
                payload={
                    "incident_id": str(state["incident_id"]),
                    "service": service,
                    "namespace": namespace,
                    "finding_count": len(findings),
                    "confidence": result.confidence,
                },
                actor="correlation-agent",
            ),
            deps.registry,
        )
    return {"correlation": result}
