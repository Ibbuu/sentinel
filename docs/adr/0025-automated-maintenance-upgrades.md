# ADR 0025 — Externally orchestrated maintenance upgrades

**Status:** Accepted (prototype implemented; deployed validation pending)

## Context

Sentinel's active–standby runtime fences database transactions, but older
versions do not necessarily honor the current fence and requests already sent
to external systems cannot be retracted. Schema compatibility across versions
has not been established. A normal rolling deployment or an automatic
database rollback is therefore not a safe upgrade policy.

## Decision

Provide an external upgrade workflow that can be run by CI/CD or an operator.
Its intended sequence is:

1. Verify the explicitly selected cluster, namespace, release, target image,
   migration credentials, and other deployment prerequisites. Require an
   operator's attestation and reference for a previously verified backup.
   The workflow does not itself verify the backup or create one.
   The workflow must establish that migration and runtime credentials address
   the same authoritative database before migration; two separately supplied
   connection strings alone are not evidence of this. The in-image preflight
   compares the database, backend address and port, and server start time over
   two live connections, checks the runtime role's RLS bypass privileges, and
   runs Alembic in the same transaction as the verified migration connection.
   This requires transactional Alembic migrations; a future migration needing
   autocommit requires a redesigned, tested procedure. This check is not an
   independent guarantee against later network redirection, split-brain, or
   changes to Secrets; deployment infrastructure must prevent those cases.
2. Obtain an exclusive, persistent upgrade lock. Concurrent cooperating
   workflows must fail closed; an interrupted run must not silently release
   a lock while its outcome is uncertain.
3. Stop every executor belonging to the release and verify that none remain
   before starting migrations. The workflow requires exclusive control over
   the workload during maintenance: another deployment, autoscaler, GitOps
   reconciler, or administrator must not restart executors concurrently.
   Any other executor sharing the database, including one in a different
   release or cluster, must also be stopped and prevented from restarting.
   A release-local Kubernetes lock cannot prove this or fence actors that
   ignore it. The initial workflow targets one dedicated Sentinel deployment
   per database and requires an operator's attestation that other executors
   are absent and external reconcilers are suspended.
4. Run migrations once with separately supplied credentials. Stop on failure;
   never automatically downgrade the schema or restore a backup.
5. Deploy the target release and check its readiness. Leadership acquisition
   still pauses the write gate. An authorized human must investigate and
   reconcile any uncertain external actions, unpause, and renew held
   approvals as required by [ADR 0024](0024-fenced-leadership-runtime.md).

On any interruption or failure, report the last completed step and leave
recovery to an explicit operator procedure. Do not automatically start an old
version after a migration may have run. Every command must target the chosen
cluster and namespace explicitly, and secrets must not appear in command-line
arguments, logs, or the chart.

## Consequences

- Maintenance upgrades interrupt API availability; no zero-downtime upgrade
  guarantee is made. Automated coordination does not prove that an external
  request has stopped or replace human reconciliation.
- Backups, external Postgres, OIDC, MCP services and secret provisioning are
  customer-operated prerequisites. Postgres leadership needs a direct or
  session-pooled connection to one authoritative primary.
- Migration and runtime database privileges need a separately tested
  deployment design. In particular, the current leader initializes the
  LangGraph checkpoint schema at startup. A local test exercises failover with
  separate non-superuser roles, but its broad test-only grants do not establish
  the least privileges or the actual deployed role's safety.
- Tenant provisioning must be addressed before accepting a custom deployment
  tenant ID: the initial migration seeds only the default tenant. Upgrades
  must not silently change the deployment's tenant identity.
- Local image and Postgres tests do not establish Kubernetes rollout safety,
  actual database-role privileges, provider compatibility or disaster
  recovery. These require explicit deployment-environment validation.
