# Phase 0 — raw tool-calling vs. LangGraph

Two scripts, same problem, same mock data, same model. Run them back to
back; the comparison is the actual point of Phase 0.

## Setup

```bash
cd agents
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

export ANTHROPIC_API_KEY=sk-ant-...        # console.anthropic.com
```

## 1. Run the raw version first

```bash
python phase0_raw_tool_calling/raw_agent.py
```

Watch the printed trace: Claude asks for `get_pod_status`, you execute it in
a plain Python function, you hand the result back in a hand-built message,
Claude asks for `get_recent_events`, same thing again, then it gives a final
diagnosis. All of that — the while loop, the stop-reason check, the message
bookkeeping — is code you wrote.

## 2. Run the LangGraph version

```bash
python phase0_first_langgraph_agent/first_agent.py
```

Same trace, same answer. What changed is that the while loop is now a graph
(`agent` node ↔ `tools` node), the tool schemas came from Python type hints
via `@tool` instead of hand-written JSON, and there's a checkpointer keeping
state per `thread_id` — which is what lets Phase 1 pause a graph run for
human approval and resume it later, something you'd have to build yourself
in the raw version.

## 3. Turn on tracing (optional but recommended from here on)

Free tier at [smith.langchain.com](https://smith.langchain.com):

```bash
export LANGSMITH_TRACING=true
export LANGSMITH_API_KEY=ls-...
export LANGSMITH_PROJECT=project-sentinel-phase0
python phase0_first_langgraph_agent/first_agent.py
```

Open the LangSmith project and you'll see every node call, every tool call,
token counts, and latency — with zero changes to `first_agent.py`. This is
the "LLM observability from day one" decision from the architecture doc,
Section 2: build the habit of watching agent traces now, while the graph
only has two nodes, not later when it has fifteen agents and something is
misbehaving.

## What Phase 1 changes

Same shape, real integrations: the mock `get_pod_status`/`get_recent_events`
functions get replaced by calls through the Kubernetes MCP server (Section 3
of the architecture doc) against the real EKS cluster, and the single node
becomes the Supervisor → Planner → Kubernetes agent chain from the roadmap.
