# Maintenance upgrade workflow (experimental)

The external coordinator implements the maintenance sequence in
[ADR 0025](adr/0025-automated-maintenance-upgrades.md). It has local automated
tests, including CLI sequencing with real Helm rendering and simulated
Kubernetes responses, but has **not** been validated against a Kubernetes
cluster. Do not treat it as a production-ready upgrade or disaster-recovery
procedure.

## Prerequisites

- One dedicated Sentinel deployment per database. Confirm all other executors
  sharing it are stopped and cannot restart, including in other clusters.
  Suspend GitOps, autoscaling, and any other actor that could change the
  deployment or its Secrets until maintenance is complete. Kubernetes pod
  disappearance alone does not prove a process on an unreachable node has
  stopped; independently fence or verify any such node before proceeding.
- Create and independently verify a database backup. The coordinator records
  the supplied opaque backup reference but **does not create or verify it**.
- Supply an explicit kubeconfig file, context, expected HTTPS API server URL,
  namespace and namespace UID. The file must contain a working configuration
  for both `kubectl` and Helm; certificate verification must remain enabled.
  The coordinator detects changes to that kubeconfig file, but cannot detect
  changes in external credential plugins, CA files, or DNS.
- Use a trusted, locally available copy of the Sentinel chart and a values
  file without credentials. Supply a published, immutable image digest.
  Chart and values changes during the run abort the workflow. The target image
  must include `sentinel.maintenance.migrate`; image signatures and image
  availability are not verified by the coordinator.
- Pre-provision distinct migration and runtime Secrets in the namespace, each
  with a `url` key containing a `postgresql+psycopg://` URL. The migration
  role needs schema-migration privileges. The runtime role and its inherited
  memberships must not bypass RLS. The application and migration connections
  must reach the same writable Postgres backend and use the same effective
  schema search path. The preflight compares these at migration time; later
  role or schema changes must be controlled separately. Direct or session-pooled
  connectivity is required for application leadership. Actual role grants,
  connectivity, certificate trust, OIDC, MCP services, image pull permissions,
  and workload identity remain deployment-specific verification items.
- Supply the chart's other required non-secret values and Secrets, including
  its LLM key and OIDC admin group. Set an explicit unique `config.tenantId`
  and `config.tenantName`: fresh deployments require a custom UUID, while
  existing default-tenant deployments must retain their current identity.
  The migration binds the identity transactionally and later runs fail if it
  changes; automatic tenant migration is not supported. The runtime checks the
  binding at startup. The database must grant the runtime role read access to
  `deployment_identity`, but not modification privileges on that table.
  The dormant legacy seed remains in new databases and is not the active tenant.
  Actual runtime-role privileges must still be independently verified.
  Two replicas require two eligible nodes.
  The coordinator rejects an HPA targeting the Sentinel Deployment but cannot
  prevent other actors or controllers from changing it.
- The operator needs rights to read namespace metadata and Secrets, inspect
  HPAs and Pods, manage the release's ConfigMap lock and migration Jobs, and
  install or upgrade the Helm release. Access to Secrets is sensitive.

## Run

From `agents`, with the project's Python dependencies, Helm and kubectl
installed, run the following with values explicitly replaced for the
authorized environment. **Do not place passwords or tokens in arguments or
the values file.**

```powershell
python -m sentinel.maintenance.upgrade `
  --kubeconfig C:\secure\kubeconfig --context approved-context `
  --expected-server https://cluster.example:6443 `
  --namespace sentinel-system --namespace-uid approved-namespace-uid `
  --release sentinel --chart ..\k8s\sentinel --values C:\secure\sentinel-values.yaml `
  --repository registry.example/sentinel --digest sha256:<64-lowercase-hex-digits> `
  --runtime-secret sentinel-runtime-db --migration-secret sentinel-migration-db `
  --backup-reference backup-identifier `
  --attest-verified-backup --attest-dedicated-database --attest-reconcilers-suspended
```

The coordinator acquires `<release>-sentinel-upgrade`, installs/upgrades the
release with zero replicas, waits for the Deployment controller to observe the
new generation and for its selected Pods to disappear, then creates a
uniquely named migration Job. It checks that both database Secrets have not
changed, starts two replicas, and waits for one ready leader and one running
standby whose container has passed its startup probe. This does not prove that
the standby can acquire leadership or that service routing works. It
deliberately does not use `helm --wait`, because a healthy
standby is unready. A completed lock is retained and can be acquired by a
later run using a Kubernetes resource-version conditional update. Helm uses
`--reset-values`: the supplied values file, rather than settings retained from a
previous release, is authoritative. Migration Jobs are retained for audit and
must be cleaned up separately under the deployment's retention policy.

**Direct remediation is disabled**, including after a write-gate unpause
([ADR 0026](adr/0026-recommendation-only-remediation.md)). A successful
upgrade does not unpause the write gate. Confirm the old
executor and outstanding external requests can no longer act, investigate
uncertain actions, reconcile the write gate and review held approvals under
[ADR 0024](adr/0024-fenced-leadership-runtime.md).

## Interruption or failure

If failure occurs after lock acquisition, the lock remains `running` with its
most recently recorded phase. Do not
blindly retry, delete the lock, resume reconcilers, roll back the chart, or
restore an older database while any executor or migration Job may still run.
First inspect the lock, Deployment, Pods, Helm release and migration Job in
the explicitly confirmed context and namespace. The Job may still be
running after a client timeout; Job logs can contain sensitive connection
information and must be inspected through an authorized secure channel.

Determine whether migration committed and whether any executor or external
request remains active. Independently fence uncertain processes, preserve
audit evidence, and decide a forward-recovery or backup-restoration procedure
appropriate to the actual schema. Stop **all** executors before restoring
an older database or deploying code that does not honor the current epoch
fence. Only after the outcome is resolved should an authorized operator
remove or repair the lock and start a new controlled run. Automated rollback,
backup restoration and stale-lock clearing are intentionally not provided.

The lock serializes cooperating runs for one release; it cannot fence
administrators, other releases, another cluster, or direct database changes.
