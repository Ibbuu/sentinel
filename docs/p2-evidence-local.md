# P2 application-runtime evidence (local)

P2 adds monitoring, logging and correlation nodes after Kubernetes evidence
collection and before risk assessment. The runtime evidence provider is optional;
without it the existing Kubernetes-only investigation behavior remains.

## Synthetic Docker service

Start the dependency-free loopback service:

```powershell
docker compose -f docker-compose.evidence.yml up -d
```

Endpoints:

- `GET /healthz`
- `GET /v1/metrics?service=<name>&namespace=<namespace>&window=15m`
- `GET /v1/logs?service=<name>&namespace=<namespace>&window=15m`

Configure Sentinel locally:

```text
SENTINEL_RUNTIME_EVIDENCE_URL=http://127.0.0.1:8002
```

Stop it with:

```powershell
docker compose -f docker-compose.evidence.yml down
```

The synthetic service is test-only. It does not represent Prometheus, Loki,
Tempo or Grafana data and must not be deployed as a production evidence source.

## Full local Grafana stack

Start Prometheus, Loki, Promtail, Grafana and the synthetic exporter:

```powershell
docker compose -f docker-compose.p2.yml up -d
```

Endpoints:

- Synthetic evidence: `http://127.0.0.1:8002`
- Prometheus: `http://127.0.0.1:9090`
- Loki: `http://127.0.0.1:3100`
- Grafana: `http://127.0.0.1:3000`

Grafana is provisioned with Prometheus and Loki datasources and a
`Sentinel P2 Synthetic Evidence` dashboard. Grafana anonymous Viewer access is
enabled for loopback testing only.

Trigger synthetic data:

```powershell
curl.exe "http://127.0.0.1:8002/v1/metrics?service=cartservice&namespace=online-boutique&window=15m"
```

Prometheus query:

```powershell
curl.exe "http://127.0.0.1:9090/api/v1/query?query=sentinel_synthetic_error_rate"
```

Loki query:

```powershell
curl.exe "http://127.0.0.1:3100/loki/api/v1/query_range?query=%7Bservice%3D%22cartservice%22%2Cnamespace%3D%22online-boutique%22%7D&limit=50"
```

The Grafana datasource proxy can also be exercised:

```text
GET /api/datasources/proxy/uid/prometheus/api/v1/query
GET /api/datasources/proxy/uid/loki/loki/api/v1/query_range
```

Stop the stack:

```powershell
docker compose -f docker-compose.p2.yml down
```

## Correlation boundary

The correlation node combines monitoring and logging evidence only. It reports
degraded metrics or error-like log lines, with a confidence of 1.0 only when
findings exist. It does not infer a root cause or claim recovery. Kubernetes
evidence and the human operator remain authoritative.

## Live deployment remaining

Customer environments require Grafana/MCP access, TLS and authentication,
Prometheus/Loki/Tempo routing, bounded query limits, tenant authorization,
network policy, retention, availability and deployed evidence-correlation tests.
