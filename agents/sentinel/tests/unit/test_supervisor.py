"""Unit tests for the supervisor node's routing."""

from uuid import uuid4

from sentinel.graph.nodes.supervisor import route_after_supervisor
from sentinel.graph.state import EvidenceRef


def test_routes_to_planner_on_first_visit() -> None:
    # No evidence yet → go investigate.
    assert route_after_supervisor({"evidence": []}) == "planner"  # type: ignore[typeddict-item]


def test_routes_to_proceed_once_evidence_gathered() -> None:
    # Evidence present → "proceed"; the builder maps that to END (chunk-3
    # subgraph) or the risk node (full graph).
    evidence = [EvidenceRef(evidence_id=uuid4(), source="kubernetes", tool_name="get_pod_status")]
    assert route_after_supervisor({"evidence": evidence}) == "proceed"  # type: ignore[typeddict-item]
