"""Planner node (design §4.2).

Uses the LLM to produce an investigation plan: at most 3 steps, each naming
one MCP tool the Kubernetes agent will call. Vague steps (that name no known
tool) are rejected; the node re-prompts once, then errors. On success it
writes a ``plans`` row and emits ``PlanGenerated`` in the same transaction.
"""

import json
from collections.abc import Sequence
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

from sentinel.db.repository import tenant_scoped
from sentinel.events.catalog import EventType, build_event
from sentinel.events.outbox import emit
from sentinel.graph.context import incident_focus
from sentinel.graph.deps import ReadOnlyNodeDeps
from sentinel.graph.state import IncidentState, Plan
from sentinel.llm_rate_limit import LLMRateLimiter

MAX_STEPS = 3


class PlannerError(RuntimeError):
    """The LLM failed to produce a valid plan after the allowed retry."""


def _system_prompt(tool_names: Sequence[str]) -> str:
    return (
        "You are the planner for a Kubernetes incident investigation. Produce a "
        "JSON array of at most 3 investigation steps that focus on the specific "
        "resource the incident is about — inspect that exact pod and its "
        "namespace (its status, events, and logs) rather than cluster-wide "
        "surveys. Each step is an object "
        '{"tool": <one of the tools below>, "rationale": <short why>}. '
        "Every step MUST name exactly one of these tools:\n"
        + ", ".join(tool_names)
        + "\nReturn only the JSON array, nothing else."
    )


def _strip_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[-1]
        if stripped.endswith("```"):
            stripped = stripped.rsplit("```", 1)[0]
    return stripped.strip()


def parse_and_validate_plan(content: str, tool_names: Sequence[str]) -> list[dict[str, str]]:
    """Parse the LLM's response into validated steps, or raise PlannerError."""
    try:
        data = json.loads(_strip_fences(content))
    except json.JSONDecodeError as exc:
        raise PlannerError(f"plan was not valid JSON: {exc}") from exc

    if not isinstance(data, list) or not data:
        raise PlannerError("plan must be a non-empty JSON array of steps")
    if len(data) > MAX_STEPS:
        raise PlannerError(f"plan may have at most {MAX_STEPS} steps, got {len(data)}")

    known = set(tool_names)
    steps: list[dict[str, str]] = []
    for item in data:
        if not isinstance(item, dict) or "tool" not in item:
            raise PlannerError("each step must be an object naming a 'tool'")
        tool = item["tool"]
        if tool not in known:
            raise PlannerError(f"step names unknown tool {tool!r}; valid tools: {sorted(known)}")
        steps.append({"tool": str(tool), "rationale": str(item.get("rationale", ""))})
    return steps


async def generate_plan(
    chat_model: BaseChatModel,
    trigger_summary: str,
    tool_names: Sequence[str],
    rate_limiter: LLMRateLimiter | None = None,
) -> list[dict[str, str]]:
    """Prompt the model for a plan, re-prompting once on a validation error."""
    messages: list[BaseMessage] = [
        SystemMessage(_system_prompt(tool_names)),
        HumanMessage(
            f"The incident concerns: {trigger_summary}. "
            "Plan the investigation of that specific resource."
        ),
    ]
    last_error: PlannerError | None = None
    for _attempt in range(2):
        response = (
            await rate_limiter.invoke(chat_model, messages)
            if rate_limiter is not None
            else await chat_model.ainvoke(messages)
        )
        content = response.content if isinstance(response.content, str) else str(response.content)
        try:
            return parse_and_validate_plan(content, tool_names)
        except PlannerError as exc:
            last_error = exc
            messages = [
                *messages,
                response,
                HumanMessage(f"That plan was invalid: {exc}. Return a corrected JSON array."),
            ]
    raise PlannerError(f"planner failed after retry: {last_error}")


async def planner(state: IncidentState, deps: ReadOnlyNodeDeps) -> dict[str, Any]:
    tools = await deps.k8s_readonly.get_tools()
    tool_names = [t.name for t in tools]

    trigger = state["trigger"]
    steps = await generate_plan(
        deps.model_for("planner"), incident_focus(trigger), tool_names, deps.llm_rate_limiter
    )

    incident_id = state["incident_id"]
    async with tenant_scoped(deps.session_factory, deps.tenant_id) as (session, repo):
        plan_row = await repo.add_plan(incident_id=incident_id, steps={"steps": steps})
        plan_id = plan_row.id
        event = build_event(
            EventType.PLAN_GENERATED,
            tenant_id=deps.tenant_id,
            correlation_id=state["correlation_id"],
            aggregate_type="plan",
            aggregate_id=plan_id,
            payload={
                "plan_id": str(plan_id),
                "incident_id": str(incident_id),
                "step_count": len(steps),
            },
            actor="planner-agent",
        )
        await emit(session, event, deps.registry)

    return {"plan": Plan(plan_id=plan_id, steps=[f"{s['tool']}: {s['rationale']}" for s in steps])}
