"""Unit tests for the planner's plan parsing/validation and retry."""

from typing import Any

import pytest
from langchain_core.messages import AIMessage

from sentinel.graph.nodes.planner import (
    MAX_STEPS,
    PlannerError,
    generate_plan,
    parse_and_validate_plan,
)

TOOLS = ["get_pod_status", "get_events", "get_logs"]


def test_valid_plan_parses() -> None:
    content = (
        '[{"tool":"get_pod_status","rationale":"check"},{"tool":"get_events","rationale":"why"}]'
    )
    steps = parse_and_validate_plan(content, TOOLS)
    assert [s["tool"] for s in steps] == ["get_pod_status", "get_events"]


def test_strips_code_fences() -> None:
    content = '```json\n[{"tool":"get_logs","rationale":"tail logs"}]\n```'
    assert parse_and_validate_plan(content, TOOLS)[0]["tool"] == "get_logs"


def test_rejects_too_many_steps() -> None:
    one = '{"tool":"get_pod_status","rationale":"x"}'
    content = "[" + ",".join([one] * (MAX_STEPS + 1)) + "]"
    with pytest.raises(PlannerError):
        parse_and_validate_plan(content, TOOLS)


def test_rejects_vague_step_naming_unknown_tool() -> None:
    with pytest.raises(PlannerError):
        parse_and_validate_plan('[{"tool":"look_around","rationale":"vague"}]', TOOLS)


def test_rejects_non_json() -> None:
    with pytest.raises(PlannerError):
        parse_and_validate_plan("look at the pods", TOOLS)


def test_rejects_empty_array() -> None:
    with pytest.raises(PlannerError):
        parse_and_validate_plan("[]", TOOLS)


class _FakeContentModel:
    """Minimal model: returns preset content strings from ainvoke."""

    def __init__(self, contents: list[str]) -> None:
        self._contents = contents
        self._i = 0

    async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessage:
        content = self._contents[self._i]
        self._i += 1
        return AIMessage(content=content)


async def test_generate_plan_reprompts_once_then_succeeds() -> None:
    model = _FakeContentModel(["not json at all", '[{"tool":"get_logs","rationale":"x"}]'])
    steps = await generate_plan(model, "alert: pod down", TOOLS)  # type: ignore[arg-type]
    assert steps[0]["tool"] == "get_logs"


async def test_generate_plan_raises_after_one_retry() -> None:
    model = _FakeContentModel(["nope", "still nope"])
    with pytest.raises(PlannerError):
        await generate_plan(model, "alert", TOOLS)  # type: ignore[arg-type]
