# ADR 0001 — LangGraph as orchestration, Claude as default model

**Status:** Accepted (Phase 0)
**Date:** 2026-01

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
within a single turn wrap that sub-loop in the Claude Agent SDK rather than
in a hand-rolled ReAct loop. The supervisor still only sees each as a
single LangGraph node.

## Consequences

**Positive.** Explicit control flow (versus CrewAI/AutoGen's role-based
delegation, which hides the loop). Built-in checkpointer supports Phase 1's
human-approval interrupt without restructuring. Claude's tool-call
reliability matters for a system that takes real actions on real
infrastructure. MCP is first-class in the Agent SDK, which matches the
"prefer MCP over vendor SDKs" principle from the architecture doc.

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

## References

- Architecture doc §2 (AI / LLM Stack Decision)
- `agents/README.md` (Phase 0 comparison)
