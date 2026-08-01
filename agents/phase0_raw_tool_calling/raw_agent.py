"""
Phase 0, exercise 1 — raw Claude tool-calling, no framework.

Goal: see exactly what LangGraph will abstract away in exercise 2. There is no
graph, no state object, no library managing the loop — just a while loop and
two Python functions standing in for "the Kubernetes agent talking to a
cluster." Everything here is mocked (no real cluster), on purpose: the point
of Phase 0 is the tool-calling mechanics, not the Kubernetes API.

Run:
    export ANTHROPIC_API_KEY=sk-ant-...
    python raw_agent.py
"""

import json
import os
from collections.abc import Callable

from anthropic import Anthropic

client = Anthropic()  # reads ANTHROPIC_API_KEY from the environment
MODEL = "claude-sonnet-4-5"

# ---------------------------------------------------------------------------
# Mock "cluster" — stands in for what the real Kubernetes MCP server will
# return once Phase 1 wires it up for real.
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


def get_pod_status(pod_name: str) -> dict[str, object]:
    """Look up a pod's current status. This is what a Kubernetes agent
    would normally get from the Kubernetes MCP server."""
    return _MOCK_PODS.get(pod_name, {"error": f"pod {pod_name} not found"})


def get_recent_events(namespace: str) -> list[dict[str, str]]:
    """List recent Kubernetes events for a namespace."""
    return _MOCK_EVENTS


# ---------------------------------------------------------------------------
# Tool schemas — this is the part LangGraph/LangChain will let you skip
# hand-writing later (they can derive it from a typed Python function).
# ---------------------------------------------------------------------------
TOOLS = [
    {
        "name": "get_pod_status",
        "description": "Get the current status, restart count, and phase of a Kubernetes pod.",
        "input_schema": {
            "type": "object",
            "properties": {"pod_name": {"type": "string", "description": "Name of the pod"}},
            "required": ["pod_name"],
        },
    },
    {
        "name": "get_recent_events",
        "description": "List recent Kubernetes events for a namespace (e.g. OOMKilled, BackOff).",
        "input_schema": {
            "type": "object",
            "properties": {"namespace": {"type": "string", "description": "Kubernetes namespace"}},
            "required": ["namespace"],
        },
    },
]

DISPATCH: dict[str, Callable[..., object]] = {
    "get_pod_status": get_pod_status,
    "get_recent_events": get_recent_events,
}


def run_tool(name: str, tool_input: dict[str, object]) -> object:
    fn = DISPATCH[name]
    return fn(**tool_input)


def main() -> None:
    messages = [
        {
            "role": "user",
            "content": (
                "The pod cartservice-7f8b9c-xk2p9 in namespace online-boutique "
                "is unhealthy. Investigate and tell me the likely root cause."
            ),
        }
    ]

    print("=" * 70)
    print("USER:", messages[0]["content"])
    print("=" * 70)

    while True:
        response = client.messages.create(
            model=MODEL,
            max_tokens=1024,
            tools=TOOLS,  # type: ignore[arg-type]
            messages=messages,  # type: ignore[arg-type]
        )

        # Claude can mix text ("let me check...") with tool_use blocks in one
        # turn. We have to walk every block, not just the first.
        messages.append({"role": "assistant", "content": response.content})  # type: ignore[dict-item]

        if response.stop_reason != "tool_use":
            # No more tools requested — Claude's final answer is the text block(s).
            final_text = "".join(b.text for b in response.content if b.type == "text")
            print("\nFINAL ANSWER:\n" + final_text)
            break

        # stop_reason == "tool_use": execute every requested tool call
        # ourselves and hand the results back as a new user turn.
        tool_results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            print(f"\n[Claude requests tool] {block.name}({json.dumps(block.input)})")
            result = run_tool(block.name, block.input)
            print(f"[Tool result] {json.dumps(result)}")
            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": json.dumps(result),
                }
            )

        messages.append({"role": "user", "content": tool_results})  # type: ignore[dict-item]


if __name__ == "__main__":
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("Set ANTHROPIC_API_KEY before running this script.")
    main()
