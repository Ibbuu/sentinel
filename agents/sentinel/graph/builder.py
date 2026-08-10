"""Assembles the LangGraph state graph.

Two builders share the same nodes:

* :func:`build_investigation_graph` — the chunk-3 investigation subgraph
  (``START → supervisor → planner → kubernetes → supervisor → END``), compiled
  without a checkpointer so the subchain is testable in isolation.
* :func:`build_incident_graph` — the full Phase 1 graph, adding the
  risk → automation → verification → RCA-sink chain and compiling with a
  checkpointer (``AsyncPostgresSaver`` in production) so ``interrupt()`` can
  pause and resume (design §3.2, §3.3).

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
from sentinel.graph.nodes.automation import automation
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


def route_after_risk(state: IncidentState) -> str:
    """Approved → execute the remediation; rejected → straight to the RCA
    sink (design §3.2 rejection path)."""
    approval: ApprovalDecision | None = state.get("approval")
    if approval is not None and approval.decision == "approved":
        return "automation"
    return "rca_sink"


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
    graph.add_node("automation", partial(automation, deps=deps))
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
    graph.add_edge("automation", "verification")
    graph.add_edge("verification", "rca_sink")
    graph.add_edge("rca_sink", END)

    return graph.compile(checkpointer=checkpointer)
