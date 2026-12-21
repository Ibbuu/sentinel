# ADR 0023 — Durable remediation write gate

**Status:** Accepted (single-runtime prerequisite; takeover integration pending)

## Context and decision

An ambiguous external write cannot safely be retried, and stopping a process
cannot retract a request already accepted by an external system. A durable,
tenant-scoped Postgres gate therefore controls creation of new remediation
intents. Migration 0010 initializes existing tenants unpaused to preserve
single-runtime behavior; a missing gate is treated as paused and is created
paused on the first operation requiring a lock. Status reads do not create it.

Admins can pause writes and individually record their investigation of unknown
remediations. An executing or unreconciled unknown remediation prevents
unpausing. An automatic pause follows an unknown tool outcome or startup
discovery of an interrupted write. Gate changes and reconciliation records
are emitted to the transactional event outbox alongside the relevant change.

Approved decisions submitted while paused, and previously queued approved
decisions, require renewed admin confirmation after unpause. Rejections remain
dispatchable. A resume already claimed before the pause may reach automation:
it records a blocked intent and escalates without issuing a write, rather
than returning that approval to review. A pause cannot retract a request whose
intent was already committed; operators must account for such in-flight work.

## Operations and limitations

- **Run one Sentinel runtime process only.** The leadership primitive is not
  wired into runtime readiness, startup or execution. Takeover does not yet
  automatically close the gate, and multiple replicas remain unsafe.
- An admin should pause, stop and isolate the old executor, investigate each
  unresolved action and the target system, and ensure already-sent requests
  can no longer complete before recording reconciliation. A database lock or
  process shutdown alone is not external fencing.
- Use `sentinel write-gate status`, `pause`, `reconcile`, and `unpause`; the
  mutating commands require an admin identity and `--justification`.
  Reconciliation applies only to unknown actions; executing actions must finish
  or be identified as interrupted during safe, single-runtime startup.
- After unpausing, inspect held approvals and individually use
  `sentinel approvals confirm-resume` only after renewed review. Unpause does
  not automatically dispatch them.
- Apply migration 0010 before deploying this code and do not mix versions:
  older runtimes do not enforce the gate. Before downgrade, stop all runtimes,
  preserve audit records and reconcile all outstanding work. Downgrading
  removes gate state and reconciliation fields and eliminates this protection.

## References

- [ADR 0018](0018-active-standby-execution.md): active–standby target.
- [ADR 0021](0021-remediation-intent.md): guarded remediation intents.
- [ADR 0022](0022-postgres-leadership.md): advisory-lock primitive and limits.
