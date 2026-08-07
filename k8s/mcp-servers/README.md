# Kubernetes MCP servers (Phase 1)

Two Helm releases of [`containers/kubernetes-mcp-server`](https://github.com/containers/kubernetes-mcp-server)
into the `sentinel-system` namespace (ADR 0003):

| Release | Read-only | Toolset | RBAC | Consumed by |
|---|---|---|---|---|
| `k8s-mcp-readonly` | **yes** (`read_only=true`) | `core` | cluster-wide get/list/watch | Kubernetes investigation node |
| `k8s-mcp-write` | no | `core` | `online-boutique` namespace only | Automation node (after approval) |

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

# Write instance
helm install k8s-mcp-write oci://ghcr.io/containers/charts/kubernetes-mcp-server \
  --namespace sentinel-system \
  --version <CHART_VERSION> \
  -f k8s/mcp-servers/write-values.yaml
kubectl apply -f k8s/mcp-servers/write-rbac.yaml
```

The Services resolve to the URLs `config.py` defaults to:
`http://k8s-mcp-readonly.sentinel-system.svc.cluster.local:8080` and
`…k8s-mcp-write…:8080`. The MCP endpoint is the `/mcp` path (streamable HTTP);
`mcp/kubernetes.py` appends it.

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
- **`fullnameOverride`** must keep the Service names `k8s-mcp-readonly` /
  `k8s-mcp-write` so they match `config.py`.
- **`rbac.create: false`** — we bind our own least-privilege roles; don't let
  the chart create its default (broader) RBAC.
- **`ingress.enabled: false`** — these are in-cluster only.

## Note on ADR 0003

ADR 0003 named "core and observability" (read-only) and "workload management"
(write) toolsets. The server has no such toolsets — its set is `config, core,
helm, kcp, kiali, kubevirt, netobserv, tekton`. `core` covers Phase 1's needs
(pods, events, logs, deployments) for both instances; the read-only vs write
distinction is carried by `read_only` + RBAC, which is where it belongs. Worth
a one-line ADR 0003 amendment.
