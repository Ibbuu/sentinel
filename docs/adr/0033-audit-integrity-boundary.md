# ADR 0033: Independently checkpointed audit trail

Status: Accepted (opt-in runtime implementation; deployed validation pending)

## Context

Sentinel needs evidence of operator decisions and eventual automated actions.
The existing event outbox records many, but not all, state transitions. Its
retention job archives and deletes events, and neither the database nor those
archives independently proves that a privileged operator did not rewrite or
truncate the history.

## Decision

Introduce a tenant-isolated, tamper-evident audit record of protected
operations. A protected state change and its audit record must commit in the
same transaction; a failed audit write must roll back that change. External
side effects require their own intent, outcome and reconciliation records, not
an assumption that a database transaction can atomically include a Kubernetes
or HTTP request. Coverage must be established for existing operations and
future automated actions before those actions are enabled.

Use an independently operated customer audit collector over authenticated
HTTPS to receive integrity checkpoints. The collector and its retained
checkpoints must be independently administered and protected against
modification or deletion; a second table in the same database is not an
independent anchor. Define a Sentinel collector contract and an offline
reference/test implementation rather than assume compatibility with an
unspecified third-party API. Neither is implemented by this decision.

Allow a maximum of **60 seconds** of uncheckpointed audit activity. If
independently acknowledged checkpoints fall behind that bound, block protected
state changes until healthy checkpointing resumes; read-only operations should
remain available. Startup must not claim audit protection merely because the
local database is reachable. The implementation must account for collector
outages, retries, duplicate acknowledgements, process crashes, leader
takeovers, and failures between local commits and remote acknowledgements.
It must not claim instantaneous protection of activity that has not yet been
independently checkpointed.

## ## Implementation status

The opt-in runtime implements stream reconciliation, bounded-lag checks,
transactional event conversion, checkpoint dispatch, metrics and startup
pre-enrollment checks. A local Docker collector provides SQLite-backed
checkpoint storage and credential rotation. Postgres migrations provide
tenant-isolated retention and archive metadata. The complete independent
collector deployment, customer role grants, retention custody and real recovery
drill remain deployment obligations.

This decision has an availability cost: a collector outage eventually blocks
protected operations. The 60-second bound is an initial operator-visible
policy, not proof that the collector is independently administered or retaining
data correctly. Local tests must exercise the failure boundary using a fake
collector; deployed tests must verify real access controls, retention,
failover, recovery, and alerting. Existing historical events cannot
retroactively gain independent integrity guarantees.

The current event additions for approval submissions, resume confirmations
and attachment registrations improve atomic recording only. They are not a
tamper-evident ledger and do not implement external checkpointing or
fail-closed coverage for all protected operations. Their retention remains
governed by the existing event-retention process until a separate audit
retention design is implemented.
