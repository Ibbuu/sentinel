"""Unit tests for the Kubernetes node's pure helpers."""

from uuid import uuid4

from langchain_core.messages import ToolMessage

from sentinel.graph.nodes.kubernetes import _brief, _content_of
from sentinel.graph.state import Plan, TriggerRef


def test_content_of_extracts_tool_message_content() -> None:
    tm = ToolMessage(content="pod is crashlooping", tool_call_id="c1")
    assert _content_of(tm) == "pod is crashlooping"


def test_content_of_passes_scalars_through() -> None:
    assert _content_of("hello") == "hello"
    assert _content_of(None) is None
    assert _content_of(42) == 42


def test_content_of_stringifies_complex_values() -> None:
    assert _content_of({"a": 1}) == "{'a': 1}"


def test_brief_includes_trigger_and_plan_steps() -> None:
    state = {  # type: ignore[typeddict-item]
        "trigger": TriggerRef(kind="alert", payload={"alertname": "PodDown"}),
        "plan": Plan(plan_id=uuid4(), steps=["get_pod_status: check the pod"]),
    }
    brief = _brief(state)
    assert "PodDown" in brief
    assert "get_pod_status" in brief
