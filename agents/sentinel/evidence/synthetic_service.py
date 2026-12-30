"""Docker-only synthetic application-runtime evidence service."""

from fastapi import FastAPI, Query

app = FastAPI(title="Synthetic Runtime Evidence")


@app.get("/healthz")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/v1/metrics")
def metrics(
    service: str = Query(min_length=1),
    namespace: str = Query(min_length=1),
    window: str = Query(min_length=1),
) -> dict[str, object]:
    return {
        "service": service,
        "namespace": namespace,
        "window": window,
        "values": {
            "availability": 0.92,
            "error_rate": 0.14,
            "latency_p95_ms": 1850,
            "restarts": 6,
        },
    }


@app.get("/v1/logs")
def logs(
    service: str = Query(min_length=1),
    namespace: str = Query(min_length=1),
    window: str = Query(min_length=1),
) -> dict[str, object]:
    return {
        "service": service,
        "namespace": namespace,
        "window": window,
        "lines": [
            "ERROR upstream timeout: checkoutservice:5000",
            "FATAL OOMKilled container restart",
            "WARN latency p95 exceeded 1500ms",
        ],
    }
