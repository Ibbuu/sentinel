# P0c verification

P0c has four independently verifiable surfaces. Live customer deployment checks
remain separate and cannot be claimed from repository tests.

## Credential posture

- The production Kubernetes graph constructs only the read-only MCP client.
- The cluster-wide read-only manifest grants get/list/watch only and no Secret,
  node log or cluster write permissions.
- The namespace example is isolated and does not revoke existing bindings.
- Sentinel runtime secrets remain customer-provisioned Kubernetes Secrets.
- The local collector supports bearer credential revocation and rotation.
- The Docker collector image runs read-only, unprivileged and as a non-root
  user. It does not verify customer cluster RBAC or KMS custody.

Customer verification still required: effective cluster bindings, Secret
rotation, workload identity, MCP endpoint authentication/network policy,
database role privileges and credential revocation.

## Audit integrity

- Canonical audit records use a versioned domain-separated digest chain.
- Audit rows and protected domain changes commit in the same transaction.
- Stream identity, acknowledgment, sequence and canonical bytes are checked.
- Opt-in startup reconciles an independently pre-enrolled collector before
  serving traffic.
- A 60-second uncheckpointed backlog fails protected mutations.
- The Docker collector durably accepts ordered checkpoints, exact duplicates,
  current-head reads and nonce-bound reads.
- The Docker TLS proxy was locally validated for loopback HTTPS, bearer
  authentication, wrong-credential rejection and exact head delivery.
- Retention and archive metadata are tenant-isolated and protected by RLS.
- No audit-row deletion is implemented automatically.

Customer verification still required: independent collector custody,
collector retention/immutability, TLS trust, real backup restoration and
every external side-effect outcome.

## Promotion

- The GHCR workflow is manual and separates validation from publication.
- Publication waits on the `production` GitHub Environment.
- Images use provenance and SBOM output and are pushed with immutable tags.
- Helm and Python validation run before publication.

Repository organization verification still required: required reviewers,
prevent-self-review, deployment branch policy, branch protection, signing
policy, vulnerability policy, registry retention and customer mirror policy.

## Disaster recovery

- The maintenance coordinator has lock and migration preflight coverage.
- The restore runbook requires stopped executors and independent backups.
- Disposable Postgres snapshot drills verify replay and stale snapshot rejection.
- No automatic database rollback, stale-lock clearing or external replay exists.

Customer verification still required: actual restore from the backup system,
collector restore, role and RLS validation, cluster fencing, external-action
reconciliation and evidence of successful recovery objectives.
