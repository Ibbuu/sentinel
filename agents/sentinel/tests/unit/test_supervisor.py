"""Unit tests for the supervisor node's routing."""

from uuid import uuid4

from langgraph.graph import END

from sentinel.graph.nodes.supervisor import route_after_supervisor
from sentinel.graph.state import EvidenceRef


def test_routes_to_planner_on_first_visit() -> None:
    # No evidence yet → go investigate.
    assert route_after_supervisor({"evidence": []}) == "planner"  # type: ignore[typeddict-item]


def test_routes_to_end_once_evidence_gathered() -> None:
    evidence = [EvidenceRef(evidence_id=uuid4(), source="kubernetes", tool_name="get_pod_status")]
    assert route_after_supervisor({"evidence": evidence}) == END  # type: ignore[typeddict-item]
