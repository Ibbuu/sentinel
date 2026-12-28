# ADR 0026 — Recommendation-only remediation pending safety guarantees

**Status:** Accepted (local implementation; deployed validation pending)

## Context

ADR 0013 allowed approved direct Kubernetes changes. The North Star requires
actions to be auditable and reversible and directs configuration and
infrastructure changes through GitOps or pull requests. The existing direct
write path does not yet demonstrate those guarantees for all actions, and
the GitOps agent is not implemented.

## Decision

New incidents must provide human-actionable recommendations rather than
requesting approval for a direct remediation. Configuration and infrastructure
changes are recommended for the operator's GitOps or pull-request process;
Sentinel does not create those pull requests yet.

New incidents must not close merely because the model reports that the service
is healthy. In the absence of independent verification they escalate for human
review.

Pending or already-approved decisions from older versions must not result in
a new direct Kubernetes write when their checkpoints resume on the new graph.
The incident should escalate and make clear that an earlier executor may have
sent a request whose outcome requires reconciliation. Upgrades must still stop
and fence older executors; this policy cannot retract requests already sent.

The intent, write-gate, and approval-recovery machinery is retained for existing
records and future work. Unpausing the write gate does not override this policy.

## Follow-up

Design and implement explicitly bounded low-risk direct remediation later.
Before enabling it, establish a reviewed action boundary and demonstrate
grounding, authorization, auditability, reversibility, and honest verification
for every permitted action, with regression and deployed-environment tests.
GitOps automation remains future work. Recommendation-only operation does not
itself prove that recommendations are accurate or that the product is ready
for production.

This decision supersedes ADR 0013's permission to execute direct remediation
until those guarantees are established; its investigation and recommendation
scope remains applicable.
