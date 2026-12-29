# ADR 0032: Recommendation-only Kubernetes MCP credentials

Status: Accepted (local implementation; deployed validation pending)

## Context

ADR 0026 disables direct remediation in the production graph, including for
resumed approvals. Its previous deployment instructions nevertheless included
a separate write MCP server with broad namespace permissions, including Secret
access. That server can be used independently of Sentinel's approval flow.

## Decision

The production incident graph receives read-only dependencies and does not
construct a write MCP client. The write URL configuration is retained for
backward compatibility but does not enable writes. Legacy write code is retained
separately; re-enabling it requires the guarantees and review in ADR 0026.

The default installation instructions include only the read-only MCP server.
The existing write server manifests remain as a separately documented,
operator-managed opt-in for legacy or other authorized use. Deploying them
does not enable Sentinel remediation. Operators must assess and protect their
permissions and endpoint independently; the repository does not establish
endpoint authentication or isolate all traffic.

## Consequences

Neither upgrading Sentinel nor changing these instructions revokes already
deployed bindings, credentials, or running write servers. Operators must
inventory, reconcile, and revoke unused access through an authorized change,
and verify effective permissions and dependent clients. The read-only server
still has cluster-wide access to listed resources and pod logs. It has no Secret
permissions in the supplied Role, but other bindings can grant additional
permissions.

Local tests do not prove the actual chart, network, service-account bindings,
credential lifecycle, or customer cluster permissions. Per-customer scoping,
secrets management at scale and deployed validation remain P0c work.
