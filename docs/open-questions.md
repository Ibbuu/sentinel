# Open questions register

A living register of unresolved product and design questions with ADR
deadlines against phase boundaries. Deferring a question is fine;
leaving one undefined past its deadline is not.

**Format:** each question has a status (Open / Resolved), a short
statement, why it matters, a deadline expressed as a phase boundary,
and — once resolved — a pointer to the ADR that closed it.

---

## (a) Customer segment

**Status:** Resolved (ADR 0016)
**Original deadline:** ADR before P0a ends
**Resolved:** 2026-08

Enterprise vs. mid-market vs. developer-tool prosumer. Product looks
very different for each; enterprise sales cycles are 6–18 months and
require a real GTM motion.

**Decision:** mid-market primary; enterprise aspirational (same SKU as
it matures); prosumer deferred. See ADR 0016 for the full reasoning and
its consequences for auth, compliance, GTM, feature priority, and
pricing shape.

---

## (b) Deployment model

**Status:** Resolved (ADR 0015)
**Original deadline:** ADR before P0a ends
**Resolved:** 2026-08

Self-hosted-in-customer-cluster (SHIC) vs. SaaS-with-agent-in-customer-cluster
(SAIC). Security, network, and support implications differ enormously.

**Decision:** SHIC as primary deployment model; SAIC deferred to Phase
7+, added as a second product if and when a customer segment requires
it. See ADR 0015 for the full reasoning and its consequences for P0a
scope (per-tenant credential vaulting dissolves), sales motion,
telemetry story, and pricing shape.

---

## (c) Pricing shape

**Status:** Open
**Deadline:** ADR before P0b ends

Per-cluster, per-node, per-incident, per-token. Affects P0a
multi-tenant accounting design (in a limited way, since ADR 0015's
SHIC decision means most usage lives in the customer's own cluster)
and P0b's LLM cost governance design (more directly — how we bill
customers back for LLM usage they consume).

**Constraints already set by earlier decisions:**
- ADR 0015 (SHIC) rules out per-token pricing as the primary model —
  usage happens in the customer's cluster and we can't see it without
  their cooperation.
- ADR 0016 (mid-market) suggests per-cluster or per-engineer-seat is
  the natural shape for the segment.

**Open sub-questions:**
- Does per-cluster or per-seat map better to how mid-market platform
  teams actually buy?
- Is there a viable freemium tier for evaluation, or does the SHIC
  install friction already gate to a paid conversation?
- How do we handle multi-cluster customers (one deployment per cluster
  vs. one central Sentinel deployment reaching many clusters — the
  latter is a P6+ concern per the roadmap)?

---

## (d) GitOps-for-config decision boundary

**Status:** Open
**Deadline:** ADR before P2 ends (must be resolved before P3's GitOps
agent lands)

When exactly the agent opens a PR (GitOps) versus applies directly
(approval-gated write). This is a fundamentally different execution
model from what Phase 1 built. Must be resolved before P3's GitOps
agent lands, so the code the agent generates is honest about which
path it's on.

**Open sub-questions:**
- What signal tells the agent "this needs a PR, not a direct apply"?
  Namespace annotation? Resource kind (ConfigMaps vs. Deployments)?
  Change-size heuristic? Customer configuration?
- Does the operator approval step still happen before the PR is opened,
  after it's opened but before it's merged, or does merging
  substitute for approval?
- If the customer doesn't run GitOps, does the agent fall back to
  direct apply, refuse to act, or surface a recommendation without
  either?

---

## Housekeeping

**When to add a question here.** During any design conversation where a
choice is deferred rather than made, and where deferring past a
specific phase boundary would block that phase from opening cleanly.
Not for every "we should think about this someday" — this register is
for load-bearing deferrals.

**When to resolve.** When an ADR closes the question. Update Status to
Resolved, add the ADR pointer, keep the original text so the resolution
context is readable in place.

**When to add a new deadline.** If a resolved decision reopens (a
future ADR supersedes the one that closed it), re-add the question here
with a new deadline rather than editing history in the old entry.
