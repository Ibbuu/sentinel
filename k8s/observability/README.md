# Observability: the Phase 1 acceptance alert

`cartservice-alert.yaml` is the design §9 step-3 artifact — a `PrometheusRule`
that fires when cartservice is down and an `AlertmanagerConfig` that posts the
alert to Sentinel's webhook (`POST /v1/alerts/alertmanager`).

**Written, not applied.** One blocker remains before this delivers an alert to
the API (§2 reachability). §1 (monitoring stack) now has a values file to
install; §3 (auth) is resolved by ADR 0008. These fall out of the ADR 0006
decision (1) "run the API locally" choice meeting the in-cluster alerting path.

## 1. Install the monitoring stack first

The manifest needs `PrometheusRule` / `AlertmanagerConfig` CRDs,
`kube_deployment_status_replicas_available` from kube-state-metrics, and a
Prometheus operator. Install kube-prometheus-stack with the tuned values in
this directory — `kube-prometheus-stack.values.yaml` selects rules/configs
cluster-wide so these manifests are picked up:

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
  --namespace monitoring --create-namespace \
  --version <CHART_VERSION> \
  -f k8s/observability/kube-prometheus-stack.values.yaml
```

Pin `<CHART_VERSION>` (resolve with `helm search repo`), same discipline as the
MCP servers.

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

## 3. Webhook auth — RESOLVED (ADR 0008)

The `/alerts/*` routes now authenticate with a shared **bearer token**, not the
operator header (ADR 0008) — a machine webhook isn't an operator. To wire it:

```bash
# The API is started with SENTINEL_ALERT_WEBHOOK_TOKEN=<token>. Put the same
# value in a Secret this AlertmanagerConfig references:
kubectl create secret generic sentinel-alert-webhook-token \
  --namespace online-boutique \
  --from-literal=token="<token>"
```

The `AlertmanagerConfig` in `cartservice-alert.yaml` already carries the
`httpConfig.authorization` bearer reference to that Secret. No token → the API
returns `503`; wrong token → `401`.

## What is settled

The detection expression and the fingerprint-stability reasoning are sound; the
`-m e2e` acceptance tests exercise the whole flow from the webhook inward
without needing any of the above. The three items are purely about making a
*real* Alertmanager fire into the API.
