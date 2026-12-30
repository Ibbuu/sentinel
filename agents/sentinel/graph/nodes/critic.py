"""Independent post-risk critique before an incident reaches a human or automation."""

import json
from typing import Any, Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field, ValidationError

from sentinel.db.repository import tenant_scoped
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.graph.deps import ReadOnlyNodeDeps
from sentinel.graph.state import (
    CriticReview,
    IncidentState,
)


class CriticError(RuntimeError):
    """The critic did not return a valid review."""


class CriticAssessment(BaseModel):
    verdict: Literal["accept", "revise", "escalate"]
    issues: list[str] = Field(default_factory=list, max_length=20)
    revised_hypothesis: str | None = Field(default=None, max_length=4000)
    revised_recommendation: str | None = Field(default=None, max_length=10000)
    revised_action_input: dict[str, Any] = Field(default_factory=dict)


def parse_critic_assessment(content: str) -> CriticAssessment:
    text = content.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CriticError("critic response was not valid JSON") from exc
    try:
        return CriticAssessment.model_validate(data)
    except ValidationError as exc:
        raise CriticError("critic response failed validation") from exc


def _bounded_evidence(payload: dict[str, object], limit: int = 1500) -> str:
    text = json.dumps(payload, default=str, sort_keys=True)
    return text[:limit]


async def _review(
    deps: ReadOnlyNodeDeps,
    incident_id: Any,
    hypothesis: str,
    recommendation: str,
    action_type: str | None,
    action_input: dict[str, Any],
) -> CriticAssessment:
    async with tenant_scoped(deps.session_factory, deps.tenant_id) as (_, repo):
        evidence_rows = await repo.list_evidence(incident_id)

    evidence = "\n".join(
        f"{row.tool_name}: {_bounded_evidence(row.payload)}" for row in evidence_rows
    )
    draft = {
        "hypothesis": hypothesis,
        "recommendation": recommendation,
        "action_type": action_type,
        "action_input": action_input,
    }
    messages = [
        SystemMessage(
            "You are an independent Kubernetes incident-review critic. "
            "Critique the draft only against the evidence. "
            "Do not claim recovery. Reject unsupported root causes, hallucinated "
            "resources, destructive cluster changes, invented tools, missing rollback "
            "or verification, and recommendations that cannot be tied to evidence. "
            "Return compact JSON with exactly: verdict (accept, revise, or escalate), "
            "issues, revised_hypothesis, revised_recommendation, and "
            "revised_action_input. For accept/escalate, revisions may be null. "
            "Never include secrets or raw prompt/response text."
        ),
        HumanMessage(
            f"Evidence:\n{evidence or 'No evidence recorded.'}\n\n"
            f"Draft:\n{json.dumps(draft, default=str, sort_keys=True)}"
        ),
    ]
    last_error: str | None = None
    for _attempt in range(3):
        response = (
            await deps.llm_rate_limiter.invoke(deps.model_for("critic"), messages)
            if deps.llm_rate_limiter is not None
            else await deps.model_for("critic").ainvoke(messages)
        )
        content = response.content if isinstance(response.content, str) else str(response.content)
        try:
            assessment = parse_critic_assessment(content)
        except CriticError as exc:
            last_error = str(exc)
        else:
            evidence_text = evidence.lower()
            if assessment.verdict == "revise":
                revised = (
                    assessment.revised_hypothesis,
                    assessment.revised_recommendation,
                )
                if not all(isinstance(value, str) and value.strip() for value in revised):
                    last_error = "revise requires revised hypothesis and recommendation"
                else:
                    for _key, value in assessment.revised_action_input.items():
                        if isinstance(value, str) and value and value.lower() not in evidence_text:
                            last_error = f"revised action target {value!r} is not in evidence"
                            break
                    else:
                        return assessment
            else:
                return assessment
        messages = [
            *messages,
            response,
            HumanMessage(
                f"Rejected: {last_error}. Return corrected JSON using only evidence-backed "
                "resources and a conservative verdict."
            ),
        ]
    raise CriticError(f"critic review failed after retries: {last_error}")


async def critic(state: IncidentState, deps: ReadOnlyNodeDeps) -> dict[str, Any]:
    hypothesis = state.get("hypothesis")
    proposed = state.get("proposed_action")
    draft_hypothesis = hypothesis.description if hypothesis is not None else "Unresolved"
    draft_recommendation = state.get("recommendation") or "Escalate for human review."
    draft_action_type = proposed.action_type if proposed is not None else None
    draft_action_input = proposed.action_input if proposed is not None else {}

    try:
        assessment = await _review(
            deps,
            state["incident_id"],
            draft_hypothesis,
            draft_recommendation,
            draft_action_type,
            draft_action_input,
        )
    except Exception as exc:  # noqa: BLE001 — critic failure fails closed
        assessment = CriticAssessment(
            verdict="escalate",
            issues=[f"critic review unavailable: {type(exc).__name__}"],
        )

    final_hypothesis = draft_hypothesis
    final_recommendation = draft_recommendation
    if assessment.verdict == "revise":
        final_hypothesis = assessment.revised_hypothesis or final_hypothesis
        final_recommendation = assessment.revised_recommendation or final_recommendation

    if assessment.verdict == "escalate":
        final_recommendation = (
            f"{final_recommendation}\n\nThe independent critic escalated this incident "
            "for additional human review."
        )

    if hypothesis is not None:
        from sentinel.graph.state import Hypothesis

        final_hypothesis_model = Hypothesis(
            hypothesis_id=hypothesis.hypothesis_id,
            description=final_hypothesis,
            confidence=hypothesis.confidence,
        )
    else:
        final_hypothesis_model = None

    final_proposed = proposed
    if assessment.verdict == "revise" and proposed is not None:
        from sentinel.graph.state import ProposedAction

        final_proposed = ProposedAction(
            action_type=proposed.action_type,
            action_input=assessment.revised_action_input or proposed.action_input,
            recommendation=final_recommendation,
        )

    async with tenant_scoped(deps.session_factory, deps.tenant_id) as (session, repo):
        event = build_event(
            EventType.CRITIC_REVIEWED,
            tenant_id=deps.tenant_id,
            correlation_id=state["correlation_id"],
            aggregate_type="incident",
            aggregate_id=state["incident_id"],
            payload={
                "incident_id": str(state["incident_id"]),
                "verdict": assessment.verdict,
                "issue_count": len(assessment.issues),
            },
            actor="critic-agent",
        )
        await emit(session, event, deps.registry)

    return {
        "hypothesis": final_hypothesis_model,
        "recommendation": final_recommendation,
        "proposed_action": final_proposed,
        "critic": CriticReview(
            verdict=assessment.verdict,
            issues=assessment.issues,
        ),
    }
