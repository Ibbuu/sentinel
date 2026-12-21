# ADR 0019 — Durable incident-start dispatch

**Status:** Accepted (single-replica prerequisite for P0b)

## Context

The ingester previously committed an incident before scheduling its graph
run in memory. A process failure in between could leave accepted work
unscheduled. ADR 0007's startup reconciliation treated every nonterminal
incident without a pending approval as orphaned, including such work.

## Decision

Migration 0007 adds nullable `incidents.start_dispatch`. New ingested
incidents store `queued` in the same transaction as the incident, its report,
and its events. Existing rows remain null and retain their prior recovery
behavior. A dispatcher atomically changes `queued` to `claimed` before
starting the graph. The original ingest callback, startup recovery, and a
periodic dispatcher may all attempt the claim, but only one can succeed.

On startup, unclaimed queued incidents are excluded from orphan reconciliation
and are dispatched using their stored trigger. Claimed starts are not
automatically replayed: the process may have started the graph before failing.
Existing orphan reconciliation still marks a claimed incident without a
pending approval as failed. Pending approvals still follow ADR 0007's
operator-driven resume behavior.

This supersedes only ADR 0007's treatment of unclaimed queued incidents.
It does not make approval decisions durable, fence external writes, or make
the current process-blind startup scan safe with multiple replicas.

## Operational considerations

- Continue to run exactly one Sentinel runtime process. Leader election,
  active-only routing, safe remediation failover and the other requirements of
  ADR 0018 are not yet implemented.
- Deploy migration 0007 before the new application. Do not mix old and new
  application versions: old processes neither dispatch queued starts nor
  exclude them from orphan reconciliation.
- Before downgrading the application or migration, stop the runtime and
  explicitly reconcile any queued starts. Dropping the column loses their
  dispatch state. A claimed start may have executed even if its incident is
  later marked failed; investigate rather than blindly repeat it.
- If an immediate scheduling attempt fails after the incident transaction
  commits, the request can report an error while the periodic dispatcher later
  starts the incident. Clients should use the existing fingerprint-based
  deduplication on retry.

## References

- [ADR 0007](0007-ingestion-idempotency-and-resume-flag.md): ingestion and
  original startup reconciliation.
- [ADR 0018](0018-active-standby-execution.md): active–standby target and its
  external-write safety requirements.
