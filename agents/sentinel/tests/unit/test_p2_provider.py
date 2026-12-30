import httpx
import pytest

from sentinel.evidence.providers import (
    GrafanaRuntimeEvidenceProvider,
    HTTPRuntimeEvidenceProvider,
)


@pytest.mark.asyncio
async def test_http_provider_requires_safe_url() -> None:
    with pytest.raises(ValueError):
        HTTPRuntimeEvidenceProvider("ftp://evidence.example")
    with pytest.raises(ValueError):
        HTTPRuntimeEvidenceProvider("https://user:pass@evidence.example")
    provider = HTTPRuntimeEvidenceProvider("https://evidence.example")
    assert provider is not None


@pytest.mark.asyncio
async def test_http_provider_uses_bounded_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class Client:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def get(self, url, params):
            return httpx.Response(
                200,
                request=httpx.Request("GET", url),
                json={
                    "service": "cartservice",
                    "namespace": "online-boutique",
                    "window": "15m",
                    "values": {"error_rate": 0.14},
                },
            )

    monkeypatch.setattr("sentinel.evidence.providers.httpx.AsyncClient", Client)
    provider = HTTPRuntimeEvidenceProvider("https://evidence.example", timeout_seconds=2)
    snapshot = await provider.metrics(
        service="cartservice",
        namespace="online-boutique",
        window="15m",
    )
    assert snapshot.values["error_rate"] == 0.14
    assert captured["trust_env"] is False


@pytest.mark.asyncio
async def test_grafana_provider_rejects_credentials_and_uses_both_datasources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError):
        GrafanaRuntimeEvidenceProvider("ftp://grafana.example")
    with pytest.raises(ValueError):
        GrafanaRuntimeEvidenceProvider("https://user:pass@grafana.example")

    captured: list[str] = []

    class Client:
        def __init__(self, **kwargs) -> None:
            self.headers = kwargs.get("headers", {})

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def get(self, url, params):
            captured.append(url)
            request = httpx.Request("GET", url)
            if "/api/v1/query_range" in url:
                return httpx.Response(
                    200,
                    request=request,
                    json={
                        "status": "success",
                        "data": {
                            "result": [
                                {
                                    "stream": {
                                        "service": "cartservice",
                                        "namespace": "online-boutique",
                                    },
                                    "values": [["1700000000000000000", "ERROR timeout"]],
                                }
                            ]
                        },
                    },
                )
            if "/api/v1/query" in url:
                return httpx.Response(
                    200,
                    request=request,
                    json={
                        "status": "success",
                        "data": {
                            "result": [
                                {"metric": {}, "value": [0, "0.14"]},
                            ]
                        },
                    },
                )
            return httpx.Response(
                200,
                request=request,
                json={
                    "status": "success",
                    "data": {
                        "result": [
                            {
                                "stream": {
                                    "service": "cartservice",
                                    "namespace": "online-boutique",
                                },
                                "values": [["1700000000000000000", "ERROR timeout"]],
                            }
                        ]
                    },
                },
            )

    monkeypatch.setattr("sentinel.evidence.providers.httpx.AsyncClient", Client)
    provider = GrafanaRuntimeEvidenceProvider(
        "https://grafana.example",
        token="test-token",
        timeout_seconds=2,
    )
    metrics = await provider.metrics(
        service="cartservice",
        namespace="online-boutique",
        window="15m",
    )
    logs = await provider.logs(
        service="cartservice",
        namespace="online-boutique",
        window="15m",
    )
    assert metrics.values["error_rate"] == 0.14
    assert logs.lines == ("ERROR timeout",)
    assert any("/uid/prometheus/" in url for url in captured)
    assert any("/uid/loki/" in url for url in captured)
