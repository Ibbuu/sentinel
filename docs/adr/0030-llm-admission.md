# ADR 0030: Shared LLM admission limits

Status: Accepted (local implementation; deployed validation pending)

## Context

The deployment needs configurable LLM request-start and concurrency governance
without treating budget estimates as a hard spending cap. Sentinel must remain
available to investigate incidents if the shared admission store is unavailable.

## Decision

Rate limiting is opt-in. The operator specifies a maximum number of model-call
starts in a rolling 60-second window, a concurrency limit, and a maximum wait.
An invocation waits for admission and raises an explicit timeout if it remains
saturated. Permit acquisition is tenant-isolated and serialized in Postgres.
The leader's epoch fences admission, renewal, and release transactions.

Permits have a renewable 60-second lease so an abruptly terminated process
cannot reserve concurrency indefinitely. A running invocation attempts renewal
every 20 seconds and releases its permit after completion or cancellation.
When the database is unavailable or admission state times out, Sentinel logs
and counts the failure and allows the invocation. A confirmed stale leadership
epoch is not treated as an availability failure: it blocks admission.
Independent, opt-in Alertmanager rules report state failures and timeouts.

Admission wraps the direct planner, risk, and RCA model calls and each model
call in the Kubernetes ReAct loop. SDK-internal retries are not independently
admitted, and already-sent requests cannot be recalled.

## Consequences

This is best-effort governance, not a strict provider-side quota. Fail-open
operations, lease expiry after failed renewals, provider retries, and in-flight
requests during failover can exceed configured limits. On timeout, existing
node error handling applies; in particular, the RCA sink uses its documented
fallback. Failures are process-local counters and can be missed after restarts
or scrape gaps. Operators must independently configure and test scraping,
alert delivery, provider limits, and database availability. Real-provider and
deployed failover behavior remains unverified.
