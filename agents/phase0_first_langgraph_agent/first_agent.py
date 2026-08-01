"""
Phase 0, exercise 2 — the exact same problem as raw_agent.py, rebuilt as an
explicit LangGraph state graph.

Compare this file to ../phase0_raw_tool_calling/raw_agent.py side by side.
Same two mock tools, same question, same model. What's different is *how
the loop is expressed*:

  raw_agent.py     : a while-loop you write and control by hand
  first_agent.py   : a graph with two nodes and one conditional edge

What you get for free by moving to the graph, which is the actual point of
this exercise:
  - a checkpointer (MemorySaver here; Postgres in later phases) that
    persists state between steps, so the agent can pause and resume
  - a `thread_id` per run, so you can have many incidents in flight at once
    without hand-rolling session management
  - a place to insert a human-approval interrupt later (Phase 1) without
    restructuring the loop
  - LangSmith tracing of every node/tool call for free once the two
    environment variables below are set — no code change needed:

    export LANGSMITH_TRACING=true
    export LANGSMITH_API_KEY=ls-...
    export LANGSMITH_PROJECT=project-sentinel-phase0

Run:
    export ANTHROPIC_API_KEY=sk-ant-...
    python first_agent.py
"""

import os
from typing import Annotated, TypedDict

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AnyMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

MODEL = "claude-sonnet-4-5"

# ---------------------------------------------------------------------------
# Same mock "cluster" as the raw exercise.
# ---------------------------------------------------------------------------
_MOCK_PODS = {
    "cartservice-7f8b9c-xk2p9": {
        "namespace": "online-boutique",
        "status": "CrashLoopBackOff",
        "restarts": 14,
        "container": "server",
    }
}

_MOCK_EVENTS = [
    {
        "reason": "OOMKilled",
        "object": "cartservice-7f8b9c-xk2p9",
        "message": "Container server exceeded memory limit (128Mi) and was killed",
    },
    {
        "reason": "BackOff",
        "object": "cartservice-7f8b9c-xk2p9",
        "message": "Back-off restarting failed container",
    },
]


# The @tool decorator is doing what TOOLS + DISPATCH did by hand in
# raw_agent.py: deriving the JSON schema from the type hints/docstring, and
# handling the tool_use_id / tool_result plumbing for you.
@tool
def get_pod_status(pod_name: str) -> dict[str, object]:
    """Get the current status, restart count, and phase of a Kubernetes pod."""
    return _MOCK_PODS.get(pod_name, {"error": f"pod {pod_name} not found"})


@tool
def get_recent_events(namespace: str) -> list[dict[str, str]]:
    """List recent Kubernetes events for a namespace (e.g. OOMKilled, BackOff)."""
    return _MOCK_EVENTS


TOOLS = [get_pod_status, get_recent_events]
model = ChatAnthropic(
    model_name=MODEL, max_tokens_to_sample=1024, timeout=60.0, stop=None
).bind_tools(TOOLS)


# ---------------------------------------------------------------------------
# Graph state — the formal replacement for the `messages` list we appended
# to by hand in raw_agent.py. `add_messages` is a reducer: new messages
# returned by a node are appended to this list, not overwritten.
# ---------------------------------------------------------------------------
class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


def agent_node(state: AgentState) -> dict[str, list[AnyMessage]]:
    """Equivalent to one `client.messages.create(...)` call in the raw version."""
    response = model.invoke(state["messages"])
    return {"messages": [response]}


def should_continue(state: AgentState) -> str:
    """Equivalent to checking `response.stop_reason != "tool_use"` by hand."""
    last = state["messages"][-1]
    return "tools" if getattr(last, "tool_calls", None) else END


graph = StateGraph(AgentState)
graph.add_node("agent", agent_node)
graph.add_node("tools", ToolNode(TOOLS))
graph.add_edge(START, "agent")
graph.add_conditional_edges("agent", should_continue, {"tools": "tools", END: END})
graph.add_edge("tools", "agent")  # the loop: tool result goes back to the agent

app = graph.compile(checkpointer=MemorySaver())


def main() -> None:
    config = {"configurable": {"thread_id": "demo-incident-1"}}
    question = (
        "The pod cartservice-7f8b9c-xk2p9 in namespace online-boutique "
        "is unhealthy. Investigate and tell me the likely root cause."
    )

    print("=" * 70)
    print("USER:", question)
    print("=" * 70)

    for event in app.stream({"messages": [HumanMessage(question)]}, config, stream_mode="values"):  # type: ignore[call-overload]
        last = event["messages"][-1]
        if getattr(last, "tool_calls", None):
            for call in last.tool_calls:
                print(f"\n[Claude requests tool] {call['name']}({call['args']})")
        elif last.type == "tool":
            print(f"[Tool result] {last.content}")
        elif last.type == "ai":
            print(
                "\nFINAL ANSWER:\n" + last.content
                if isinstance(last.content, str)
                else last.content
            )


if __name__ == "__main__":
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("Set ANTHROPIC_API_KEY before running this script.")
    main()
