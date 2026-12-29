"""Volatile test double for the collector contract, not an audit service."""

import asyncio
import hmac
import json
import re
from uuid import UUID

import httpx
from pydantic import ValidationError

from sentinel.audit.collector import AuditCheckpoint


class ReferenceCollector:
    def __init__(self, token: str, tenant: UUID) -> None:
        self._token = token
        self._tenant = tenant
        self._lock = asyncio.Lock()
        self.records: dict[tuple[UUID, UUID], list[AuditCheckpoint]] = {}
        self._streams: dict[UUID, UUID] = {}

    def enroll(self, stream: UUID) -> None:
        if self._tenant in self._streams:
            raise ValueError("tenant already enrolled")
        self._streams[self._tenant] = stream

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if not hmac.compare_digest(
            request.headers.get("authorization", ""),
            f"Bearer {self._token}",
        ):
            return httpx.Response(401)
        if request.method == "GET":
            nonce = request.headers.get("x-sentinel-audit-nonce", "")
            if re.fullmatch(r"[0-9a-f]{32}", nonce) is None:
                return httpx.Response(400)
            async with self._lock:
                stream = self._streams.get(self._tenant)
                if stream is None:
                    return httpx.Response(404)
                records = self.records.get((self._tenant, stream), [])
                head = records[-1].model_dump(mode="json") if records else None
                return httpx.Response(
                    200,
                    json={
                        "version": 1,
                        "tenant_id": str(self._tenant),
                        "stream_id": str(stream),
                        "nonce": nonce,
                        "head": head,
                    },
                    headers={"Cache-Control": "no-store"},
                )
        if request.method != "POST":
            return httpx.Response(405)
        try:
            item = AuditCheckpoint.model_validate(json.loads(request.content))
        except (ValueError, ValidationError):
            return httpx.Response(400)
        if item.tenant_id != self._tenant:
            return httpx.Response(403)
        async with self._lock:
            stream = self._streams.get(item.tenant_id)
            if stream is None:
                return httpx.Response(404)
            if stream != item.stream_id:
                return httpx.Response(409)
            records = self.records.get((item.tenant_id, item.stream_id), [])
            if item.sequence <= len(records):
                if records[item.sequence - 1] != item:
                    return httpx.Response(409)
            else:
                if item.sequence != len(records) + 1:
                    return httpx.Response(409)
                previous = records[-1].digest if records else "0" * 64
                if item.previous_digest != previous:
                    return httpx.Response(409)
                self.records.setdefault((item.tenant_id, item.stream_id), []).append(item)
        return httpx.Response(
            200,
            json={"accepted": item.model_dump(mode="json")},
        )
