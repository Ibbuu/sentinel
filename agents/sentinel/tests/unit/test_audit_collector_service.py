import uuid
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from sentinel.audit.collector import AuditCheckpoint
from sentinel.audit.service import create_collector_app

TOKEN = "a" * 32


@pytest.fixture
def collector_app(tmp_path: Path) -> FastAPI:
    return create_collector_app(str(tmp_path / "collector.sqlite3"), TOKEN)


@pytest.fixture
async def collector(collector_app: FastAPI):
    transport = httpx.ASGITransport(app=collector_app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://collector.local",
        headers={"Authorization": f"Bearer {TOKEN}"},
    ) as client:
        yield client


@pytest.mark.asyncio
async def test_pre_enrollment_duplicate_and_head(collector: httpx.AsyncClient) -> None:
    tenant, stream = uuid.uuid4(), uuid.uuid4()
    assert (
        await collector.post(
            "/v1/audit/enrollments",
            params={"tenant_id": str(tenant), "stream_id": str(stream)},
        )
    ).status_code == 200
    assert (
        await collector.post(
            "/v1/audit/enrollments",
            params={"tenant_id": str(tenant), "stream_id": str(stream)},
        )
    ).status_code == 200
    response = await collector.get(
        "/v1/audit/checkpoints",
        params={"tenant_id": str(tenant), "stream_id": str(stream), "nonce": "0" * 32},
        headers={"X-Sentinel-Audit-Nonce": "1" * 32},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["head"] is None
    assert body["nonce"] == "1" * 32


@pytest.mark.asyncio
async def test_order_duplicate_gap_and_fork_rejected(collector: httpx.AsyncClient) -> None:
    tenant, stream = uuid.uuid4(), uuid.uuid4()
    await collector.post(
        "/v1/audit/enrollments",
        params={"tenant_id": str(tenant), "stream_id": str(stream)},
    )
    first = AuditCheckpoint(
        version=1,
        tenant_id=tenant,
        stream_id=stream,
        sequence=1,
        digest="1" * 64,
        previous_digest="0" * 64,
    )
    second = AuditCheckpoint(
        version=1,
        tenant_id=tenant,
        stream_id=stream,
        sequence=2,
        digest="2" * 64,
        previous_digest="1" * 64,
    )
    assert (
        await collector.post("/v1/audit/checkpoints", json=first.model_dump(mode="json"))
    ).status_code == 200
    assert (
        await collector.post("/v1/audit/checkpoints", json=first.model_dump(mode="json"))
    ).status_code == 200
    assert (
        await collector.post("/v1/audit/checkpoints", json=second.model_dump(mode="json"))
    ).status_code == 200
    conflict = second.model_copy(update={"digest": "3" * 64})
    assert (
        await collector.post("/v1/audit/checkpoints", json=conflict.model_dump(mode="json"))
    ).status_code == 409
    gap = second.model_copy(update={"sequence": 4})
    assert (
        await collector.post("/v1/audit/checkpoints", json=gap.model_dump(mode="json"))
    ).status_code == 409


@pytest.mark.asyncio
async def test_enrollment_auth_and_tenant_isolation(collector: httpx.AsyncClient) -> None:
    tenant, stream = uuid.uuid4(), uuid.uuid4()
    unauthenticated = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=collector._transport.app),
        base_url="http://collector.local",
    )
    try:
        assert (
            await unauthenticated.post(
                "/v1/audit/enrollments",
                params={"tenant_id": str(tenant), "stream_id": str(stream)},
            )
        ).status_code == 401
    finally:
        await unauthenticated.aclose()
    await collector.post(
        "/v1/audit/enrollments",
        params={"tenant_id": str(tenant), "stream_id": str(stream)},
    )
    other = AuditCheckpoint(
        version=1,
        tenant_id=uuid.uuid4(),
        stream_id=stream,
        sequence=1,
        digest="1" * 64,
        previous_digest="0" * 64,
    )
    assert (
        await collector.post("/v1/audit/checkpoints", json=other.model_dump(mode="json"))
    ).status_code == 404


@pytest.mark.asyncio
async def test_checkpoint_storage_survives_app_restart(tmp_path: Path) -> None:
    database = str(tmp_path / "durable.sqlite3")
    tenant, stream = uuid.uuid4(), uuid.uuid4()
    first_app = create_collector_app(database, TOKEN)
    transport = httpx.ASGITransport(app=first_app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://collector.local",
        headers={"Authorization": f"Bearer {TOKEN}"},
    ) as client:
        await client.post(
            "/v1/audit/enrollments",
            params={"tenant_id": str(tenant), "stream_id": str(stream)},
        )
        item = AuditCheckpoint(
            version=1,
            tenant_id=tenant,
            stream_id=stream,
            sequence=1,
            digest="1" * 64,
            previous_digest="0" * 64,
        )
        assert (
            await client.post("/v1/audit/checkpoints", json=item.model_dump(mode="json"))
        ).status_code == 200

    second_app = create_collector_app(database, TOKEN)
    transport = httpx.ASGITransport(app=second_app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://collector.local",
        headers={"Authorization": f"Bearer {TOKEN}"},
    ) as client:
        response = await client.get(
            "/v1/audit/checkpoints",
            params={
                "tenant_id": str(tenant),
                "stream_id": str(stream),
            },
            headers={"X-Sentinel-Audit-Nonce": "2" * 32},
        )
        assert response.status_code == 200
        assert response.json()["head"]["sequence"] == 1


@pytest.mark.asyncio
async def test_credential_rotation_revokes_old_token(tmp_path: Path) -> None:
    app = create_collector_app(str(tmp_path / "rotate.sqlite3"), TOKEN)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://collector.local",
        headers={"Authorization": f"Bearer {TOKEN}"},
    ) as client:
        new_token = "b" * 32
        response = await client.post(
            "/v1/audit/credentials/rotate",
            json={"new_token": new_token},
        )
        assert response.status_code == 200
        assert (
            await client.get(
                "/healthz",
            )
        ).status_code == 200
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://collector.local",
        headers={"Authorization": f"Bearer {TOKEN}"},
    ) as old_client:
        assert (
            await old_client.post(
                "/v1/audit/enrollments",
                params={"tenant_id": str(uuid.uuid4()), "stream_id": str(uuid.uuid4())},
            )
        ).status_code == 401
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://collector.local",
        headers={"Authorization": f"Bearer {new_token}"},
    ) as new_client:
        assert (
            await new_client.post(
                "/v1/audit/enrollments",
                params={"tenant_id": str(uuid.uuid4()), "stream_id": str(uuid.uuid4())},
            )
        ).status_code == 200
