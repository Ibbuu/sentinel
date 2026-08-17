# ADR 0013 — Intelligent remediation: diagnose, remediate-or-recommend, capped loop

**Status:** Accepted (Phase 1 → 2 bridge)
**Date:** 2026-08

## Context

Fault-injection testing (ADR 0012) exposed that the risk agent did the *wrong
thing* for most incidents: it was hard-steered to `pods_delete` for every
alert. Deleting a pod is useless for CrashLoopBackOff, OOMKilled, or
ImagePullBackOff — the replacement fails the same way. A real incident-response
agent must take **full ownership**: diagnose the root cause, and if it is fixable
with the tools it has, apply the *appropriate* fix (with approval); if not,
hand a human a precise recommendation — like an SRE would.

## Decision

Replace the single-action delete flow with a general diagnose→decide→act loop.

1. **General SRE reasoning over the full write toolset.** The risk prompt no
   longer steers to `pods_delete`. It gives the agent the real write tools with
   what each is for — `pods_delete` (transient restart), `resources_scale`
   (replica count), **`resources_create_or_update`** (SSA a full manifest: raise
   a memory/cpu limit, correct an image, fix a probe), `resources_delete`,
   `pods_exec`/`pods_run` — and asks it to choose what a human SRE would use for
   the diagnosed cause.
2. **Remediate-or-recommend.** `RiskAssessment` gains `remediable` and an
   always-present `recommendation`. `remediable=true` → propose the single best
   next action (grounded to a real tool) and verification. `remediable=false` →
   no action is approved; the agent's recommendation is the deliverable. It also
   reports `already_resolved` when the service is healthy (a transient alarm).
3. **Deeper diagnosis.** The Kubernetes node now gathers root-cause detail —
   waiting/terminated reason, exit code, restart count, events, current+previous
   logs, resource limits — **and the owning Deployment manifest**, so a
   spec-level fix (e.g. a memory bump) is actually constructable.
4. **Capped remediation loop.** `automation` counts attempts;
   `verification` either finishes (recovery confirmed) or loops back to
   re-investigate and let the agent try a *different* remediation, up to 3
   attempts, then escalates. Each attempt is separately human-approved. The risk
   prompt is told which prior attempts failed so it does not repeat them.
5. **Terminal statuses.** `closed` (resolved — verified fix, or already healthy),
   `escalated` (diagnosed, recommendation given, not auto-fixable or attempts
   exhausted), `failed_awaiting_human` (operator rejected), `failed` (a node
   error; ADR 0012). The RCA always carries a "Recommended remediation" section.

## Verified live (OpenAI / real EKS)

- OOMKilled → agent raised the memory limit via `resources_create_or_update`
  (100Mi→300Mi); the rollout came up Running; verified → **closed**.
- ImagePullBackOff → correct tag unknowable → **escalated** with a precise
  recommendation.
- CrashLoopBackOff (bad command) → agent attempted a command fix across the
  capped loop, could not verify recovery → **escalated** with a recommendation.
- Healthy service (false alarm) → recognized as healthy, no destructive action →
  **closed** (resolved).

## Consequences & follow-ups

- The agent no longer deletes healthy pods; it fixes the actual cause or
  escalates. `pods_delete` is one option among many.
- `resources_create_or_update` takes the manifest as a string; automation
  serialises a JSON object to a string defensively, and target-grounding excludes
  the (intentionally modified) manifest blob — it is guarded by tool grounding +
  human approval instead.
- The `-m e2e` acceptance scenarios (`tests/e2e/test_acceptance.py`) were
  reworked to induce **real** faults via `kubectl` (OOM auto-remediated → closed;
  ImagePull → escalated; healthy → resolved; reject → failed_awaiting_human;
  manual report owned; dedup) and pass live against the intelligent agent.
- The RCA always includes a **Prevention** section (right-size limits, add
  probes, autoscaling, monitoring, CI checks) — resolution *and* prevention.
- Deterministic (non-LLM) manifest construction/validation and true multi-step
  remediation plans remain future work.

## Broadened scope and boundaries

6. **SRE-scope write access.** The write MCP's RBAC (a namespaced Role in
   `online-boutique`, not a ClusterRole) was broadened from pods+deployments to
   the resources an SRE remediates — services, configmaps, secrets, PVCs,
   resourcequotas, statefulsets/daemonsets/replicasets, networkpolicies,
   ingresses, HPAs, PDBs — so the agent can *resolve* config/network/quota/
   storage issues, not just recommend. The namespace boundary and the
   human-approval gate (ADR 0006) are the safety; the agent is verified unable
   to touch nodes or cluster-scoped resources (`kubectl auth can-i`).

> **Not in this ADR: operational memory.** Learning from past incidents
> (episodic + semantic/vector memory, RAG) is the architecture's **Phase 4**
> "Memory & knowledge" work — a dedicated Memory agent through a Postgres MCP
> server with pgvector, *not* direct DB queries in the risk node. It is
> deliberately deferred to that phase and its own design.

## Boundary (honest scope)

The system resolves **pod-state** failures — CrashLoop, OOMKilled,
ImagePullBackOff, Pending/unschedulable, scaled-to-zero, config errors — because
the symptom and the recovery are visible in pod/resource state. **Application-
runtime** failures (a pod that stays Running but serves errors, e.g. a broken
dependency that its health probe does not check) are NOT reliably caught by
pod-state diagnosis or verification; they need request/latency/log signals — the
Phase-2 Monitoring & Logging agents. **Node-level / cluster-scoped** issues are
correctly *escalated* (the agent has no write access there). These are phase
boundaries, not defects.

## References

- ADR 0011 (grounding), ADR 0012 (fault-testing hardening), ADR 0003 (MCP tools),
  ADR 0006 (approval interrupt/resume).
- `graph/nodes/{risk,kubernetes,automation,rca_sink}.py`, `graph/builder.py`,
  `graph/state.py`.
