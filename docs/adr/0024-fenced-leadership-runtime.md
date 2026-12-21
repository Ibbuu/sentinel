# ADR 0024 — Fenced leader runtime and conservative acquisition

**Status:** Accepted (local validation; deployed HA validation pending)

## Context

The advisory lock of [ADR 0022](0022-postgres-leadership.md) is held on a
dedicated connection. Losing that session does not close an older process's
other database connections; monitoring and cancellation cannot alone prevent
a stale transaction from unpausing remediation or writing a checkpoint.

## Decision

Migration 0011 creates a tenant-scoped leadership epoch with forced RLS. A
lock holder advances it using the same Postgres session that owns its advisory
lock. Every transaction opened by a leader's SQLAlchemy session factory takes
a shared lock on the epoch row and validates the leader token; its lock lasts
through commit or rollback. The successor's epoch update takes a conflicting
row lock, waits for earlier fenced transactions, and makes later transactions
using older tokens fail. The LangGraph Postgres saver uses the same protocol
on its own connection and in the transaction containing checkpoint operations.
The event relay uses the fenced session factory.

Each leadership acquisition pauses remediation and emits an audit event before
checkpoint setup, startup reconciliation, work dispatch, or API admission.
This includes **clean restarts**, rather than trusting a clean-shutdown marker.
Only after recovery does the leader become ready. Standbys remain live but
unready and reject direct `/v1/` requests. On leadership loss or shutdown,
admission closes and local request, graph, relay and dispatcher tasks are
cancelled and drained before voluntary release of a still-held lock.

Checkpoint schema setup uses the lock-owning session itself, because some
LangGraph migrations require autocommit. The fenced saver overrides a private
cursor hook of the pinned `langgraph-checkpoint-postgres` dependency; changing
that dependency requires verifying all checkpoint operations still enter the
fenced transaction and testing upgrades.

## Operations and limitations

- **A lock and an epoch do not fence external systems.** A request already
  sent can still complete after leadership loss or a gate pause. Before
  unpausing, an admin must verify the old executor is stopped, investigate and
  reconcile uncertain actions, and ensure outstanding external requests can no
  longer take effect. Reconfirm held approvals individually. See
  [ADR 0023](0023-remediation-write-gate.md).
- All replicas for a tenant must use the same authoritative Postgres database
  and tenant ID. The leadership connection must be direct or session-pooled,
  **not transaction-pooled**. Split-brain Postgres primaries are not fenced by
  this protocol. The application role needs access to the new epoch table.
- Apply migrations through 0011 before running this code; stop older replicas
  before starting it. Old binaries do not honor epochs and cannot safely be
  mixed with this version. Stop all executors before downgrading or restoring
  an older database backup: a reset epoch could make an old token valid again.
- A long-running fenced transaction delays epoch advancement and takeover.
  Cancellation, network failure or a stuck external subscriber may delay
  cleanup; do not treat a timeout as proof an external operation stopped.
- Local Postgres tests cover fencing, process termination, request and graph
  cancellation, checkpoint operations, and gate pause. This does not validate
  cluster routing, production database roles, rolling upgrades, deployment
  health probes, or real external in-flight behavior. Deployed HA remains
  unverified.

## References

- [ADR 0018](0018-active-standby-execution.md): active–standby execution.
- [ADR 0022](0022-postgres-leadership.md): advisory-lock selection.
- [ADR 0023](0023-remediation-write-gate.md): remediation gate and operations.
