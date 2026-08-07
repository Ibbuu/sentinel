"""Assembles the LangGraph state graph.

Chunk 3 ships the **investigation subgraph** only:

    START → supervisor → planner → kubernetes → supervisor → END

The Supervisor is visited twice (design §3.2): first it routes to the
Planner, then — after the Kubernetes agent gathers evidence — it ends this
subgraph. Chunk 4 replaces that second-visit END with the risk → automation →
verification → RCA chain, and compiles with the AsyncPostgresSaver
checkpointer. Here we compile without a checkpointer so the subchain is
runnable and testable in isolation.
"""

from functools import partial
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from sentinel.graph.deps import ReadOnlyNodeDeps
from sentinel.graph.nodes.kubernetes import kubernetes
from sentinel.graph.nodes.planner import planner
from sentinel.graph.nodes.supervisor import route_after_supervisor, supervisor
from sentinel.graph.state import IncidentState


def build_investigation_graph(
    deps: ReadOnlyNodeDeps,
) -> CompiledStateGraph[IncidentState, Any, Any, Any]:
    """Compile the START→supervisor→planner→kubernetes→supervisor→END
    subgraph, binding the planner and kubernetes nodes to their deps."""
    graph = StateGraph(IncidentState)

    graph.add_node("supervisor", supervisor)
    graph.add_node("planner", partial(planner, deps=deps))
    graph.add_node("kubernetes", partial(kubernetes, deps=deps))

    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges(
        "supervisor", route_after_supervisor, {"planner": "planner", END: END}
    )
    graph.add_edge("planner", "kubernetes")
    graph.add_edge("kubernetes", "supervisor")

    return graph.compile()
