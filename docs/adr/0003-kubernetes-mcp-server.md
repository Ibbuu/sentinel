# ADR 0003 — Kubernetes MCP server: `containers/kubernetes-mcp-server`

**Status:** Accepted (Phase 1)
**Date:** 2026-08
**Amended:** 2026-08 (during chunk 3) — the toolset names
`"observability"` and `"workload management"` named in the original
*Implementation notes* don't exist on the server. Real correction: Phase
1 uses the `core` toolset for both instances, with the read-only vs.
write distinction enforced by the `--read-only` server flag alone. The
per-instance modular-toolset story from the original decision degrades
to "flag-only" for Phase 1 and is re-evaluated when/if the upstream
server exposes finer-grained toolsets. See the *Amendment (toolset
reality check)* section below.

## Context

Phase 1's walking skeleton replaces the mocked cluster tools in
`agents/phase0_*` with real Kubernetes API access via an MCP server. This
server is used by:

- The Kubernetes agent, for investigation (list/describe/log operations
  against Online Boutique) and for approved-write remediation (restart,
  scale, patch, delete).
- The Automation agent, for the same write operations, gated by the Risk &
  Approval agent's approval flow.
- Later phases: the same server also manages Chaos Mesh fault-injection
  resources, since those are just Kubernetes CRDs (no separate integration
  needed).

The choice matters because the MCP server determines the tool surface every
Kubernetes-touching agent sees. It's the boundary between "agent code" and
"cluster." Getting it wrong means either an underpowered agent (can't do
what it needs) or a dangerous one (too much capability, insufficient guard
rails). The user requirement, stated explicitly: "completely feature rich."

## Decision

Adopt **`containers/kubernetes-mcp-server`** (Red Hat–originated, now under
the Containers org, distributed via `oci://ghcr.io/containers/charts/kubernetes-mcp-server`).

Run in **read-only mode by default** for the Kubernetes agent. A separate,
write-scoped instance is bound to the Automation agent only, gated by the
Risk & Approval agent's approval flow. Two instances instead of one flag
because the honest way to enforce read-only-by-default is at the server
boundary, not at the caller.

## Options considered

| Option | Language | Deps | Feature-richness | Enterprise features | Governance |
|---|---|---|---|---|---|
| **`containers/kubernetes-mcp-server`** (chosen) | Go, native binary | None (talks directly to K8s API) | CRUD on any K8s resource including CRDs, Helm operations, `--read-only` flag, modular toolsets, multi-cluster via kubeconfig | OAuth/OIDC + Keycloak Token Exchange, RBAC-scoped ServiceAccounts, official Helm chart, OpenTelemetry-ready, `/stats` endpoint | CNCF Slack channel, active security maintenance, 1,500 stars, Red Hat origin |
| `kubectl-mcp-server` | Python | `kubectl` binary on PATH | 253 tools — very broad but the surface is coarser (many wrap the same kubectl subcommand) | Basic; wraps `kubectl` so its RBAC = your kubeconfig's RBAC | 877 stars, community project |
| `Flux159/mcp-server-kubernetes` | Node.js | `helm` on PATH for Helm ops | CRUD + Helm, `ALLOW_ONLY_NON_DESTRUCTIVE_TOOLS` env var for read-only | Kubeconfig loading from multiple sources; no built-in OAuth/OIDC | Community project, integrates cleanly with Claude Code |

Why the top pick wins on the criteria that actually matter here:

- **No `kubectl`/`helm` binary dependency.** Server pods stay minimal; supply
  chain is smaller; failure mode isn't "the binary in the container drifted
  from the API version." The other two both shell out to external CLIs.
- **Direct K8s API access, not command wrapping.** Lower latency, real
  typed errors from the API instead of parsed CLI output, and the server
  can talk to any API version the cluster exposes — including CRDs like
  Chaos Mesh's `PodChaos`. This is the "completely feature rich" bar met
  properly rather than by tool count.
- **Real enterprise auth.** OAuth/OIDC with Keycloak Token Exchange is
  exactly what's needed for the eventual SaaS multi-tenant story — per-user
  identity carrying through to cluster operations, not a shared
  ServiceAccount token. Neither alternative has this natively.
- **Read-only mode is a first-class server-side flag, not a client-side
  toggle.** With `--read-only`, destructive tool names are not even
  registered — the model literally cannot call them. Compare `Flux159`'s
  `ALLOW_ONLY_NON_DESTRUCTIVE_TOOLS` env var, which does the same job but
  is one deployment variable away from being wrong.
- **Modular toolsets.** Instead of exposing ~all K8s operations, we can
  configure which toolsets are visible per instance. The investigation
  instance sees the "core" and "observability" toolsets; the automation
  instance additionally sees "workload management." This is the honest way
  to enforce least privilege at the MCP layer.

Not just "the Red Hat one" — the top pick beats the alternatives on
security posture, feature coverage, and enterprise readiness measured
against this project's specific requirements.

## Consequences

**Positive.**
- Single MCP server implementation covers investigation, remediation,
  Chaos Mesh CRD management, and (later) multi-cluster — one integration,
  many use cases.
- Read-only-by-default is enforceable at the server, not at the agent —
  the strong version of the principle from `CLAUDE.md`.
- Path to SaaS multi-tenancy already exists (OIDC Token Exchange) — nothing
  new to build later.

**Negative / risks.**
- Two MCP server instances (read-only and write-scoped) to deploy, not one.
  Slightly more Helm and RBAC to manage; the payoff is that the enforcement
  is real. Documented in the Phase 1 design doc.
- Go binary — no direct code contributions in Python from us. Fine: we're
  consumers of the server, not maintainers. If we ever need to fork or
  extend it, that's a conscious decision, not an accident.

## Implementation notes for Phase 1

- **Deploy via the official Helm chart** into the `sentinel-system`
  namespace (restricted Pod Security Admission, already created in Phase 0
  by `k8s/security/namespaces.yaml`).
- **Two Helm releases** (see *Amendment (toolset reality check)* below —
  the toolset names in these bullets are wrong; kept here to preserve
  the reasoning that led to the correction):
  - `k8s-mcp-readonly` — `--read-only` on, "core" and "observability"
    toolsets. Bound to a ServiceAccount with cluster-wide `get`/`list`/
    `watch` on the resource kinds we care about (pods, deployments, events,
    services, nodes, PodChaos). Consumed by the Kubernetes agent.
  - `k8s-mcp-write` — write toolsets enabled. Bound to a ServiceAccount
    with narrower RBAC scoped to `online-boutique` namespace only for the
    initial Phase 1 remediations (restart pod, scale deployment, patch
    deployment). Consumed by the Automation agent, only after approval.
- **Transport:** HTTP mode over an in-cluster Service. Not stdio — stdio is
  for editor integrations, not server-to-server.
- **Observability:** enable the `/stats` endpoint and scrape from
  Prometheus (this ties into Phase 2's Monitoring agent naturally).

## Amendment (toolset reality check) — 2026-08

Discovered during chunk 3 while writing the Helm values files against
the real upstream chart: the toolset names `"observability"` and
`"workload management"` in the original *Implementation notes* don't
exist on the server. That was my error — I named toolsets that a
capable server *ought* to expose rather than ones the server actually
exposes.

**Actual state.** The server exposes several toolsets (`config`, `core`,
`helm`, `kcp`, `kiali`, `kubevirt`, `netobserv`, `tekton`); `core` is the
one that covers what we need for Phase 1: pod/deployment/service/event
inspection for the read-only instance, plus mutating operations
(delete, scale, patch) for the write instance. Crucially, none of these
toolsets split core Kubernetes CRUD into read-only vs. write — `core`
bundles both — so a toolset diff cannot separate the two instances.
Read-only vs. write is enforced by the server-side `--read-only` flag
alone; both instances run the `core` toolset.

**Consequence for the original argument.** ADR 0003 argued that
"modular toolsets" gave us a per-instance least-privilege boundary at
the MCP layer. That argument degrades for Phase 1: our boundary is
enforced by the `--read-only` flag *and* by the RBAC bindings on each
instance's ServiceAccount, not by a toolset diff between the two
instances. The `--read-only` flag is real (destructive tool names
literally don't register when it's on), so the enforcement is still
honest — just simpler than the ADR originally described. RBAC does the
heavier lifting.

**When to revisit.** If the upstream server later splits `core`'s read
and write operations into separate toolsets, we can tighten the two
instances' surfaces further at the toolset layer. Until then, `core` +
`--read-only` for read-only and `core` alone for write is the honest
configuration and matches what `k8s/mcp-servers/README.md` documents.

**No other decision in this ADR changes.** The server choice, the
two-instances-not-one-flag pattern, the OIDC-for-SaaS story, the
transport choice — all still hold. This amendment only corrects the
toolset names.

## References

- [containers/kubernetes-mcp-server on GitHub](https://github.com/containers/kubernetes-mcp-server)
- [Red Hat Developer: Kubernetes MCP server](https://developers.redhat.com/articles/2025/09/25/kubernetes-mcp-server-ai-powered-cluster-management)
- Architecture doc §3 (MCP Integration Map)
- ADR 0001 (LangGraph + Claude — this server is the K8s row of the MCP map
  ADR 0001 promises to fill in per phase)
