# Observability: the Phase 1 acceptance alert

`cartservice-alert.yaml` is the design §9 step-3 artifact — a `PrometheusRule`
that fires when cartservice is down and an `AlertmanagerConfig` that posts the
alert to Sentinel's webhook (`POST /v1/alerts/alertmanager`).

**Written, not applied.** Three things must be resolved before this actually
delivers an alert to the API. These are genuine chunk-6 decisions, not
oversights — they fall out of the ADR 0006 decision (1) "run the API locally"
choice meeting the in-cluster alerting path. Raise them in chat.

## 1. There is no monitoring stack yet (blocker)

The manifest uses `PrometheusRule` / `AlertmanagerConfig` CRDs,
`kube_deployment_status_replicas_available` from kube-state-metrics, and a
Prometheus operator that selects rules by the `release:` label. **None of that
is provisioned** — no `kube-prometheus-stack`, no Prometheus, no Alertmanager.
The acceptance run needs it installed first, e.g.:

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
  --namespace monitoring --create-namespace
```

Whether this belongs in `k8s/` as a pinned, values-tuned install (like the MCP
servers) or stays an operator step is a decision for chunk 6.

## 2. In-cluster Alertmanager cannot reach a laptop-local API (blocker)

The API runs on the operator's machine (ADR 0006 decision 1, via
`kubectl port-forward` to the MCP servers). Alertmanager runs **in** the
cluster, so `webhookConfigs.url` cannot be `localhost` — that's the
Alertmanager pod's own loopback. Options for the demo:

- **Simplest for acceptance:** skip real delivery and POST the
  Alertmanager-shaped payload to the local API by hand (or let the `-m e2e`
  tests do it — they already simulate the webhook). The rule then only proves
  "the alert fires in Prometheus", verified in the Alertmanager UI.
- **Real delivery:** expose the local API to the cluster with a reverse tunnel
  (e.g. `kubectl port-forward` the other way is not a thing; use an inlets/ngrok-
  style tunnel), and put that URL in the manifest.
- **Or** revisit decision (1) and run the API in-cluster (then a `Service` URL
  works) — that pulls the app image + Deployment back into scope.

## 3. The webhook can't send `X-Sentinel-Operator` (auth mismatch)

Every `/v1` route requires the `X-Sentinel-Operator` header (design §7), but
Alertmanager's `webhookConfigs` sends a machine payload with no way to set an
arbitrary header. A machine webhook isn't an "operator". Likely resolution: the
`/alerts/*` routes need a *different* auth (a shared bearer token via
`httpConfig.authorization`) rather than the operator header — a small §7 /
ADR 0006 refinement. Flag before wiring.

## What is settled

The detection expression and the fingerprint-stability reasoning are sound; the
`-m e2e` acceptance tests exercise the whole flow from the webhook inward
without needing any of the above. The three items are purely about making a
*real* Alertmanager fire into the API.
