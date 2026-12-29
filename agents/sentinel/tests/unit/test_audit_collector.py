"""Offline contract checks; the reference collector is not durable."""

import asyncio
import json
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from sentinel.audit.collector import (
    AuditCheckpoint,
    AuditCollectorClient,
    AuditCollectorError,
)
from sentinel.tests.unit.audit_collector_reference import ReferenceCollector

TOKEN = "a" * 32


def checkpoint(
    tenant: UUID, stream: UUID, sequence: int, digest: str, previous: str
) -> AuditCheckpoint:
    return AuditCheckpoint(
        version=1,
        tenant_id=tenant,
        stream_id=stream,
        sequence=sequence,
        digest=digest,
        previous_digest=previous,
    )


async def test_ordered_delivery_retries_and_conflicting_replay() -> None:
    tenant, stream = uuid4(), uuid4()
    reference = ReferenceCollector(TOKEN, tenant)
    reference.enroll(stream)
    first = checkpoint(tenant, stream, 1, "1" * 64, "0" * 64)
    second = checkpoint(tenant, stream, 2, "2" * 64, first.digest)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        await client.send(first)
        await client.send(second)
        await client.send(first)
        with pytest.raises(AuditCollectorError):
            await client.send(checkpoint(tenant, stream, 2, "3" * 64, first.digest))
        with pytest.raises(AuditCollectorError):
            await client.send(checkpoint(tenant, stream, 4, "4" * 64, second.digest))
        with pytest.raises(AuditCollectorError):
            await client.send(checkpoint(tenant, stream, 3, "4" * 64, "9" * 64))
        with pytest.raises(AuditCollectorError):
            await client.send(checkpoint(tenant, uuid4(), 1, "5" * 64, "0" * 64))
    assert reference.records[(tenant, stream)] == [first, second]


async def test_lost_acknowledgement_can_be_retried_idempotently() -> None:
    tenant, stream = uuid4(), uuid4()
    item = checkpoint(tenant, stream, 1, "1" * 64, "0" * 64)
    reference = ReferenceCollector(TOKEN, tenant)
    reference.enroll(stream)
    attempts = 0

    async def lost_ack(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        response = await reference.handle(request)
        attempts += 1
        if attempts == 1:
            raise httpx.ReadError("acknowledgement lost")
        return response

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(lost_ack),
    ) as client:
        with pytest.raises(AuditCollectorError):
            await client.send(item)
        await client.send(item)
    assert reference.records[(tenant, stream)] == [item]


async def test_concurrent_conflicting_writes_only_acknowledge_one() -> None:
    tenant, stream = uuid4(), uuid4()
    reference = ReferenceCollector(TOKEN, tenant)
    reference.enroll(stream)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        results = await asyncio.gather(
            client.send(checkpoint(tenant, stream, 1, "1" * 64, "0" * 64)),
            client.send(checkpoint(tenant, stream, 1, "2" * 64, "0" * 64)),
            return_exceptions=True,
        )
    assert sum(item is None for item in results) == 1
    assert sum(isinstance(item, AuditCollectorError) for item in results) == 1


async def test_authentication_and_mismatched_ack_fail_closed() -> None:
    item = checkpoint(uuid4(), uuid4(), 1, "1" * 64, "0" * 64)
    reference = ReferenceCollector(TOKEN, item.tenant_id)
    reference.enroll(item.stream_id)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr("b" * 32),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        with pytest.raises(AuditCollectorError):
            await client.send(item)
    assert not reference.records
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        with pytest.raises(AuditCollectorError):
            await client.send(checkpoint(uuid4(), uuid4(), 1, "1" * 64, "0" * 64))
    assert not reference.records

    def wrong_ack(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"accepted": {**item.model_dump(mode="json"), "digest": "2" * 64}}
        )

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(wrong_ack),
    ) as client:
        with pytest.raises(AuditCollectorError):
            await client.send(item)


async def test_unavailable_or_redirected_collector_fails_without_exposing_token() -> None:
    item = checkpoint(uuid4(), uuid4(), 1, "1" * 64, "0" * 64)

    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unavailable")

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(fail),
    ) as client:
        with pytest.raises(AuditCollectorError) as error:
            await client.send(item)
        assert TOKEN not in str(error.value)

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(302, headers={"Location": "https://other.example"})
        ),
    ) as client:
        with pytest.raises(AuditCollectorError):
            await client.send(item)


@pytest.mark.parametrize(
    ("status", "retryable"),
    [
        (302, False),
        (400, False),
        (401, False),
        (403, False),
        (404, False),
        (409, False),
        (408, True),
        (429, True),
        (500, True),
        (503, True),
    ],
)
async def test_delivery_status_classifies_retryable_failures(status: int, retryable: bool) -> None:
    item = checkpoint(uuid4(), uuid4(), 1, "1" * 64, "0" * 64)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(lambda request: httpx.Response(status)),
    ) as client:
        with pytest.raises(AuditCollectorError) as error:
            await client.send(item)
    assert error.value.retryable is retryable


def test_invalid_checkpoint_and_endpoint_rejected() -> None:
    with pytest.raises(ValidationError):
        checkpoint(uuid4(), uuid4(), 1, "BAD", "0" * 64)
    with pytest.raises(ValidationError):
        checkpoint(uuid4(), uuid4(), 0, "1" * 64, "0" * 64)
    with pytest.raises(ValueError):
        AuditCollectorClient("http://collector.example/checkpoints", SecretStr(TOKEN))
    with pytest.raises(ValueError):
        AuditCollectorClient("https://collector.example/checkpoints?token=secret", SecretStr(TOKEN))
    with pytest.raises(ValueError):
        AuditCollectorClient("https://collector.example/checkpoints", SecretStr("short"))
    with pytest.raises(ValueError):
        AuditCollectorClient("https://collector.example:99999/checkpoints", SecretStr(TOKEN))
    with pytest.raises(ValueError):
        AuditCollectorClient("https://collector.example/checkpoints", SecretStr("a" * 32 + "\x00"))


async def test_invalid_or_oversized_acknowledgement_is_rejected() -> None:
    item = checkpoint(uuid4(), uuid4(), 1, "1" * 64, "0" * 64)
    missing_version = item.model_dump(mode="json", exclude={"version"})
    for body in (b"{}", b"x" * 4097, json.dumps({"accepted": missing_version}).encode()):
        async with AuditCollectorClient(
            "https://collector.example/checkpoints",
            SecretStr(TOKEN),
            transport=httpx.MockTransport(
                lambda request, response_body=body: httpx.Response(200, content=response_body)
            ),
        ) as client:
            with pytest.raises(AuditCollectorError):
                await client.send(item)


async def test_read_head_requires_enrollment_and_returns_current_head() -> None:
    tenant, stream = uuid4(), uuid4()
    reference = ReferenceCollector(TOKEN, tenant)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        with pytest.raises(AuditCollectorError, match="404"):
            await client.read_head(tenant, stream)
        with pytest.raises(AuditCollectorError, match="404"):
            await client.send(checkpoint(tenant, stream, 1, "1" * 64, "0" * 64))
        reference.enroll(stream)
        assert await client.read_head(tenant, stream) is None
        first = checkpoint(tenant, stream, 1, "1" * 64, "0" * 64)
        await client.send(first)
        assert await client.read_head(tenant, stream) == first
        with pytest.raises(AuditCollectorError, match="identity"):
            await client.read_head(tenant, uuid4())
        with pytest.raises(AuditCollectorError, match="identity"):
            await client.read_head(uuid4(), stream)
    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr("b" * 32),
        transport=httpx.MockTransport(reference.handle),
    ) as client:
        with pytest.raises(AuditCollectorError, match="401"):
            await client.read_head(tenant, stream)


async def test_read_head_rejects_replayed_response() -> None:
    tenant, stream = uuid4(), uuid4()
    previous_response: bytes | None = None

    def replay(request: httpx.Request) -> httpx.Response:
        nonlocal previous_response
        if previous_response is None:
            previous_response = json.dumps(
                {
                    "version": 1,
                    "tenant_id": str(tenant),
                    "stream_id": str(stream),
                    "nonce": request.headers["x-sentinel-audit-nonce"],
                    "head": None,
                }
            ).encode()
        return httpx.Response(200, content=previous_response)

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(replay),
    ) as client:
        assert await client.read_head(tenant, stream) is None
        with pytest.raises(AuditCollectorError, match="nonce"):
            await client.read_head(tenant, stream)


@pytest.mark.parametrize(
    "fault",
    ["nonce", "tenant", "stream", "nested", "missing", "extra", "invalid", "oversized", "status"],
)
async def test_read_head_rejects_untrusted_responses(fault: str) -> None:
    tenant, stream = uuid4(), uuid4()
    item = checkpoint(tenant, stream, 1, "1" * 64, "0" * 64)

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.headers["cache-control"] == "no-store"
        body = {
            "version": 1,
            "tenant_id": str(tenant),
            "stream_id": str(stream),
            "nonce": request.headers["x-sentinel-audit-nonce"],
            "head": item.model_dump(mode="json"),
        }
        if fault == "nonce":
            body["nonce"] = "0" * 32
        elif fault == "tenant":
            body["tenant_id"] = str(uuid4())
        elif fault == "stream":
            body["stream_id"] = str(uuid4())
        elif fault == "nested":
            body["head"] = {**item.model_dump(mode="json"), "stream_id": str(uuid4())}
        elif fault == "missing":
            del body["head"]
        elif fault == "extra":
            body["unexpected"] = True
        elif fault == "invalid":
            return httpx.Response(200, content=b"not json")
        elif fault == "oversized":
            return httpx.Response(200, content=b"x" * 4097)
        elif fault == "status":
            return httpx.Response(302, headers={"Location": "https://other.example"})
        return httpx.Response(200, json=body)

    async with AuditCollectorClient(
        "https://collector.example/checkpoints",
        SecretStr(TOKEN),
        transport=httpx.MockTransport(respond),
    ) as client:
        with pytest.raises(AuditCollectorError):
            await client.read_head(tenant, stream)
