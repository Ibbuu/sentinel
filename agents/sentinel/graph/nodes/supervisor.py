"""Supervisor node — deterministic routing only (design §4.1).

In Phase 1 the Supervisor calls no LLM, writes no row, and (because it writes
no row) emits no event. It is visited twice: first it routes the fresh
incident to the Planner; second, after the Kubernetes agent has gathered
evidence, it proceeds toward remediation. The "gather more evidence" loop is
a Phase 2 concern — here the second visit always moves on.
"""

from sentinel.graph.state import IncidentState


async def supervisor(state: IncidentState) -> dict[str, object]:
    """No-op: routing is done by the conditional edge, not by mutating state."""
    return {}


def route_after_supervisor(state: IncidentState) -> str:
    """First visit (no evidence yet) → the planner. Second visit (evidence
    collected) → ``"proceed"``, which each builder maps to its own next hop:
    END in the chunk-3 investigation subgraph, the risk node in the full
    graph."""
    if not state.get("evidence"):
        return "planner"
    return "proceed"
