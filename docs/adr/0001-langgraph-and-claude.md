# ADR 0001 — LangGraph as orchestration, Claude as default model

**Status:** Accepted (Phase 0)
**Date:** 2026-01
**Amended:** 2026-08 (during Phase 1 planning) — leaf-agent autonomy
switched from Claude Agent SDK to LangGraph's `create_react_agent` +
`langchain-mcp-adapters`. The core decision (LangGraph + Claude,
provider-swappable through `langchain-anthropic`) is unchanged; only the
mechanism for in-node autonomy changed. Amendment made in-place because it
resolves a contradiction with `CLAUDE.md` before the code that would have
depended on it exists. See the *Amendment* section below for the reasoning.
**Amended:** 2026-08 (during chunk 3) — noted the LangGraph V2 migration
path for `create_react_agent`. Nothing changes today; this is a
forward-looking note so a future V2 bump doesn't have to rediscover the
migration by walking a stack trace. See the *Amendment (V2 migration
path)* section below.

## Context

Every agent in Project Sentinel needs an orchestration framework (to
sequence work across nodes and hold state) and a language model to run
inside each node. Both choices affect every phase, so pinning them here.

## Decision

**Orchestration: LangGraph.** One state graph is the single source of truth
for control flow, checkpointing, and human-in-the-loop interrupts. The
OpenAI Agents SDK is not layered on top of it — that would be two competing
control-flow systems solving the same problem.

**Model: Claude (Anthropic API), via `langchain-anthropic`,** as the default
model for every agent node.

**Leaf-agent autonomy:** agents that need to explore multiple tool calls
within a single turn (Kubernetes agent walking through pod state, Logging
agent grepping through streams) wrap that sub-loop in **LangGraph's
`create_react_agent`** with tools sourced through **`langchain-mcp-adapters`**.
The supervisor still only sees each as a single LangGraph node — the ReAct
sub-loop is an implementation detail inside it. See the *Amendment*
section below for why this differs from the earliest draft of this ADR.

## Consequences

**Positive.** Explicit control flow (versus CrewAI/AutoGen's role-based
delegation, which hides the loop). Built-in checkpointer supports Phase 1's
human-approval interrupt without restructuring. Claude's tool-call
reliability matters for a system that takes real actions on real
infrastructure. MCP is first-class through `langchain-mcp-adapters`, which
matches the "prefer MCP over vendor SDKs" principle from the architecture
doc.

**Negative / risks.** LangGraph has a steeper learning curve than CrewAI —
mitigated by the Phase 0 exercises. Provider lock-in — mitigated by keeping
model calls behind `langchain-anthropic`, so switching to GPT/Gemini via
LiteLLM later is a config change, not a rewrite.

## Alternatives considered

- **CrewAI:** faster to start, but hides the control loop behind role
  metaphors — bad fit for a learning goal and for debugging autonomous
  action.
- **AutoGen:** Microsoft is folding it into a broader Microsoft Agent
  Framework, so building a new project on it is a bet against its future.
- **Raw Anthropic SDK, no framework:** exactly what Phase 0's `raw_agent.py`
  exercise builds, precisely to show why it doesn't scale to 15 agents.

## Amendment (2026-08) — leaf-agent autonomy mechanism

The original draft of this ADR named the **Claude Agent SDK** as the
mechanism for leaf-agent autonomous tool-use loops (Kubernetes agent,
Logging agent, etc). During Phase 1 planning that created a real
contradiction with `CLAUDE.md`'s rule *"no direct `anthropic` imports
outside Phase 0; model access is through `langchain-anthropic`."* Both
statements were written truthfully at the time; the collision only
became visible once we were about to write the Kubernetes node's
sub-loop.

The right resolution is to swap the mechanism, not weaken the rule:

- **LangGraph's `create_react_agent`** gives us the exact capability we
  wanted from the Agent SDK — multi-tool autonomous exploration inside a
  single supervisor-visible node — while staying inside the
  `langchain-anthropic` boundary the rule mandates.
- **`langchain-mcp-adapters`** turns MCP server tool lists into
  `langchain` tools directly. The read-only and write-scoped Kubernetes
  MCP server instances from ADR 0003 plug in without any Anthropic-SDK
  imports.
- The Kubernetes node is literally a ReAct pattern (see evidence →
  decide next tool → repeat), so `create_react_agent` is the honest name
  for what we're building. Naming it "Claude Agent SDK" was aspirational
  jargon that added a dependency without adding capability.
- Removes one dependency (`claude-agent-sdk`) and eliminates a class of
  "which SDK do I import here" confusion for every future node that
  might otherwise reach for it.

The *decision* this ADR records (LangGraph as orchestration, Claude as
default model, provider-swappable through `langchain-anthropic`) is
unchanged. Only the leaf-autonomy mechanism changed, so this is an
in-place amendment rather than a superseding ADR.

## Amendment (V2 migration path) — 2026-08

Discovered during chunk 3 implementation: `create_react_agent` is
deprecated in LangGraph V1 and moves to `langchain.agents.create_agent`
in V2. Chunk 3 runs on V1 and suppresses the deprecation warning
locally, which is the honest short-term fix.

When we bump to LangGraph V2 (not in Phase 1; likely Phase 4 or later),
the migration is one import change per affected file:

```python
# V1 (chunk 3)
from langgraph.prebuilt import create_react_agent

# V2 (when we bump)
from langchain.agents import create_agent
```

The function's public interface is stable across the rename; this is a
package-move, not a redesign. Two things to remember at bump time:

- Grep for `create_react_agent` — those are the sites to update.
- Remove the deprecation warning suppression at the same time so we
  don't silently mask the *next* deprecation.

This amendment exists so a future engineer (possibly a future Claude
Code session) doesn't have to rediscover the migration by walking a
stack trace. Nothing changes in the code today.

## References

- Architecture doc §2 (AI / LLM Stack Decision)
- `agents/README.md` (Phase 0 comparison)
- `CLAUDE.md` (the `langchain-anthropic`-only rule this amendment reconciles)
- ADR 0003 (Kubernetes MCP server — the tool source the ReAct sub-loop
  will consume via `langchain-mcp-adapters`)
- Phase 1 design doc §4.3 (Kubernetes node contract)
