"""Thin HTTP client for the Sentinel API (ADR 0006 §2 — CLI is one client).

The CLI never touches Postgres or the graph; it only speaks HTTP to the API,
sending the ``X-Sentinel-Operator`` header every request. Base URL and
operator come from the environment (``SENTINEL_API_URL``,
``SENTINEL_OPERATOR``) so the CLI stays a pure client with no app config.
"""

from __future__ import annotations

import contextlib
import os
from typing import Any

import httpx

_DEFAULT_URL = "http://localhost:8000"


class ApiError(RuntimeError):
    """A non-2xx API response, carrying the status and any detail."""


class ApiClient:
    def __init__(
        self, *, base_url: str, operator: str, transport: httpx.BaseTransport | None = None
    ):
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"X-Sentinel-Operator": operator},
            timeout=30.0,
            transport=transport,
        )

    def __enter__(self) -> ApiClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self._client.close()

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        response = self._client.request(method, path, **kwargs)
        if response.status_code >= 400:
            detail = response.text
            with contextlib.suppress(Exception):  # fall back to the raw body
                detail = response.json().get("detail", detail)
            raise ApiError(f"HTTP {response.status_code}: {detail}")
        if response.content:
            return response.json()
        return None

    # --- approvals ---------------------------------------------------------

    def list_pending_approvals(self, *, incident: str | None = None) -> Any:
        params = {"incident": incident} if incident else None
        return self._request("GET", "/v1/approvals", params=params)

    def get_approval(self, approval_id: str) -> Any:
        return self._request("GET", f"/v1/approvals/{approval_id}")

    def decide(self, approval_id: str, *, decision: str, notes: str | None) -> Any:
        return self._request(
            "POST",
            f"/v1/approvals/{approval_id}/decide",
            json={"decision": decision, "notes": notes},
        )

    # --- incidents ---------------------------------------------------------

    def list_incidents(self, *, status: str | None = None, reporter: str | None = None) -> Any:
        params = {k: v for k, v in {"status": status, "reporter": reporter}.items() if v}
        return self._request("GET", "/v1/incidents", params=params or None)

    def get_incident(self, incident_id: str) -> Any:
        return self._request("GET", f"/v1/incidents/{incident_id}")

    def create_incident(self, payload: dict[str, Any]) -> Any:
        return self._request("POST", "/v1/incidents", json=payload)

    def create_attachment(self, incident_id: str, payload: dict[str, Any]) -> Any:
        return self._request("POST", f"/v1/incidents/{incident_id}/attachments", json=payload)


def get_client() -> ApiClient:
    """Build a client from the environment. Tests monkeypatch this."""
    operator = os.environ.get("SENTINEL_OPERATOR")
    if not operator:
        raise ApiError("SENTINEL_OPERATOR is not set (who are you?)")
    return ApiClient(base_url=os.environ.get("SENTINEL_API_URL", _DEFAULT_URL), operator=operator)
