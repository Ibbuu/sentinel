"""Incident context extraction (ADR 0011).

The trigger payload carries what the incident is actually about — the alert's
``namespace``/``pod``, or a manual report's suspected service. Every LLM node
should be anchored to that concrete target rather than left to infer it from a
raw payload dump, which is how a weaker model drifts off-context and invents
resource names. These helpers surface the target in a form the prompts state
explicitly.
"""

from typing import Any

from sentinel.graph.state import TriggerRef


def _alert_labels(payload: dict[str, Any]) -> dict[str, Any]:
    """Alertmanager nests identity under ``labels``; some payloads carry the
    labels flat. Accept either."""
    labels = payload.get("labels")
    return labels if isinstance(labels, dict) else payload


def incident_focus(trigger: TriggerRef) -> str:
    """A one-line statement of what the incident concerns, for the prompts."""
    payload = trigger.payload
    if trigger.kind == "alert":
        labels = _alert_labels(payload)
        parts = [f"{k}={labels[k]}" for k in ("alertname", "namespace", "pod") if labels.get(k)]
        return ", ".join(parts) or "an Alertmanager alert with no identifying labels"
    parts = []
    if payload.get("suspected_service"):
        parts.append(f"service={payload['suspected_service']}")
    if payload.get("suspected_namespace"):
        parts.append(f"namespace={payload['suspected_namespace']}")
    focus = ", ".join(parts)
    description = payload.get("description")
    if description:
        focus = f"{focus} — {description}" if focus else str(description)
    return focus or "a manually reported incident with no specifics"


def incident_namespace(trigger: TriggerRef) -> str | None:
    """The namespace the investigation should scope to, if known."""
    payload = trigger.payload
    if trigger.kind == "alert":
        namespace = _alert_labels(payload).get("namespace")
        return str(namespace) if namespace else None
    namespace = payload.get("suspected_namespace")
    return str(namespace) if namespace else None
