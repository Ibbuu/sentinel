# Disaster recovery (draft; deployed validation outstanding)

This runbook describes a conservative recovery boundary, not a validated
production restoration procedure. Sentinel's audit ledger and collector
dispatcher are opt-in runtime components, but **deployed independent collection,
collector retention and customer restore validation are not complete**. The
customer must define and test concrete backup and restore commands for their
Postgres provider, Kubernetes environment, independent collector, credentials,
and artifact registry. Do not treat successful local tests as a recovery
readiness or compliance claim.

## Preparation

- Assign incident command, database, cluster, collector and security owners.
  Record approved recovery objectives, escalation contacts, and an external
  evidence location. No recovery time or data-loss objective is assumed here.
- Back up the entire Sentinel database consistently, including the Alembic
  schema version, tenant identity, leadership and write-gate state, audit
  tables, outbox, and LangGraph checkpoints. Confirm whether the deployment
  stores any required state outside that database. Record the image digest,
  chart version, non-secret values and dependencies needed for restoration.
- Independently protect and verify backups, encryption keys, credentials and
  collector checkpoints. Test restoration to an isolated environment, verify
  role grants and RLS, and keep evidence of the result. An operator-supplied
  backup reference alone is not evidence that a backup is restorable.
- The collector is operated and administered independently. Record its tenant
  and stream enrollment and retain its checkpoints independently of Sentinel
  backups. A database backup is not a backup of the external collector.
  Do not auto-recreate, reset, or replace a missing enrollment.
- Identify how to fence all executors, including other clusters, unreachable
  nodes, old releases, scheduled jobs and external reconcilers. Identify
  in-flight external requests that may have an uncertain outcome. Preserve the
  operator access needed to investigate while preventing writes.

## Recovery sequence

1. Declare the incident, preserve relevant logs and checkpoint evidence, and
   identify the authoritative database, tenant, stream and collector. Record
   the last known successful backup and the external collector's current head.
   Never assume two empty stores represent a new installation.
2. Stop and independently fence **all** old executors and migrations. Suspend
   autoscalers, GitOps and other controllers that could restart them. A stopped
   or unreachable pod does not by itself prove a process or request has stopped.
   Do not restore into a database reachable by an active executor.
3. Restore a verified backup into an isolated database under a new, explicit
   target identity. Do not overwrite the only surviving copy. Preserve the
   original backup, logs and collector state. Verify database integrity, tenant
   identity, schema compatibility, roles, RLS and the matching image/chart
   before considering any migration. Do not automatically downgrade or start
   an old binary against a newer schema.
4. Independently retrieve the authenticated **current** head for the expected
   tenant and stream, then compare the entire restored ledger with it. An
   external head ahead of the restored ledger, a changed stream, missing
   enrollment, conflicting head, corrupted chain, or local acknowledgement ahead
   of the collector requires investigation and an explicitly authorized
   recovery decision. Do not discard, rewrite, or re-enroll evidence to make
   the comparison pass. A matching older head is not sufficient if it is not
   the collector's current head.
5. If the external head is present in the restored chain but ahead of local
   acknowledgement, an exact replay can account for a lost acknowledgement.
   If the restored chain has later unanchored records, examine their origin and
   age before replay. A successful comparison alone does not establish that the
   data contains every action or authorize automatic replay after disaster.
   The experimental dispatcher retries exact checkpoints; production recovery,
   replay authorization and audit startup enforcement remain unimplemented.
6. Investigate uncertain external effects and the state of queued starts,
   approvals, outbox deliveries and write-gate records. Follow
   [maintenance recovery](maintenance-upgrades.md) and
   [ADR 0024](adr/0024-fenced-leadership-runtime.md); do not automatically
   replay external effects or unpause the write gate. Direct remediation remains
   disabled under [ADR 0026](adr/0026-recommendation-only-remediation.md).
7. Only authorized owners may reconnect the isolated target to customer
   services and resume the controlled deployment after all prerequisites and
   independent checks succeed. Verify service routing, authentication, tenant
   isolation, leadership failover, alerting, collector delivery and application
   behavior in the actual deployment. Record residual uncertainty and retain
   the recovery evidence.

If any prerequisite cannot be proven, stop and escalate. The existing
maintenance coordinator is not a restore tool and does not fence another
cluster, validate backups, or reconcile collector state.

## Local drill and limitations

The integration test `sentinel/tests/integration/test_audit_restore_drill.py`
creates two disposable databases on the test Postgres instance and makes a
snapshot with `CREATE DATABASE ... TEMPLATE` while the source has no open
connections. It checks that an exact collector acknowledgement replay succeeds
and that a snapshot missing an externally checkpointed record is rejected.
Run it only against a disposable Postgres server, for example from `agents`:

```powershell
pytest -m integration sentinel\tests\integration\test_audit_restore_drill.py
```

The test uses an in-memory collector test double and superuser test database.
It does not exercise a backup product, independent durable collector, roles
and RLS under customer credentials, external side effects, cluster fencing,
Kubernetes restart, production audit enforcement, secrets or storage recovery.
Production readiness requires a customer-environment restore drill with
independently verified evidence, including these boundaries.
