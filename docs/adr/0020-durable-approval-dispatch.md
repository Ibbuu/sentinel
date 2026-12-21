# ADR 0020 — Durable approval submission and dispatch

**Status:** Accepted (single-replica prerequisite for P0b)

## Context

The approval API previously checked a pending row and scheduled a graph resume
in memory. Two concurrent requests could both pass the check, and a process
failure before the risk node recorded the decision could lose an accepted
decision. An approval row can also exist before its graph interrupt has been
checkpointed.

## Decision

Migration 0008 adds a submitted decision, submission timestamp and resume
dispatch status to `approvals`. The API atomically accepts only the first
decision and returns `202` after it commits. The request remains visible on
the approval until the risk node records the decision and emits the existing
approval event. A `202` means accepted, not executed.

While the process is running, a dispatcher waits for the matching approval
interrupt to appear in the checkpointer and for the incident's current graph
task to finish. It then atomically changes `queued` to `claimed` before
starting the resume. If dispatch fails before the claim, the decision remains
queued for retry. A `claimed` resume is never automatically retried: the
graph may have progressed or sent an external write.

At every startup, including clean restarts, undecided `queued` submissions
become `review` rather than resuming automatically. An admin may confirm a
review-state resume via `sentinel approvals confirm-resume ID
--justification "..."`, or `POST /v1/approvals/{id}/resume` with a
`justification` body. The confirmation identity, explanation and timestamp
are persisted. Before confirming, the admin must establish that any former
executor is stopped and reconcile requests it may already have sent; stopping
a process alone does not prove an external request cannot still take effect.
The confirmation cannot retry a `claimed` resume. Claimed-but-undecided
approvals require manual investigation and reconciliation; there is no
automatic reset or retry control.

Approval API output includes `decision_request`, `decision_submitted_at`,
`resume_dispatch` and confirmation details. The pending CLI displays the
dispatch status. A queued decision without its matching checkpoint remains
queued and must be investigated if the checkpoint never appears.

This supersedes ADR 0006's decision-persistence timing and ADR 0007's
startup behavior only for submitted decisions. Undecided approvals still
require an operator decision. The risk node continues to record the final
decision and its event when the graph resumes.

## Operational considerations

- **Run exactly one Sentinel runtime process.** Leadership, a global
  post-failover write pause, fencing, and safe active–standby takeover are
  not implemented. This change alone does not make multiple replicas safe.
- Deploy migration 0008 before the new application. Do not mix old and new
  runtime versions: old processes do not honor submitted-decision claims or
  the review state.
- Before downgrading, stop the runtime and reconcile all submitted decisions,
  including queued, review and claimed states. Downgrading drops their
  submission and confirmation records.
- Admin confirmation is an attestation, not automatic proof of fencing. The
  external action may still have an unknown outcome and must not be blindly
  replayed.

## References

- [ADR 0006](0006-approval-interrupt-mechanics.md): approval interrupt mechanics.
- [ADR 0007](0007-ingestion-idempotency-and-resume-flag.md): startup recovery.
- [ADR 0018](0018-active-standby-execution.md): active–standby target.
