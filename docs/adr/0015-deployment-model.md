# ADR 0015 — Deployment model: self-hosted in customer cluster (SHIC)

**Status:** Accepted
**Date:** 2026-08
**Deciders:** product owner
**Consulted:** chat (design partner), Claude Code (code-grounded ground truth)

## Context

Sentinel needed a deployment model before P0a could be scoped meaningfully.
Two options were live: self-hosted-in-customer-cluster (SHIC) versus
SaaS-with-agent-in-customer-cluster (SAIC). These are structurally
different products, not deployment flavours of the same product.

Code-grounded starting point (Claude Code's ground-truth read of the
repo, 2026-08):

- `IncidentRuntime` today takes one MCP endpoint and one hardcoded tenant.
- Tenant scoping is a *resolution* problem, not a query-rewrite problem:
  `TenantScopedRepository` already scopes queries; only tenant *resolution
  from the authenticated principal* is missing.
- Auth is a pure stub — `X-Sentinel-Operator` header, unchecked. No OIDC,
  no identity, no tenant.

## Decision

Adopt **SHIC (Self-Hosted In Customer cluster) as the primary deployment
model.** Sentinel ships as a Helm chart the customer installs into their
own cluster. Sentinel talks to `kubernetes.default.svc` via an in-cluster
ServiceAccount granted by the customer's platform team. **One customer =
one deployment = one tenant.**

**SAIC is deferred to Phase 7+**, as an option for customer segments SHIC
cannot serve (e.g. prosumer, or mid-market customers without a platform
team). Not built until real demand.

## Why SHIC over SAIC

Three principled reasons, one pragmatic:

1. **Trust-as-product alignment.** The North Star is "trust is the
   product." "Your production data never leaves your cluster" is a story
   that survives every serious security review; "we hold your production
   cluster credentials in AWS Secrets Manager" is a story that requires
   SOC2 to survive. SHIC starts trust-positive; SAIC starts trust-negative
   and has to earn back to zero.
2. **P0c (compliance-adjacent floor) becomes materially cheaper.** Most
   compliance posture is delegated to the customer's own environment —
   their KMS, their audit logs, their data-residency choices. Under SAIC,
   we would inherit all of it as engineering work.
3. **The engineering plan we already have fits SHIC natively.** In-cluster
   Helm deploy (P0b), per-tenant RLS (P0a as defense-in-depth) are already
   scheduled. SAIC would require a substantial detour: outbound-tunnel
   design, control-plane multi-tenancy at the network layer, credential
   vault infrastructure.
4. **Pragmatic:** SHIC + mid-market (ADR 0016) is the natural pair.
   Mid-market customers have platform teams who prefer self-hosted.

## The trade-off we're consciously accepting

SHIC forecloses on prosumer and self-serve motions. Someone who wants to
sign up and try Sentinel in ten minutes cannot, under SHIC. That is a
real cost, and we are paying it deliberately. When ADR 0016 landed on
mid-market, prosumer was already off the table, so this specific cost
does not bite us for the roadmap we've chosen.

## Consequences for P0a scope

**Item (4) — per-tenant cluster credentials + secret scoping — largely
dissolves.** The credential is the pod's own ServiceAccount, granted by
the customer's platform team. There is no per-tenant credential vault in
our infrastructure to build.

What replaces it in P0a: **tenant *configuration* per deployment.** Each
Helm installation configures its own tenant identity via values
(`tenantId`, `tenantName`), and the runtime resolves tenant from that
config value rather than a shared default. Small change, well-suited to
the existing seam.

Duration lands nearer 8 weeks than 12.

## Consequences for architecture

- The `docs/product-roadmap.md` P0a item "per-tenant cluster credentials
  + secret scoping" should be rewritten to "per-deployment tenant
  configuration."
- The architecture doc §7.1 (P0a bullets) — same rewrite. Folds into the
  next architecture-doc regeneration.
- `docs/open-questions.md` — mark (b) Deployment model as **resolved**
  with a pointer to this ADR.

## Consequences for GTM

- Sales motion is enterprise-shaped by construction. Design-partner
  motion (5-10 customers who help build the product), not funnel motion.
- Every customer runs their own upgrades. Release cadence and rollback
  story must be conservative and versioned; a bad release cannot be
  recalled centrally.
- Telemetry we get back is whatever the customer chooses to send.
  Debugging depends heavily on customer-provided logs. Named as a P0b
  concern (product self-observability).
- Pricing shape (ADR to come) is inherently seat/cluster-based, not
  usage-based. Per-token pricing is largely impossible without customer
  cooperation.

## What SAIC would have added (deferred)

- Central upgrades, central telemetry, central debugging.
- Usage-based pricing viable.
- Faster iteration on Sentinel itself (one deploy pipeline, one codebase,
  one version in prod).
- Self-serve trial viable.

If any of these become critical, we revisit the ADR and stand up SAIC as
a **second product**, not a refactor. The engineering cost of that
decision is real (control-plane rewrite, tunnel infrastructure,
multi-tenant network isolation) and should not be minimised at that time.

## References

- ADR 0014 (product pivot and North Star)
- ADR 0016 (customer segment — mid-market, the natural pair)
- ADR 0017 (auth + tenancy design — depends on this ADR)
- `docs/open-questions.md` (open question b — resolved by this ADR)
- `docs/product-roadmap.md` (P0a scope revision implied)
