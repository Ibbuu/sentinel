# ADR 0014 — Product pivot: from portfolio demo to sellable product, and the North Star

**Status:** Accepted
**Date:** 2026-08-18

## Context

Through Phase 1 the project was framed as a portfolio / learning build — the
architecture doc's guiding principle was explicitly "avoid infrastructure or
abstraction that doesn't serve the learning objective or the demo," and its
roadmap deferred multi-tenancy, real auth, HA, and hardening to the end (or to
"Open Questions"). The Phase-1 core is now built, advanced past the walking
skeleton (ADRs 0011–0013), proven live (6/6 e2e), and CI-green.

The owner has decided this is **no longer a demo** — it is a real product to
launch and sell, run against customers' production Kubernetes clusters.

A candid production-readiness review found the Phase-1 build is a strong,
validated **foundation** but **not production-ready as a sellable product**.
First-class gaps: no real authentication (`X-Sentinel-Operator` is a stub), no
multi-tenant isolation (single hardcoded tenant; `tenant_id` present but
unenforced), single-process / no-HA, no product-grade security for holding
customer cluster credentials, no LLM cost/rate governance, no self-observability
or deploy/ops story, and pod-state-only coverage. Several of these the
architecture *deliberately deferred* under "only needed if a real SaaS product
becomes the goal" — which has now happened.

## Decision

1. **Adopt an explicit North Star** (`docs/NORTH_STAR.md`): Sentinel is the
   autonomous SRE a team trusts to run on its production Kubernetes — trust is
   the product. Five governing principles are the decision tie-breakers: trust
   over autonomy; act-where-safe / recommend-where-not; general reasoning not
   playbooks; multi-tenant + least-privilege by construction; prove it
   continuously.
2. **Re-sequence the roadmap for launch** (`docs/product-roadmap.md`). The
   product-entry requirements move ahead of feature depth into a **P0 "Product
   Foundation"** phase, split into three enforceable sub-floors so scope cannot
   quietly accordion: **P0a** (multi-customer safety — OIDC, RBAC, enforced
   multi-tenancy via RLS, per-tenant credentials + secret scoping), **P0b**
   (operational — in-cluster HA + Helm, product self-observability, LLM cost/rate
   governance, LangSmith in prod), and **P0c** (compliance-adjacent — credential
   security posture, immutable audit trail, CD with promotion gates, documented
   DR); each ships before the next starts. Trust & safety (Critic agent +
   regression evals, portfolio Phase 3 + Phase-6 eval) become **P1**, before
   broadening coverage. Evidence depth, action breadth, memory, dashboard, and GA
   hardening follow.
3. **Keep the validated core and its decisions** (ADRs 0010–0013): intelligent
   remediation, honest verification, SRE-scoped RBAC, OpenAI default,
   pooled-checkpointer resilience. The pivot re-prioritizes; it does not discard.
4. **Memory stays deferred to its phase** (P4), built the architecture's way
   (Memory agent + Postgres MCP + pgvector RAG), not the interim table that was
   removed.

## Consequences

- The portfolio phase numbering in the master architecture `.docx` is superseded
  for product purposes by `docs/product-roadmap.md`; the delta is captured in
  `docs/architecture-doc-deltas.md` for the next regeneration.
- "Done" for any capability now means: live-tested **and** covered by a
  regression eval that gates releases (principle #5) — a higher bar than the
  Phase-1 offline gate.
- Multi-tenancy and least-privilege become structural requirements from P0, not
  later refactors — the existing per-row `tenant_id` is the seam that makes this
  a bounded change rather than a rewrite.
- "Launch-ready" is defined by an explicit GA gate in the roadmap, not by
  feature completeness.

## References

- `docs/NORTH_STAR.md`, `docs/product-roadmap.md`, `docs/architecture-doc-deltas.md`
- ADRs 0010 (provider), 0011 (grounding), 0012 (hardening), 0013 (intelligent
  remediation) — the validated core this pivot builds on.
