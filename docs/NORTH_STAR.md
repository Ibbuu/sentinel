# Project Sentinel — North Star

**Status:** Adopted (product pivot, 2026-08-18). This is the single guiding
statement for the product. When a decision is ambiguous, it is resolved here.
See `docs/adr/0014-product-pivot-and-north-star.md` for the decision record and
`docs/product-roadmap.md` for the launch-sequenced plan.

---

## North star

> **Sentinel is the autonomous SRE a team trusts to run on its production
> Kubernetes.** It detects, diagnoses, and — wherever it is safe and reviewable —
> **resolves** incidents across the application and infrastructure stack like a
> senior engineer, and hands back a precise recommendation for the rest.
> **Trust is the product:** every action is grounded in real evidence,
> least-privilege, human-approvable, reversible, and fully audited; it never
> claims a fix it hasn't verified, never acts beyond its safe scope, and gets
> measurably better over time.

The product is not "an LLM that runs kubectl." The product is **earned trust**:
a customer hands Sentinel access to their production cluster because it is
demonstrably safer and more consistent than a tired human at 3am — and can prove
it.

## Governing principles (the tie-breakers)

1. **Trust over autonomy.** Never falsely report recovery. Every write is
   grounded in observed evidence, human-approvable, reversible, and audited.
   When unsure, recommend — don't guess. A wrong action on a customer's prod is
   far more expensive than a missed automation.
2. **Act where safe, recommend where not.** Direct action for namespaced
   workloads; **GitOps / pull-request** for config and infrastructure; escalate
   the rest. Never ad-hoc-mutate nodes, cluster-scoped, or cloud resources.
3. **General reasoning, never a hardcoded playbook.** Diagnose from evidence
   like a senior SRE. No per-failure-type branching logic; the intelligence
   generalizes to failures it was never explicitly told about.
4. **Multi-tenant and least-privilege by construction.** Tenant isolation and
   per-customer credential scoping are structural, enforced at the data and
   access layers — never bolted on, never a shared default.
5. **Prove it, continuously.** Every capability ships with live tests and a
   regression eval before it touches a customer cluster. Quality is a measured
   number that must not regress, not a claim.

## What we optimize for

- **Correctness and honesty** first, coverage second, autonomy last.
- **Time-to-trust** for a new customer: how quickly they believe the tool.
- **Mean-time-to-resolution** with a **human-approval** gate, not without one.

## What we refuse to do (even if asked)

- Ship an action path a customer can't audit or reverse.
- Claim a recovery the system did not verify.
- Take a destructive action outside the approved, least-privilege scope.
- Trade tenant isolation or least-privilege for speed of delivery.

## How we measure "trust" (the product's core metric)

- **Verified-resolution rate** — incidents closed with a *verified* fix (not a
  false close). Target: false-close rate → 0.
- **Grounding / hallucination rate** — proposals targeting a resource not in the
  evidence. Target: 0 (structurally enforced).
- **Escalation precision** — when it escalates, the recommendation is correct.
- **Regression-eval score** — per-capability, must not drop release over release.
- **Blast-radius incidents** — actions outside intended scope. Target: 0.
