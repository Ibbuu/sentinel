# ADR 0022 — Postgres advisory-lock leadership

**Status:** Accepted (coordination primitive implemented; HA integration pending)

## Context

ADR 0018 selects active–standby execution. Coordination must work with
Sentinel's required Postgres dependency and be testable locally before a
customer cluster is available. The alternative considered was Kubernetes
Lease election, which needs Lease API access and RBAC, an integration with
correct conditional-update semantics, and cluster-specific validation.

## Decision

Use a session-level Postgres advisory lock on a dedicated, monitored
connection for each tenant. Lock keys are derived deterministically from the
tenant identity and are scoped by Postgres's database-level advisory-lock
namespace. A collision would conservatively block an unrelated deployment
sharing the same database; it must not permit two holders of the same key.

The connection must be direct or use session pooling. PgBouncer transaction
pooling does not support session advisory locks. The application must treat
probe failure, probe timeout, cancellation, and unexpected monitor failure as
leadership loss. It must close request admission, stop dispatch, cancel and
drain local work, and retain the lock until the shutdown sequence is safe.
If another process can acquire the lock before the old process has stopped,
external writes still require the failover pause and operator reconciliation
of ADR 0018.

The included coordination primitive is **not wired into the runtime** and
does not enable HA. Future integration must persist and enforce the global
post-takeover write pause, guard request admission and startup reconciliation,
define shutdown and failover semantics, and verify real multi-process behavior.
An advisory lock does not fence an already-sent external request. Loss of
database connectivity or database failover must never be treated as proof
that a write did not happen.

## Consequences

- Postgres availability and timely detection of a lost session affect
  leadership and failover. A half-open session can delay takeover until the
  server detects its termination.
- Standby replicas must remain live but unready, and direct requests to them
  must not bypass readiness. Readiness alone is not admission control.
- Deployment configuration must reject or clearly document transaction
  poolers for the leadership connection and must not silently fall back.
- Validate lock contention, termination, timeout and reconnection locally, then
  test the complete lifecycle and rolling deployment on the target cluster.

## References

- [Postgres advisory locks](https://www.postgresql.org/docs/current/explicit-locking.html#ADVISORY-LOCKS)
- [PgBouncer feature compatibility](https://www.pgbouncer.org/features.html)
- [Kubernetes leader election and fencing](https://pkg.go.dev/k8s.io/client-go/tools/leaderelection)
