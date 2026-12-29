# ADR 0028 — Initial self-observability SLO indicators

**Status:** Accepted (local implementation; deployed validation pending)

## Context

P0b requires SLOs for Sentinel itself. A completed graph invocation can pause
for human input, so it is not evidence that an incident was resolved. Likewise,
a leader gauge alone does not establish that the API is reachable from outside
the deployment.

## Decision

- Define an execution-reliability SLI as estimated completed graph invocations
  divided by completed plus failed invocations over an operator-chosen window.
  Exclude cancellations from this ratio and expose them separately.
- Define an API availability SLI from samples of an independently operated
  blackbox probe through the customer-facing route. The operator chooses and
  validates the target, probe configuration, interval, and success criteria.
- Operators explicitly configure both objectives, windows, minimum graph
  volume, and minimum probe sample coverage. No product-wide numerical target
  is implied by the implementation.
- Emit no graph ratio when the minimum estimated volume is not met. Emit no
  probe ratio when data is missing, stale, insufficient, ambiguous, NaN, or
  outside the range 0 to 1; alert on that probe data condition separately.

## Consequences

- Graph completion is not an incident outcome. Probe success does not prove
  authentication, incident ingestion, or remediation works. Neither indicator
  is a launch-readiness assertion or an audit record.
- Prometheus counter extrapolation, process resets, scrape gaps, and sample
  weighting affect the results. Operators must select a probe coverage floor
  appropriate to the actual scrape interval; missing intervals are otherwise
  excluded from the average.
- The rules do not install a probe or implement error-budget burn-rate alerts.
  They require an independently operated monitoring and alerting stack and
  deployed validation before use as an operational or contractual SLO.
