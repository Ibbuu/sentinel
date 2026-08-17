# ADR 0011 — Agent grounding: evidence content, context anchoring, and a quality eval

**Status:** Accepted (Phase 1)
**Date:** 2026-08

## Context

The first OpenAI live run (ADR 0010 made the provider selectable) exposed a
serious quality failure: gpt-4o **wandered off the incident context** —
investigating generic node stats in the wrong namespace — and **hallucinated
the remediation target**, proposing to delete `problematic-pod` in `default`,
a pod that does not exist. Claude had stayed grounded on the same prompts; a
weaker model needs the guardrails made explicit.

The trace showed two concrete root causes:

1. **The risk agent never saw the evidence.** It received only the *tool names*
   that were called (`nodes_stats_summary`, `pods_list_in_namespace`), not their
   **content**. With no view of the actual pods/logs/statuses, it had to guess
   the target — so it invented one.
2. **Nothing anchored the nodes to the incident's concrete target.** The alert
   carried `namespace=online-boutique, pod=cartservice`, but the prompts dumped
   the raw payload and left the model to infer focus.

## Decision

Make the agent **grounded** — and make quality **measurable** — without forking
prompts per provider:

1. **Feed real evidence content to the risk agent.** It now loads the evidence
   payloads from the DB (`list_evidence`) and puts them in the prompt (bounded
   per item). The graph state still carries only pointers (lean checkpoints);
   the risk node reads the bodies when it needs to reason.
2. **Anchor every LLM node to the incident's concrete target.** A shared
   `incident_focus` / `incident_namespace` (`graph/context.py`) extracts the
   namespace/pod (or manual-report service) from the trigger, and the planner,
   Kubernetes, and risk prompts state it explicitly ("the incident concerns …";
   "scope tool calls to namespace …"; "name the exact pod you found").
3. **Grounding guard.** After the risk LLM proposes an action, `grounding_error`
   rejects any proposal whose named target does not appear in the evidence, and
   the node re-prompts once ("target only a resource present in the evidence").
   This structurally kills the hallucination class — it can't approve a
   remediation on a resource it never observed.
4. **A quality eval** (`tests/eval/`, `-m eval`, opt-in). It runs the *real*
   configured provider against several fixed incident evidence sets N times each
   and scores grounding + whether it targets the actual failing pod named by the
   focus. The scenarios vary service, namespace, and failure mode (CrashLoop/OOM,
   ImagePullBackOff, cross-namespace) and each carries a healthy or off-namespace
   distractor pod, so a high score proves the agent *follows the incident focus*
   rather than memorising one service name. This turns "quality" into a number to
   drive up, and lets us compare providers/models/prompts cheaply (LLM tokens
   only, no cluster).

## Deferred (deliberately)

- **Structured output (`with_structured_output`).** It would harden JSON
  formatting, but it changes the model-invocation contract in a way the fake
  test models don't satisfy; revisit once the eval and the fakes are updated.
- **Per-provider prompt overrides.** Only if the eval shows a residual gap after
  grounding + anchoring. The prompts stay shared until measurement says
  otherwise.

## Consequences

- The risk agent reasons over real evidence and cannot target a hallucinated
  resource; the investigation stays scoped to the incident's namespace.
- Quality is measured, not asserted — `pytest -m eval` with
  `SENTINEL_LLM_PROVIDER=openai` is the loop for improving OpenAI, and the same
  eval guards against regressions on any provider.
- Prompts remain single-sourced across providers (ADR 0010 stance upheld).

## References

- ADR 0010 (config-selectable provider — the swap this grounds).
- `graph/context.py`, `graph/nodes/{planner,kubernetes,risk}.py`,
  `tests/eval/test_risk_grounding_eval.py`.
