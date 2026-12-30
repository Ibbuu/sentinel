"""Risk assessment and legacy approval resumption.

New incidents receive a recommendation without an approval for a write.
Previously pending approvals may still resume so their decisions can be
recorded; the current graph blocks their execution.

**Idempotency across the interrupt.** LangGraph re-executes this node from
the top on resume, so every line before ``interrupt()`` runs twice. To avoid
duplicating the hypothesis/approval (and the LLM call), the node first looks
for an existing pending approval: on the resume pass it finds one and skips
straight to ``interrupt()`` (which now returns the decision instead of
pausing).
"""

import json
from typing import Any
from uuid import UUID

import yaml
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langgraph.types import interrupt
from pydantic import BaseModel, Field, ValidationError, model_validator

from sentinel.db.models import Approval
from sentinel.db.repository import tenant_scoped
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.graph.checks import VerificationCheck
from sentinel.graph.context import incident_focus, incident_namespace
from sentinel.graph.deps import ReadOnlyNodeDeps
from sentinel.graph.state import (
    ApprovalDecision,
    Hypothesis,
    IncidentState,
    ProposedAction,
)
from sentinel.llm_rate_limit import LLMRateLimiter


class RiskError(RuntimeError):
    """The LLM produced an unparseable or invalid risk assessment."""


class RiskAssessment(BaseModel):
    """Structured output the risk LLM must produce. The agent owns the incident
    like an SRE: if the root cause is fixable with the available tools it sets
    ``remediable`` and proposes the action; otherwise it sets ``remediable=False``
    and the ``recommendation`` is the deliverable. ``recommendation`` is always
    populated (ADR 0012)."""

    hypothesis: str
    confidence: float = Field(ge=0.0, le=1.0)
    remediable: bool
    recommendation: str
    already_resolved: bool = False
    action_type: str | None = None
    action_input: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""
    expected_impact: str = ""
    risk_score: float = Field(default=0.0, ge=0.0, le=1.0)
    rollback_plan: str = ""
    verification: list[VerificationCheck] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_safe_remediation_contract(self) -> "RiskAssessment":
        if not self.remediable:
            return self
        if not self.rollback_plan.strip():
            raise ValueError("remediable assessments require a rollback plan")
        if not self.verification:
            raise ValueError("remediable assessments require at least one verification check")
        if self.risk_score > 0.7:
            raise ValueError("high-risk assessments must set remediable=false")
        return self


def _strip_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[-1]
        if stripped.endswith("```"):
            stripped = stripped.rsplit("```", 1)[0]
    return stripped.strip()


def parse_risk_assessment(content: str) -> RiskAssessment:
    try:
        data = json.loads(_strip_fences(content))
    except json.JSONDecodeError as exc:
        raise RiskError(f"risk assessment was not valid JSON: {exc}") from exc
    try:
        return RiskAssessment.model_validate(data)
    except ValidationError as exc:
        raise RiskError(f"risk assessment failed validation: {exc}") from exc


#: How much of each evidence payload to show the model (keep the prompt bounded
#: while still carrying the concrete resource names/statuses/logs it must use).
_EVIDENCE_CHARS = 1500

#: action_input keys that name a concrete resource we can check against evidence.
#: Deliberately excludes ``resource`` (the full manifest passed to
#: resources_create_or_update): a spec fix intentionally MODIFIES the manifest
#: (e.g. a raised memory limit), so it will never appear verbatim in the evidence
#: — blob-matching it would reject every legitimate patch. That action is guarded
#: instead by tool grounding plus human approval (ADR 0012).
_TARGET_KEYS = ("pod_name", "pod", "deployment", "name")

#: The tools the pinned Kubernetes MCP server (ADR 0003) actually exposes. The
#: risk agent must name its remediation and verification from these real tools —
#: a weaker model otherwise invents kubectl-style names that no tool matches, so
#: the automation node reports "no write tool named …" and every verification
#: check fails (ADR 0012). ``_WRITE_TOOL_NAMES`` is the mutating subset (a real
#: remediation, not a read masquerading as one); the risk node holds no write
#: client, so the names are mirrored here rather than fetched.
_WRITE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "pods_delete",
        "pods_run",
        "pods_exec",
        "resources_create_or_update",
        "resources_delete",
        "resources_scale",
    }
)
_READ_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "events_list",
        "namespaces_list",
        "nodes_log",
        "nodes_stats_summary",
        "nodes_top",
        "pods_get",
        "pods_list",
        "pods_list_in_namespace",
        "pods_log",
        "pods_top",
        "projects_list",
        "resources_get",
        "resources_list",
    }
)


#: A concise, accurate catalog of the write tools (ADR 0003 server), so the agent
#: picks the operation a human SRE would use for the diagnosed root cause — not a
#: reflexive pod delete. Args are the tools' real parameters.
_WRITE_TOOL_CATALOG = (
    "- pods_delete {name, namespace} — delete a pod so its controller recreates "
    "it. Fixes a transiently stuck/hung pod. Does NOT fix a bad image, bad "
    "config, or too-small resource limits: the replacement fails the same way.\n"
    "- resources_scale {apiVersion, kind, name, namespace, scale} — change a "
    "workload's replica count (e.g. scale a Deployment back up from 0).\n"
    "- resources_create_or_update {resource} — Server-Side Apply a COMPLETE "
    "manifest. This fixes SPEC problems and can CREATE a missing resource. Use it "
    "to: raise a memory/cpu limit (OOMKilled), correct an image reference "
    "(ImagePullBackOff), fix/add a probe, set an env var, RAISE a ResourceQuota, "
    "create a missing ConfigMap, add an HorizontalPodAutoscaler or "
    "PodDisruptionBudget, or fix a Service. For an existing resource take its "
    "current manifest from the evidence's resources_get output and apply your "
    'single change. Pass action_input {"resource": "<the full manifest as a YAML '
    'or JSON STRING>"} — resource MUST be a string, not an object.\n'
    "- resources_delete {apiVersion, kind, name, namespace} — delete a resource, "
    "e.g. remove a NetworkPolicy that is wrongly blocking a service's traffic.\n"
    "An operator may have access (in this namespace) to pods, deployments, "
    "statefulsets, services, configmaps, secrets, persistentvolumeclaims, "
    "resourcequotas, networkpolicies, ingresses, horizontalpodautoscalers, and "
    "poddisruptionbudgets. Do not assume access to nodes or cluster-scoped resources. "
    "Never invent a value you do not have (a secret's contents, "
    "the correct image tag) — recommend instead.\n"
    "- pods_exec {command, container, name, namespace} / pods_run {image, name, "
    "namespace, port} — run a command in a pod / start a debug pod."
)


def _system_prompt(focus: str) -> str:
    read = ", ".join(sorted(_READ_TOOL_NAMES))
    return (
        "You are a senior Kubernetes SRE taking full ownership of an incident.\n"
        "Sentinel is currently recommendation-only: none of the actions you "
        "describe will be executed. Recommend that configuration and "
        "infrastructure changes go through the operator's GitOps/PR process.\n"
        f"The incident concerns: {focus}.\n"
        "Work in three steps.\n"
        "1) DIAGNOSE the root cause from the evidence ONLY. Use resource names "
        "that literally appear in the tool OUTPUTS — never invent or guess a "
        "name. Identify the precise failure (CrashLoopBackOff from a bad command, "
        "OOMKilled from too-small memory limits, ImagePullBackOff from a bad "
        "image, unschedulable/Pending, a missing config/secret, a failing probe, "
        "a scaled-to-zero workload, a transient hang, ...).\n"
        "2) DECIDE how a human SRE would resolve THIS root cause, using the write "
        "tools below. Choose the operation that actually fixes the cause — a pod "
        "delete only helps a transient hang; OOMKilled needs a higher memory "
        "limit (resources_create_or_update), a scaled-to-zero workload needs "
        "resources_scale, and so on.\n"
        f"Write tools available:\n{_WRITE_TOOL_CATALOG}\n"
        "Set remediable=true ONLY if the root cause is fixable with these tools "
        "using information present in the evidence (a limit you can read and "
        "raise, a replica count, a transiently-stuck pod). Then propose the "
        "SINGLE best next action (action_type from the tools above + action_input "
        "with its real args) and verification. action_type MUST be exactly one of "
        "the write tool names above.\n"
        "Set remediable=false when the fix needs information or access you do NOT "
        "have from the evidence — the correct image tag, an application code "
        "change, more cluster capacity, or a secret's value. Do NOT guess a "
        "destructive action. Set action_type to null, action_input {}, "
        "verification [].\n"
        "Never propose Node, Namespace, ClusterRole, PersistentVolume, "
        "StorageClass or other cluster-scoped mutations. Remediable=true "
        "requires a concrete rollback_plan and at least one verification check. "
        "If risk_score is above 0.7, set remediable=false and escalate.\n"
        "If the evidence shows the service is ALREADY healthy (its pods are "
        "Running and Ready with no failure) — the alert was transient and the "
        "incident is already resolved — set already_resolved=true and "
        "remediable=false, and do NOT propose a destructive action on a healthy "
        "pod. (Otherwise already_resolved=false.)\n"
        '3) ALWAYS write "recommendation": a concise, concrete, human-actionable '
        "description of what should be done to fully resolve the incident — the "
        "recommended approach — whether or not you also propose an automated "
        "action. If prior attempts are listed they FAILED; do not repeat them.\n"
        f"Verification (when remediable): each check.tool MUST be one of: {read}. "
        "Confirm THE SPECIFIC service recovered, not that the namespace has some "
        'running pod: use "pods_list_in_namespace" with args {"namespace": '
        '"<namespace>", "labelSelector": "app=<service short name>"} and assert '
        '{"path": "<one word, no dots>", "contains": "Running"}. A still-failing '
        "service (CrashLoopBackOff/ImagePullBackOff/OOMKilled) will not contain "
        "'Running' and the check correctly fails. The tools return a plain-text "
        "table, not JSON, so a single-word path matches the whole text.\n"
        'Produce a JSON object with fields: "hypothesis"(string), '
        '"confidence"(0..1), "remediable"(bool), "already_resolved"(bool), '
        '"recommendation"(string), '
        '"action_type"(string or null), "action_input"(object), "reason"(string), '
        '"expected_impact"(string), "risk_score"(0..1), "rollback_plan"(string), '
        '"verification"(list of {"tool":...,"args":{...},"assertion":{"path":<one '
        'word>,"contains":<value>}}). Return only the JSON object.'
    )


async def _evidence_texts(deps: ReadOnlyNodeDeps, incident_id: UUID) -> tuple[str, str]:
    """Returns ``(prompt_text, grounding_text)``. ``prompt_text`` is the full
    evidence (tool inputs + outputs) the model reasons over. ``grounding_text``
    is the tool **output** content only: grounding a proposed target against tool
    *inputs* would let the alert's own service name — echoed into every tool call
    the investigation makes — pass as if it were an observed resource, which is
    how a nonexistent 'ghostservice' slipped past the guard. We ground only
    against what the cluster actually returned. The graph state carries only
    pointers; the bodies are loaded from the DB here."""
    async with tenant_scoped(deps.session_factory, deps.tenant_id) as (session, repo):
        rows = await repo.list_evidence(incident_id)
    if not rows:
        return "(no evidence was collected)", ""
    prompt_blocks: list[str] = []
    ground_blocks: list[str] = []
    for row in rows:
        body = json.dumps(row.payload, default=str)
        prompt_blocks.append(f"### {row.tool_name}\n{body[:_EVIDENCE_CHARS]}")
        output = row.payload.get("output") if isinstance(row.payload, dict) else None
        if output is not None:
            ground_blocks.append(json.dumps(output, default=str))
    return "\n\n".join(prompt_blocks), "\n\n".join(ground_blocks)


def grounding_error(assessment: RiskAssessment, evidence_text: str) -> str | None:
    """Reject a proposal whose named target never appears in the evidence — the
    guard against hallucinated remediation targets. Returns an error string to
    re-prompt with, or None when the proposal is grounded."""
    for key in _TARGET_KEYS:
        value = assessment.action_input.get(key)
        if isinstance(value, str) and value and value not in evidence_text:
            return f"action_input.{key}={value!r} does not appear anywhere in the evidence"
    return None


def tool_grounding_error(assessment: RiskAssessment) -> str | None:
    """Reject a proposal that names a tool the cluster does not expose — the
    guard against invented ``action_type`` / verification tool names (ADR 0012).
    Only applies when the agent proposes an action (``remediable``); a
    recommend-only assessment names no tools. Returns an error string to re-prompt
    with, or None when every named tool is real."""
    if not assessment.remediable:
        return None
    if not assessment.action_type:
        return (
            "remediable is true but action_type is missing; give a real write tool "
            "name, or set remediable=false with a recommendation"
        )
    if assessment.action_type not in _WRITE_TOOL_NAMES:
        return (
            f"action_type {assessment.action_type!r} is not a real remediation tool; "
            f"choose exactly one of {sorted(_WRITE_TOOL_NAMES)}"
        )
    for check in assessment.verification:
        if check.tool not in _READ_TOOL_NAMES:
            return (
                f"verification tool {check.tool!r} does not exist; choose exactly one "
                f"of {sorted(_READ_TOOL_NAMES)}"
            )
    return None


_CLUSTER_SCOPED_KINDS = frozenset(
    {
        "node",
        "namespace",
        "persistentvolume",
        "clusterrole",
        "clusterrolebinding",
        "customresourcedefinition",
        "storageclass",
        "ingressclass",
        "mutatingwebhookconfiguration",
        "validatingwebhookconfiguration",
    }
)


def blast_radius_error(
    assessment: RiskAssessment,
    incident_namespace: str | None,
) -> str | None:
    """Reject cluster-scoped or cross-namespace remediations structurally."""
    if not assessment.remediable:
        return None
    action_input = assessment.action_input
    namespace = action_input.get("namespace")
    if incident_namespace is not None:
        if namespace is not None and namespace != incident_namespace:
            return (
                f"action namespace {namespace!r} differs from incident namespace "
                f"{incident_namespace!r}"
            )
        if (
            assessment.action_type in _WRITE_TOOL_NAMES
            and namespace is None
            and assessment.action_type != "resources_create_or_update"
        ):
            return "namespace-scoped remediation requires action_input.namespace"
    if assessment.action_type == "resources_create_or_update":
        resource = action_input.get("resource")
        if not isinstance(resource, str) or not resource.strip():
            return "resources_create_or_update requires a full manifest string"
        try:
            parsed = json.loads(resource)
            if not isinstance(parsed, dict):
                parsed = yaml.safe_load(resource)
        except json.JSONDecodeError:
            try:
                parsed = yaml.safe_load(resource)
            except yaml.YAMLError:
                return "resources_create_or_update resource is not valid JSON or YAML"
        if not isinstance(parsed, dict):
            return "resources_create_or_update resource must describe one manifest"
        kind = str(parsed.get("kind", "")).strip().lower()
        if kind in _CLUSTER_SCOPED_KINDS:
            return f"cluster-scoped kind {kind!r} is outside the safe action boundary"
        metadata = parsed.get("metadata")
        manifest_namespace = metadata.get("namespace") if isinstance(metadata, dict) else None
        if incident_namespace is not None and manifest_namespace != incident_namespace:
            return "resource manifest namespace differs from incident namespace"
    return None


async def assess_risk(
    chat_model: BaseChatModel,
    focus: str,
    evidence_text: str,
    grounding_text: str | None = None,
    attempts_note: str = "",
    rate_limiter: LLMRateLimiter | None = None,
    incident_namespace: str | None = None,
) -> RiskAssessment:
    """The risk reasoning in isolation: diagnose, then either propose a grounded
    remediation or recommend a human fix, re-prompting if the output is
    unparseable, targets a resource not present in the evidence, or names a tool
    the cluster does not expose. ``grounding_text`` is what the target is checked
    against (tool outputs only); it defaults to ``evidence_text`` for the eval.
    ``attempts_note`` lists prior failed remediations so the loop tries something
    new. Decoupled from the DB so the eval harness can drive it (ADR 0012)."""
    ground = grounding_text if grounding_text is not None else evidence_text
    human = f"Evidence:\n{evidence_text}\n\n"
    if attempts_note:
        human += f"{attempts_note}\n\n"
    human += "Diagnose the root cause, then either propose a grounded remediation or recommend a human fix."
    messages: list[BaseMessage] = [
        SystemMessage(_system_prompt(focus)),
        HumanMessage(human),
    ]
    last_error: str | None = None
    for _attempt in range(3):
        response = (
            await rate_limiter.invoke(chat_model, messages)
            if rate_limiter is not None
            else await chat_model.ainvoke(messages)
        )
        content = response.content if isinstance(response.content, str) else str(response.content)
        try:
            assessment = parse_risk_assessment(content)
        except RiskError as exc:
            last_error = str(exc)
        else:
            last_error = (
                grounding_error(assessment, ground)
                or tool_grounding_error(assessment)
                or blast_radius_error(assessment, incident_namespace)
            )
            if last_error is None:
                return assessment
        messages = [
            *messages,
            response,
            HumanMessage(
                f"Rejected: {last_error}. Return a corrected JSON object that fixes "
                "exactly this problem — target only a resource present in the "
                "evidence above, and name only real tools."
            ),
        ]
    raise RiskError(f"risk assessment not grounded after retries: {last_error}")


async def _prior_attempts_note(deps: ReadOnlyNodeDeps, incident_id: UUID) -> str:
    """Summarise remediations already tried on this incident so the loop proposes
    something new rather than repeating a failed action (ADR 0012)."""
    async with tenant_scoped(deps.session_factory, deps.tenant_id) as (session, repo):
        rows = await repo.list_remediations(incident_id)
    if not rows:
        return ""
    lines = [
        f"- {r.action_type} {json.dumps(r.action_input, default=str)} -> {r.status}" for r in rows
    ]
    return (
        "Prior remediation attempts on this incident (they did NOT resolve it — "
        "propose a DIFFERENT action, or set remediable=false with a recommendation):\n"
        + "\n".join(lines)
    )


async def _assess(deps: ReadOnlyNodeDeps, state: IncidentState) -> RiskAssessment:
    """Load the real evidence for the incident, then run the risk reasoning.
    Grounding checks the proposed target against tool outputs only (ADR 0012)."""
    focus = incident_focus(state["trigger"])
    prompt_text, grounding_text = await _evidence_texts(deps, state["incident_id"])
    attempts_note = await _prior_attempts_note(deps, state["incident_id"])
    return await assess_risk(
        deps.model_for("risk"),
        focus,
        prompt_text,
        grounding_text,
        attempts_note,
        deps.llm_rate_limiter,
        incident_namespace(state["trigger"]),
    )


def _interrupt_payload(approval: Approval) -> dict[str, str]:
    """A lightweight reference (design §4.4): the approval id plus a one-line
    summary. The API reads the full row from the DB by ``approval_id`` — the
    interrupt payload deliberately does not duplicate it."""
    action = approval.proposed_action.get("action_type", "remediation")
    return {"approval_id": str(approval.id), "summary": f"{action}: {approval.reason}"}


async def risk(state: IncidentState, deps: ReadOnlyNodeDeps) -> dict[str, Any]:
    incident_id = state["incident_id"]
    correlation_id = state["correlation_id"]
    recommendation: str | None = None

    async with tenant_scoped(deps.session_factory, deps.tenant_id) as (session, repo):
        existing = await repo.pending_approval(incident_id)

        if existing is None:
            # New incidents produce a recommendation, not an approval to write.
            assessment = await _assess(deps, state)
            supporting = [e.evidence_id for e in state.get("evidence", [])]
            hypothesis_row = await repo.add_hypothesis(
                incident_id=incident_id,
                description=assessment.hypothesis,
                confidence=assessment.confidence,
                supporting_evidence=supporting,
            )
            await emit(
                session,
                build_event(
                    EventType.HYPOTHESIS_GENERATED,
                    tenant_id=deps.tenant_id,
                    correlation_id=correlation_id,
                    aggregate_type="hypothesis",
                    aggregate_id=hypothesis_row.id,
                    payload={
                        "hypothesis_id": str(hypothesis_row.id),
                        "incident_id": str(incident_id),
                        "confidence": assessment.confidence,
                    },
                    actor="risk-agent",
                ),
                deps.registry,
            )
            recommendation = assessment.recommendation
            if assessment.already_resolved:
                recommendation += (
                    "\n\nThe model reported the service healthy, but recovery was not "
                    "independently verified. A human must review before closing."
                )

            return {
                "hypothesis": Hypothesis(
                    hypothesis_id=hypothesis_row.id,
                    description=assessment.hypothesis,
                    confidence=assessment.confidence,
                ),
                "recommendation": recommendation,
                "resolved": False,
                "proposed_action": None,
                "approval": None,
            }
        else:
            approval = existing
            # Resume pass: recover the recommendation stored with the action.
            stored = existing.proposed_action if isinstance(existing.proposed_action, dict) else {}
            recommendation = stored.get("recommendation")

        payload = _interrupt_payload(approval)
        approval_id: UUID = approval.id

    # Pause for the human. First pass: raises to suspend the graph (the writes
    # above are already committed). Resume pass: returns the decision.
    decision_raw = interrupt(payload)
    decision = decision_raw if isinstance(decision_raw, dict) else {"decision": str(decision_raw)}
    verdict = str(decision.get("decision", "rejected"))
    decided_by = str(decision.get("decided_by", "operator"))
    notes = decision.get("notes")

    async with tenant_scoped(deps.session_factory, deps.tenant_id) as (session, repo):
        await repo.decide_approval(
            approval_id=approval_id, decision=verdict, decided_by=decided_by, notes=notes
        )
        approval_row = await repo.get_approval(approval_id)
        assert approval_row is not None
        proposed_action = ProposedAction.model_validate(approval_row.proposed_action)
        hyp_row = await repo.latest_hypothesis(incident_id)
        event_type = (
            EventType.APPROVAL_GRANTED if verdict == "approved" else EventType.APPROVAL_REJECTED
        )
        event_payload: dict[str, Any] = {
            "approval_id": str(approval_id),
            "incident_id": str(incident_id),
            "decided_by": decided_by,
        }
        if event_type is EventType.APPROVAL_REJECTED:
            event_payload["notes"] = notes
        await emit(
            session,
            build_event(
                event_type,
                tenant_id=deps.tenant_id,
                correlation_id=correlation_id,
                aggregate_type="approval",
                aggregate_id=approval_id,
                payload=event_payload,
                actor=decided_by,
            ),
            deps.registry,
        )

    hypothesis = (
        Hypothesis(
            hypothesis_id=hyp_row.id,
            description=hyp_row.description,
            confidence=float(hyp_row.confidence),
        )
        if hyp_row is not None
        else None
    )
    return {
        "hypothesis": hypothesis,
        "proposed_action": proposed_action,
        "recommendation": recommendation,
        "approval": ApprovalDecision(
            approval_id=approval_id,
            decision="approved" if verdict == "approved" else "rejected",
            decided_by=decided_by,
            notes=notes,
        ),
    }
