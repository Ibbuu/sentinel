# ADR 0021 — Durable remediation intent and unknown outcomes

**Status:** Accepted (single-replica prerequisite for P0b)

## Context

The automation node previously sent the Kubernetes write before persisting a
remediation row. A crash or lost response could therefore leave an invisible
write and allow a repeated execution. An exception is not proof that the
external system did not apply the request.

## Decision

Migration 0009 adds a nullable intent guard to `remediations` and a partial
unique index for guarded rows. Before invoking a write tool, automation commits
an `executing` remediation intent. Each approval can create at most one guarded
intent for its tenant; repeated invocations reuse it rather than send a second
write. Existing unguarded rows are not retroactively made safe to replay.

An exception or explicit error result from the write tool is recorded as
`unknown`, not as proof of failure. The graph skips verification and further
automated remediation and escalates the incident. It does not interpret a
previous verification as evidence that the ambiguous write succeeded. If the
process stops before recording the result, the next startup changes executing
intents to unknown, emits a remediation event, and escalates any still-open
incident. These changes occur in the same transaction. The operator must
investigate the external system; no automatic replay is permitted.

Tool discovery happens before intent creation and cannot itself perform a
remediation. A missing tool is a known no-write failure. A successful response
is a response from the tool, not a guarantee of lasting recovery; verification
remains separate. An unrecognized error encoded as ordinary success-shaped
tool content cannot be reliably classified and remains a limitation.

## Operational considerations

- **Run one Sentinel runtime process only.** Startup reconciliation is not
  leader-aware. Leadership, the global post-failover write pause, operator
  reconciliation workflow and deployed failover tests remain outstanding.
- Deploy migration 0009 before the new application. Do not mix old and new
  versions: old processes do not respect the intent guard.
- Before downgrade, stop the runtime and reconcile all guarded intents,
  particularly `executing` and `unknown`. Removing the guard removes the
  replay protection; earlier writes have no guard.
- Intent persistence does not fence an external request already sent. An
  unknown result requires investigation and must never be treated as proof
  that a request did not execute.

## References

- [ADR 0018](0018-active-standby-execution.md): active–standby safety target.
- [ADR 0020](0020-durable-approval-dispatch.md): durable approval submission.
