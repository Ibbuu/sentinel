# ADR 0018 — Active–standby incident execution

**Status:** Accepted (P0b design; implementation pending)

## Context

Sentinel's runtime schedules incident starts and approval resumes as
in-process tasks. Its startup scan assumes no other process is running an
incident. Running multiple replicas as they are today can lose accepted work,
race approval decisions, or incorrectly fail another replica's active incident.
The remediation tool call also happens before its outcome is recorded, so
a process failure can leave an external write's outcome unknown.

## Decision

The first HA deployment will use one active executor and at least one standby.
Only the active replica receives API traffic. A failover may temporarily make
the API unavailable.

Before multi-replica operation is enabled, implementation must provide:

- Durable acceptance of incident starts and approval decisions, with atomic
  decision claims, tenant isolation, and recovery that does not mistake live
  work for an orphan.
- Leadership-aware readiness, request admission, startup recovery, and
  shutdown. A process must stop accepting work and cancel its work when it
  loses leadership, while recognizing that cancellation cannot retract a
  request already sent to an external system.
- A durable record of remediation intent before an external write, and
  explicit handling for an unknown outcome. An uncertain action is never
  automatically repeated.
- After unclean failover, remediation writes remain paused until an authorized
  operator verifies the previous executor is stopped and reconciles uncertain
  actions. Operational procedures must also account for external requests
  already accepted or still in flight; stopping the process alone cannot prove
  they will not take effect later.
- Tests covering concurrent ingestion and decisions, crashes at persistence and
  execution boundaries, loss of leadership, and recovery. Cluster-level
  failover and rollout tests are required before claiming deployed HA.

Leader election or a database lock alone is not fencing for external systems
and does not provide exactly-once side effects. The outbox likewise provides
retryable delivery, not exactly-once delivery.

## Alternatives

Active–active execution would allow multiple workers to process independent
incidents, but requires per-incident ownership and more concurrency and
recovery machinery. It remains a possible later evolution. A single replica
is simpler but does not provide executor failover.

## Consequences

Active–standby reduces initial coordination complexity at the expense of
throughput and failover availability. Conservative recovery can require human
intervention. This decision does not itself implement HA or close P0a's
outstanding real-provider and deployed-role verification.

## References

- [ADR 0006](0006-approval-interrupt-mechanics.md) and
  [ADR 0007](0007-ingestion-idempotency-and-resume-flag.md): existing
  single-process approval and startup-recovery behavior. Their affected
  mechanics must be superseded when HA recovery is implemented.
- [Kubernetes client-go leader election](https://pkg.go.dev/k8s.io/client-go/tools/leaderelection):
  leader election does not guarantee fencing.
