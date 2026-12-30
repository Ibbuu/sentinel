# ADR 0034: Independent Critic and Golden Evaluation Gate

Status: Accepted (local implementation; live-provider validation pending)

## Context

Risk assessment already enforces structural JSON, evidence grounding and
real-tool validation. Those guards can reject an invalid action, but they do
not independently review whether the diagnosis and human recommendation are
sensible, scoped and conservative before the incident reaches the operator.

The existing `-m eval` suite requires a configured real provider and network
access. It is useful for live quality measurement, but it is not an offline
release gate.

## Decision

Add a LangGraph `critic` node after the risk node for new, non-legacy incidents.
The critic is independent of the risk-draft prompt and receives bounded evidence
plus the draft hypothesis, recommendation and optional action metadata. It may
accept, revise or escalate. Revision is limited to evidence-backed hypothesis,
recommendation and action-input changes. A critic transport, parsing or model
failure fails closed to escalation.

Legacy approved/rejected checkpoints keep their existing routing and must not
be reinterpreted as a new direct action. The recommendation-only graph remains
unchanged for customer write behavior.

Add an offline golden-evaluation harness with fixed scenarios for grounding,
revisions and destructive-scope escalation. The golden gate requires every
scenario to pass and must run on every release candidate. The existing
provider-backed eval tier remains opt-in for live quality measurement and
cannot substitute for golden coverage.

No live provider, cluster or AWS call is required for the local Critic or
golden gate. Deployed provider behavior, model drift, MCP grounding and
cluster evidence remain validation obligations.

## Consequences

The Critic adds latency and a second model call for new incidents. It does not
replace verification, hard grounding, audit records or human approval.
Critic output is bounded and persisted only in graph state plus a typed audit
event. Failure to obtain a valid review escalates rather than approving or
automating. The golden gate will block releases on capability regression.
