# ADR 0016 — Customer segment: mid-market primary

**Status:** Accepted
**Date:** 2026-08
**Deciders:** product owner
**Consulted:** chat (design partner)

## Context

The customer segment decision sets the bar for auth complexity,
compliance timeline, feature priority, and pricing shape. It also
constrains ADR 0015: enterprise inclines toward SHIC, prosumer requires
SAIC. Deciding segment before auth design (ADR 0017) is the correct order.

## Decision

**Primary segment: mid-market** — companies with 100-2000 engineers
operating production Kubernetes, with a platform team that owns
operational tooling.

**Aspirational segment: enterprise** (F500), served by the same product
without a separate SKU as it matures.

**Deferred: prosumer** — individual SREs, small teams, freemium/viral
motion. Explicitly not served in P0-P5.

## Why mid-market as primary

- **Sales cycle length.** Mid-market closes in 2-6 months; enterprise in
  6-18. A solo/small-team product build cannot survive an enterprise-only
  sales cycle before first revenue.
- **Design-partner viability.** The first 5-10 mid-market customers become
  design partners who shape the product while it's evolving. Enterprises
  want a finished product; mid-market accepts co-development in exchange
  for lower cost.
- **Trust bar matches product maturity.** Mid-market's trust bar is "high
  but pragmatic" — case studies from similar-shaped companies matter more
  than compliance certifications. That's a bar Phase 1 + P0 + P1 can meet
  honestly. Enterprise's trust bar requires SOC2 Type II, which is a P2+
  milestone at earliest.
- **Natural upward pull.** Mid-market customers get acquired by
  enterprises. Product matures. Serve enterprise when the
  compliance/certification work is done. That is the correct sequencing.
- **Skipping mid-market is a classic trap** — nine months of unpaid
  enterprise sales work, no revenue, no learning cycles.

## Why not prosumer

- Prosumers don't have production Kubernetes at a scale where an
  autonomous SRE earns its keep.
- The product's core value ("touches production, needs trust") isn't a
  prosumer value.
- Prosumer requires SAIC (installability in seconds), which conflicts with
  ADR 0015's SHIC decision.
- Prosumer freemium is a distribution problem, not an engineering one;
  this product doesn't have viral loops.

## Consequences for P0a scope

- **Auth: OIDC via Google, Okta, Azure AD, generic OIDC provider.** Not
  SAML in P0a. SAML is an enterprise stretch feature; it lands with the
  first enterprise customer that requires it, not P0.
- **Operator RBAC:** simple role model — `operator` (can approve
  remediations), `viewer` (can read incidents), `admin` (can configure).
  Not fine-grained resource-scoped RBAC in P0a; that's an enterprise-driven
  stretch.
- **Audit logs:** structured JSON to stdout in P0a. SIEM integration is
  P0c or an enterprise-driven addition.

## Consequences for compliance

- **SOC2 Type II as a P1+ milestone**, not a P0 blocker. Pursue it in
  parallel with P1 build so it's audit-ready when enterprise conversations
  arrive.
- **HIPAA/FedRAMP** deferred until an enterprise customer specifically
  requires it and is willing to fund the compliance work.

## Consequences for GTM

- Outbound + inbound to platform-eng leaders at mid-market Kubernetes
  shops.
- Content marketing: incident post-mortems, "we resolved N incidents this
  quarter autonomously" case studies.
- Free trial: 30-day trial with a real conversation before conversion.
  Not freemium.
- Pricing (ADR to come): most likely per-cluster or per-engineer-seat.
  Not per-token (customers can't predict it; hostile UX).

## Consequences for feature priority

**Integrations that land in P3 in this order** (from mid-market
integration reality):

1. PagerDuty (highest — universal in this segment)
2. Slack (universal)
3. GitHub (universal)
4. Grafana (P2 already schedules this)
5. Datadog (common at higher end of mid-market)
6. Opsgenie / Jira / ServiceNow / Statuspage (deprioritized within P3 until
   a specific customer needs one)

## Consequences for the product doc

The architecture doc §1 ("who this is for") already reads correctly for
this segment. No change needed on this decision — the pivot doc got it
right.

## Open questions this leaves

- **Deal size targets** (open — inform pricing ADR).
- **Sales headcount plan** (open — not an engineering concern, but affects
  roadmap velocity by way of "how many design partners can we support at
  once").
- **Positioning against Rootly, incident.io, FireHydrant.** They are
  mid-market incident-management players. We are not. But mid-market
  buyers will conflate. Positioning doc needed before first outbound
  cycle — call this out but don't block on it.

## References

- ADR 0014 (product pivot and North Star)
- ADR 0015 (deployment model — SHIC, natural pair with mid-market)
- ADR 0017 (auth + tenancy design — depends on this ADR)
- `docs/open-questions.md` (open question a — resolved by this ADR)
