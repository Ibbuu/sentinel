"""Audit checkpoint transport and collector protocol models."""

import asyncio
import re
from types import TracebackType
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator


class AuditCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = Field(strict=True, ge=1, le=1)
    tenant_id: UUID
    stream_id: UUID
    sequence: int = Field(strict=True, ge=1, le=2**63 - 1)
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    previous_digest: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def check_genesis(self) -> "AuditCheckpoint":
        if self.sequence == 1 and self.previous_digest != "0" * 64:
            raise ValueError("the first checkpoint must reference the genesis digest")
        return self


class _Acknowledgement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accepted: AuditCheckpoint


class _CollectorHead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(strict=True, ge=1, le=1)
    tenant_id: UUID
    stream_id: UUID
    nonce: str = Field(pattern=r"^[0-9a-f]{32}$")
    head: AuditCheckpoint | None


class AuditCollectorError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class AuditCollectorClient:
    def __init__(
        self,
        url: str,
        token: SecretStr,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        try:
            parsed = urlsplit(url)
            port = parsed.port
            httpx.URL(url)
        except (ValueError, httpx.InvalidURL) as exc:
            raise ValueError("invalid audit collector URL") from exc
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or port is not None
            and not 1 <= port <= 65535
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)
        ):
            raise ValueError("audit collector URL must be HTTPS without credentials or query")
        value = token.get_secret_value()
        if len(value) < 32 or re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", value) is None:
            raise ValueError("audit collector token must be at least 32 token68 characters")
        self._url = url
        self._client = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {value}"},
            timeout=httpx.Timeout(5.0),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    async def __aenter__(self) -> "AuditCollectorClient":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(
        self,
        method: str,
        *,
        payload: dict[str, object] | None = None,
        nonce: str | None = None,
    ) -> bytes:
        headers = {"Cache-Control": "no-store"}
        if nonce is not None:
            headers["X-Sentinel-Audit-Nonce"] = nonce
        try:
            async with asyncio.timeout(5.0):
                async with self._client.stream(
                    method,
                    self._url,
                    json=payload,
                    headers=headers,
                ) as response:
                    if response.status_code != 200:
                        raise AuditCollectorError(
                            f"audit collector returned HTTP {response.status_code}",
                            retryable=response.status_code in (408, 429)
                            or 500 <= response.status_code <= 599,
                        )
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > 4096:
                            raise AuditCollectorError(
                                "audit collector response too large",
                            )
        except (httpx.HTTPError, TimeoutError) as exc:
            raise AuditCollectorError(
                "audit collector request failed",
                retryable=True,
            ) from exc
        return bytes(body)

    async def send(self, checkpoint: AuditCheckpoint) -> None:
        body = await self._request("POST", payload=checkpoint.model_dump(mode="json"))
        try:
            acknowledgement = _Acknowledgement.model_validate_json(body)
        except ValidationError as exc:
            raise AuditCollectorError("invalid audit collector acknowledgement") from exc
        if acknowledgement.accepted != checkpoint:
            raise AuditCollectorError("audit collector acknowledged a different checkpoint")

    async def read_head(self, tenant_id: UUID, stream_id: UUID) -> AuditCheckpoint | None:
        nonce = uuid4().hex
        body = await self._request("GET", nonce=nonce)
        try:
            response = _CollectorHead.model_validate_json(body)
        except ValidationError as exc:
            raise AuditCollectorError("invalid audit collector head response") from exc
        if response.nonce != nonce:
            raise AuditCollectorError("audit collector returned a mismatched nonce")
        if response.tenant_id != tenant_id or response.stream_id != stream_id:
            raise AuditCollectorError("audit collector returned a different stream identity")
        if response.head is not None and (
            response.head.tenant_id != tenant_id or response.head.stream_id != stream_id
        ):
            raise AuditCollectorError("audit collector head identity mismatch")
        return response.head
