"""Assembles the LangGraph state graph.

Two builders share the same nodes:

* :func:`build_investigation_graph` — the chunk-3 investigation subgraph
  (``START → supervisor → planner → kubernetes → supervisor → END``), compiled
  without a checkpointer so the subchain is testable in isolation.
* :func:`build_incident_graph` — the incident graph, now recommendation-only.
  Legacy approval and verification nodes remain so older checkpoints can be
  resumed without executing their approved writes (ADR 0026).

The Supervisor is visited twice (§3.2): first it routes to the Planner; then,
once the Kubernetes agent has gathered evidence, ``route_after_supervisor``
returns ``"proceed"``, which each builder maps to its own next hop.

The full builder takes :class:`WriteNodeDeps`. The read-only nodes' function
signatures type their ``deps`` parameter as :class:`ReadOnlyNodeDeps`, so even
though the concrete object carries the write client, those nodes cannot reach
it — the type is the boundary (ADR 0003).
"""

from functools import partial
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from sentinel.graph.deps import ReadOnlyNodeDeps, WriteNodeDeps
from sentinel.graph.nodes.automation import recommendation_only_automation
from sentinel.graph.nodes.kubernetes import kubernetes
from sentinel.graph.nodes.planner import planner
from sentinel.graph.nodes.rca_sink import rca_sink
from sentinel.graph.nodes.risk import risk
from sentinel.graph.nodes.supervisor import route_after_supervisor, supervisor
from sentinel.graph.nodes.verification import verification
from sentinel.graph.state import ApprovalDecision, IncidentState


def build_investigation_graph(
    deps: ReadOnlyNodeDeps,
) -> CompiledStateGraph[IncidentState, Any, Any, Any]:
    """Compile the chunk-3 investigation subgraph (no checkpointer)."""
    graph = StateGraph(IncidentState)

    graph.add_node("supervisor", supervisor)
    graph.add_node("planner", partial(planner, deps=deps))
    graph.add_node("kubernetes", partial(kubernetes, deps=deps))

    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges(
        "supervisor", route_after_supervisor, {"planner": "planner", "proceed": END}
    )
    graph.add_edge("planner", "kubernetes")
    graph.add_edge("kubernetes", "supervisor")

    return graph.compile()


#: How many remediation attempts the agent may make before it must escalate the
#: incident to a human with its recommendation (ADR 0012).
_MAX_REMEDIATION_ATTEMPTS = 3


def route_after_risk(state: IncidentState) -> str:
    """Route old approved checkpoints to the blocked automation node."""
    approval: ApprovalDecision | None = state.get("approval")
    if approval is not None and approval.decision == "approved":
        return "automation"
    return "rca_sink"


def route_after_verification(state: IncidentState) -> str:
    """Recovery confirmed → finish. Otherwise loop back to re-investigate and let
    the risk agent try a different remediation — until the attempt cap, then
    escalate at the sink (ADR 0012)."""
    verification = state.get("verification_result")
    if verification is not None and verification.outcome == "succeeded":
        return "done"
    if state.get("remediation_attempts", 0) >= _MAX_REMEDIATION_ATTEMPTS:
        return "done"
    return "retry"


def route_after_automation(state: IncidentState) -> str:
    if state.get("remediation_policy_blocked"):
        return "escalate"
    result = state.get("remediation_result")
    if result is None or result.status in {"unknown", "executing", "blocked"}:
        return "escalate"
    return "verify"


def build_incident_graph(
    deps: WriteNodeDeps,
    checkpointer: BaseCheckpointSaver[Any],
) -> CompiledStateGraph[IncidentState, Any, Any, Any]:
    """Compile the full Phase 1 incident graph, compiled with ``checkpointer``
    (required — ``interrupt()`` needs it to pause and resume)."""
    graph = StateGraph(IncidentState)

    graph.add_node("supervisor", supervisor)
    graph.add_node("planner", partial(planner, deps=deps))
    graph.add_node("kubernetes", partial(kubernetes, deps=deps))
    graph.add_node("risk", partial(risk, deps=deps))
    graph.add_node("automation", partial(recommendation_only_automation, deps=deps))
    graph.add_node("verification", partial(verification, deps=deps))
    graph.add_node("rca_sink", partial(rca_sink, deps=deps))

    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges(
        "supervisor", route_after_supervisor, {"planner": "planner", "proceed": "risk"}
    )
    graph.add_edge("planner", "kubernetes")
    graph.add_edge("kubernetes", "supervisor")
    graph.add_conditional_edges(
        "risk", route_after_risk, {"automation": "automation", "rca_sink": "rca_sink"}
    )
    graph.add_conditional_edges(
        "automation", route_after_automation, {"verify": "verification", "escalate": "rca_sink"}
    )
    # verification loops back to re-investigate (kubernetes) for another
    # remediation attempt, or finishes at the RCA sink (ADR 0012).
    graph.add_conditional_edges(
        "verification", route_after_verification, {"retry": "kubernetes", "done": "rca_sink"}
    )
    graph.add_edge("rca_sink", END)

    return graph.compile(checkpointer=checkpointer)
