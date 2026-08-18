# ADR 0012 — Production hardening from the live acceptance and fault-injection testing

**Status:** Accepted (Phase 1)
**Date:** 2026-08

## Context

The first *live* end-to-end acceptance on real EKS (with OpenAI as the provider,
ADR 0010) and a deliberate fault-injection sweep (CrashLoopBackOff,
ImagePullBackOff, OOMKilled, API crash, MCP outage, concurrency, nonexistent
targets, cross-namespace RBAC) exposed a set of quality and resilience gaps that
offline unit tests and the mocked graph could not. The verification node in
particular had **never executed against a real cluster before** (the earlier run
died at the paid LLM call), so several of these are latent defects any provider
would hit. This ADR records the fixes.

## Decisions

### Agent grounding (extends ADR 0011)

1. **Real tool names in the risk prompt + a guard.** gpt-4o invented
   `action_type`s (`inspect_deployment`) and verification tool names
   (`kubectl_get`) that no MCP tool matches, so remediation and every check
   failed. The risk prompt now enumerates the pinned server's real write and read
   tools (ADR 0003), and `tool_grounding_error` rejects any proposal naming a
   tool that does not exist, re-prompting.
2. **List-first investigation.** The alert names a service by its short name, but
   the pod has a generated suffix. The Kubernetes node now lists the namespace to
   resolve the exact pod name before inspecting it, so the real name reaches the
   evidence and the remediation targets a pod that exists.
3. **Ground the target against tool *outputs*, not inputs.** The target-grounding
   guard was fooled by the alert's service name being echoed into every tool
   *call* the investigation made — a nonexistent `ghostservice` "appeared" in the
   evidence and passed. Grounding now checks only what the cluster actually
   returned; a target with no matching pod is rejected, and the incident fails
   rather than proposing a delete on a phantom resource.

### Verification that does not lie about recovery

4. **Scope verification to the specific service and require stable passes.** The
   original check tested the *whole namespace* for "Running", so deleting a
   crashlooping pod "verified successfully" because other healthy pods exist — the
   system closed an unresolved incident. Verification now (a) scopes to the target
   via `labelSelector`, and (b) requires the check to pass on several
   **consecutive** polls, because a CrashLoopBackOff pod is briefly "Running"
   between crashes and a single/first-pass check catches that blip. Tool output
   (a content-block list) is flattened to text so `contains` assertions work.
   Confirmed: CrashLoop/ImagePull/OOM now report `failed`; a healthy service still
   reports `succeeded`.
5. **A failed remediation fails the incident.** If the remediation itself failed,
   the incident is `failed` regardless of what verification observed — a
   coincidentally-healthy target must not be mistaken for a successful fix.

### Resilience

6. **Retry transient LLM errors.** Concurrent incidents hit gpt-4o's per-minute
   token limit (429); with no retry the nodes threw. Both providers are now built
   with `max_retries` so rate limits and 5xx are ridden out with backoff.
7. **A node exception fails the incident instead of stranding it.** Any unhandled
   error in a background graph run (MCP outage, exhausted LLM retries, a bug) left
   the incident at `open` forever, invisible to the operator. The runtime now
   drives such an incident to a terminal `failed` state (emitting
   `IncidentClosed`), unless it is legitimately awaiting a human (a pending
   approval, which the resume flow still owns).
8. **Startup reconciliation of orphaned incidents.** A crash *mid-investigation*
   (before the approval interrupt) leaves an incident non-terminal with no pending
   approval and no live run to resume it. The startup resume-scan now fails these
   orphans so they do not hang at `open`. Incidents paused at the approval
   interrupt are unaffected — they remain resumeable (ADR 0006/0007).
9. **Pooled checkpointer connection.** The `AsyncPostgresSaver` is backed by an
   `AsyncConnectionPool`, not a single connection, so a dropped/blipped DB
   connection is replaced from the pool rather than failing every in-flight graph
   run. Surfaced during a long live e2e run where a flaky DB tunnel closed the
   single connection and the (correct) guard from #7 marked the in-flight
   incidents `failed`; the pool removes that fragility.

## Verified

Full §9 acceptance green on OpenAI; the four fault classes report honest failure;
a healthy control still succeeds; API crash-at-approval resumes to `closed`; MCP
outage now yields `failed`; nonexistent target yields `failed` with no bogus
action; cross-namespace delete is RBAC-denied.

## Deferred / known limitations

- **Crash mid-investigation loses the investigation.** Orphans are *failed*, not
  re-driven from the start; re-investigation on recovery is future work.
- **Deterministic verification.** Verification is still LLM-authored checks;
  a fully deterministic recovery gate (deployment readiness + restart-count
  stability, independent of the LLM) would be stronger. The stable-pass poll is
  the pragmatic Phase 1 guard.
- **LLM rate limits** are ultimately an account-tier concern; retries buy
  resilience, not unlimited throughput.

## References

- ADR 0003 (Kubernetes MCP server), ADR 0006 (approval interrupt/resume),
  ADR 0010 (provider selection), ADR 0011 (agent grounding).
- `graph/nodes/{risk,kubernetes,verification,rca_sink}.py`, `api/{runtime,startup}.py`,
  `db/repository.py`, `llm.py`, `tests/e2e/test_acceptance.py`.
