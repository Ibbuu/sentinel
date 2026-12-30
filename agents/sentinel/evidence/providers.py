"""Bounded P2 monitoring and logging provider interfaces."""

from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

import httpx


@dataclass(frozen=True)
class MetricSnapshot:
    service: str
    namespace: str
    window: str
    values: dict[str, float | int | str | None]


@dataclass(frozen=True)
class LogWindow:
    service: str
    namespace: str
    window: str
    lines: tuple[str, ...]


class RuntimeEvidenceProvider(Protocol):
    async def metrics(self, *, service: str, namespace: str, window: str) -> MetricSnapshot: ...

    async def logs(self, *, service: str, namespace: str, window: str) -> LogWindow: ...


class HTTPRuntimeEvidenceProvider:
    """Small customer/Grafana-compatible HTTP fallback."""

    def __init__(self, base_url: str, *, timeout_seconds: float = 5.0) -> None:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"https", "http"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("runtime evidence URL must be HTTP(S) without credentials or query")
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds

    async def metrics(self, *, service: str, namespace: str, window: str) -> MetricSnapshot:
        async with httpx.AsyncClient(
            trust_env=False,
            timeout=httpx.Timeout(self._timeout),
        ) as client:
            response = await client.get(
                f"{self._base_url}/v1/metrics",
                params={"service": service, "namespace": namespace, "window": window},
            )
            response.raise_for_status()
            body = response.json()
        values = body.get("values")
        if not isinstance(values, dict):
            raise RuntimeError("runtime metrics response has no values object")
        return MetricSnapshot(
            service=str(body.get("service", service)),
            namespace=str(body.get("namespace", namespace)),
            window=str(body.get("window", window)),
            values={str(key): value for key, value in values.items()},
        )

    async def logs(self, *, service: str, namespace: str, window: str) -> LogWindow:
        async with httpx.AsyncClient(
            trust_env=False,
            timeout=httpx.Timeout(self._timeout),
        ) as client:
            response = await client.get(
                f"{self._base_url}/v1/logs",
                params={"service": service, "namespace": namespace, "window": window},
            )
            response.raise_for_status()
            body = response.json()
        raw_lines = body.get("lines")
        if not isinstance(raw_lines, list) or not all(isinstance(line, str) for line in raw_lines):
            raise RuntimeError("runtime logs response has no string lines")
        return LogWindow(
            service=str(body.get("service", service)),
            namespace=str(body.get("namespace", namespace)),
            window=str(body.get("window", window)),
            lines=tuple(raw_lines[:500]),
        )


class GrafanaRuntimeEvidenceProvider:
    """Grafana datasource-proxy evidence provider for local or deployed Grafana."""

    def __init__(
        self,
        base_url: str,
        *,
        prometheus_uid: str = "prometheus",
        loki_uid: str = "loki",
        token: str | None = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Grafana URL must be HTTP(S) without credentials or query")
        self._base_url = base_url.rstrip("/")
        self._prometheus_uid = prometheus_uid
        self._loki_uid = loki_uid
        self._token = token
        self._timeout = timeout_seconds

    def _headers(self) -> dict[str, str]:
        if self._token is None:
            return {}
        return {"Authorization": f"Bearer {self._token}"}

    async def metrics(self, *, service: str, namespace: str, window: str) -> MetricSnapshot:
        query = (
            f"sum by (service, namespace) "
            f'(sentinel_synthetic_error_rate{{service="{service}",namespace="{namespace}"}})'
        )
        async with httpx.AsyncClient(
            trust_env=False,
            timeout=httpx.Timeout(self._timeout),
            headers=self._headers(),
        ) as client:
            response = await client.get(
                f"{self._base_url}/api/datasources/proxy/uid/{self._prometheus_uid}/api/v1/query",
                params={"query": query},
            )
            response.raise_for_status()
            body = response.json()
        values: dict[str, float | int | str | None] = {}
        frames = body.get("data", {}).get("result", [])
        if isinstance(frames, list):
            for frame in frames:
                if not isinstance(frame, dict):
                    continue
                value = frame.get("value")
                if isinstance(value, list) and len(value) >= 2:
                    try:
                        values["error_rate"] = float(value[1])
                    except (TypeError, ValueError):
                        continue
        return MetricSnapshot(
            service=service,
            namespace=namespace,
            window=window,
            values=values,
        )

    async def logs(self, *, service: str, namespace: str, window: str) -> LogWindow:
        query = f'{{service="{service}",namespace="{namespace}"}}'
        async with httpx.AsyncClient(
            trust_env=False,
            timeout=httpx.Timeout(self._timeout),
            headers=self._headers(),
        ) as client:
            response = await client.get(
                f"{self._base_url}/api/datasources/proxy/uid/{self._loki_uid}/loki/api/v1/query_range",
                params={"query": query, "limit": 500},
            )
            response.raise_for_status()
            body = response.json()
        lines: list[str] = []
        streams = body.get("data", {}).get("result", [])
        if isinstance(streams, list):
            for stream in streams:
                if not isinstance(stream, dict):
                    continue
                values = stream.get("values")
                if not isinstance(values, list):
                    continue
                for item in values:
                    if isinstance(item, list) and len(item) >= 2:
                        lines.append(str(item[1]))
        return LogWindow(
            service=service,
            namespace=namespace,
            window=window,
            lines=tuple(lines[:500]),
        )
