# Kubernetes MCP servers

The recommendation-only runtime uses the read-only release of
[`containers/kubernetes-mcp-server`](https://github.com/containers/kubernetes-mcp-server)
in `sentinel-system` (ADRs 0003, 0026 and 0032).

| Release | Read-only | Toolset | RBAC | Consumed by |
|---|---|---|---|---|
| `k8s-mcp-readonly` | **yes** (`read_only=true`) | `core` | cluster-wide get/list/watch | Kubernetes investigation node |
| `k8s-mcp-write` | no | `core` | `online-boutique` namespace only | Optional legacy deployment; not used by the current runtime |

These are **written, not applied** — install them yourself when you're ready
to hand-verify `mcp/kubernetes.py` against real servers.

## Install

```bash
# Pin the chart version — resolve the current one first and record it.
helm show chart oci://ghcr.io/containers/charts/kubernetes-mcp-server

# Read-only instance
helm install k8s-mcp-readonly oci://ghcr.io/containers/charts/kubernetes-mcp-server \
  --namespace sentinel-system \
  --version <CHART_VERSION> \
  -f k8s/mcp-servers/readonly-values.yaml
kubectl apply -f k8s/mcp-servers/readonly-rbac.yaml

```

The read-only Service resolves to
`http://k8s-mcp-readonly.sentinel-system.svc.cluster.local:8080`. The MCP
endpoint is `/mcp`; `mcp/kubernetes.py` appends it. The runtime does not
construct a write client; its legacy write URL setting is retained for
compatibility but has no effect on the production graph.

## Optional namespace-scoped read access

For customers authorizing investigation of only one workload namespace,
`readonly-namespaced-rbac.yaml` is an alternative to the cluster-wide RBAC
manifest above, **not an additional grant**. Update the Role and RoleBinding
metadata namespaces to the authorized workload namespace. The binding's
subject namespace instead identifies the namespace where the MCP
ServiceAccount runs; change it only if that identity differs. Review both
identities and apply the reviewed Role and RoleBinding. Repeat only for explicitly
authorized namespaces. Do not apply `readonly-rbac.yaml` as well.

The example omits cluster-scoped node and namespace reads and Chaos Mesh
resources; some investigation tools or incidents may therefore fail or have
less evidence. Test the specific MCP chart and tool calls in the customer
environment before relying on it. Pod logs and pod definitions may contain
sensitive data even though the Role does not grant Secret reads. Restrict
endpoint access, review any additional RBAC bindings and prevent unauthorized
use of the ServiceAccount. Applying this example does **not** remove a previous
ClusterRoleBinding or any other grant; an authorized operator must inventory
and revoke unnecessary access and verify effective permissions separately.

## Optional legacy write server

The write server is **not required or used** by the current Sentinel graph.
The retained `write-values.yaml` and `write-rbac.yaml` are an explicit,
operator-managed opt-in for legacy or separate workflows, not a way to enable
Sentinel remediation. Before choosing to deploy them, review and authorize
their permissions and all access to the MCP endpoint. The Role permits reading
and modifying Secrets as well as creating and modifying workloads and other
resources in `online-boutique`; it is not least privilege for the current
recommendation-only runtime. A principal that can reach the write server may
be able to use its Kubernetes permissions independently of Sentinel's approval
flow. Namespace scope is not a substitute for endpoint authentication or
network isolation. The repository does not establish those protections.

If a separately authorized legacy deployment is genuinely required, review
the manifests and pinned chart, then install it separately:

```bash
helm install k8s-mcp-write oci://ghcr.io/containers/charts/kubernetes-mcp-server \
  --namespace sentinel-system \
  --version <CHART_VERSION> \
  -f k8s/mcp-servers/write-values.yaml
kubectl apply -f k8s/mcp-servers/write-rbac.yaml
```

Changing these instructions or upgrading Sentinel does **not** remove an
existing write release, RoleBinding, Role, ServiceAccount, or outstanding
credentials. An operator must inventory their actual installation, dependent
clients, and access bindings, reconcile any in-flight writes, and revoke or
remove unused access through an authorized change. Verify effective access
afterward; do not assume deleting one manifest revokes separately granted
permissions.

## Before you install — reconcile with the live chart

The chart's value schema can drift between versions. Diff our values against
the version you're installing and adjust if needed:

```bash
helm show values oci://ghcr.io/containers/charts/kubernetes-mcp-server --version <CHART_VERSION>
```

Points to confirm for that version:

- **read-only + toolsets** live under `config` (rendered to `config.toml`:
  `read_only`, `toolsets`). If the chart of that version expects them as CLI
  flags instead, move them to `extraArgs` (`--read-only`, `--toolsets core`).
- **`fullnameOverride`** must keep the read-only Service name
  `k8s-mcp-readonly` so it matches `config.py`.
- **`rbac.create: false`** — we bind our own roles; don't let
  the chart create its default (broader) RBAC.
- **`ingress.enabled: false`** — these are in-cluster only.

## Note on ADR 0003

ADR 0003 named "core and observability" (read-only) and "workload management"
(write) toolsets. The server has no such toolsets — its set is `config, core,
helm, kcp, kiali, kubevirt, netobserv, tekton`. `core` covers Phase 1's needs
(pods, events, logs, deployments) for both instances; the read-only vs write
distinction is carried by `read_only` + RBAC, which is where it belongs. Worth
a one-line ADR 0003 amendment.

The read-only ClusterRole still grants cluster-wide reads of the listed
resources, including pod logs; it does not grant Secret reads. Review whether
that scope and the data exposed through logs are appropriate for the customer.
Neither these manifests nor local tests prove effective cluster RBAC, eliminate
other bindings, restrict network access to the MCP endpoint, or validate the
upstream chart's behavior.
