from pathlib import Path

import pytest
from fastapi import FastAPI


@pytest.mark.asyncio
async def test_synthetic_evidence_service() -> None:
    import httpx

    from sentinel.evidence.synthetic_service import app

    assert isinstance(app, FastAPI)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://evidence.test") as client:
        health = await client.get("/healthz")
        assert health.status_code == 200
        metrics = await client.get(
            "/v1/metrics",
            params={"service": "cartservice", "namespace": "online-boutique", "window": "15m"},
        )
        assert metrics.status_code == 200
        assert metrics.json()["values"]["error_rate"] == 0.14
        logs = await client.get(
            "/v1/logs",
            params={"service": "cartservice", "namespace": "online-boutique", "window": "15m"},
        )
        assert logs.status_code == 200
        assert any("ERROR" in line for line in logs.json()["lines"])


def test_stdlib_synthetic_server_has_no_dependency_imports() -> None:
    source = (Path(__file__).resolve().parents[2] / "evidence" / "synthetic_http.py").read_text()
    assert "import json" in source
    assert "from http.server" in source
    assert "fastapi" not in source
