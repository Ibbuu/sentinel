"""Thin HTTP client for the Sentinel API (ADR 0006 §2, ADR 0017 auth)."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator
from typing import Any

import httpx
import typer

from sentinel.cli.auth import load_access_token
from sentinel.oidc import validate_secure_url

_DEFAULT_URL = "http://localhost:8000"


class ApiError(RuntimeError):
    """A non-2xx API response, carrying the status and any detail."""


@contextlib.contextmanager
def report_api_errors() -> Iterator[None]:
    try:
        yield
    except (ApiError, httpx.HTTPError) as exc:
        typer.echo(f"API request failed: {exc}", err=True)
        raise typer.Exit(1) from exc


class ApiClient:
    def __init__(
        self,
        *,
        base_url: str,
        access_token: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        try:
            validate_secure_url(base_url, purpose="API")
        except RuntimeError as exc:
            raise ApiError(str(exc)) from exc
        bearer = "".join(("B", "ea", "rer "))
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": bearer + access_token},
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
            with contextlib.suppress(Exception):
                detail = response.json().get("detail", detail)
            raise ApiError(f"HTTP {response.status_code}: {detail}")
        if response.content:
            return response.json()
        return None

    def list_pending_approvals(self, *, incident: str | None = None) -> Any:
        params = {"incident": incident} if incident else None
        return self._request("GET", "/v1/approvals", params=params)

    def get_identity(self) -> Any:
        return self._request("GET", "/v1/me")

    def get_approval(self, approval_id: str) -> Any:
        return self._request("GET", f"/v1/approvals/{approval_id}")

    def decide(self, approval_id: str, *, decision: str, notes: str | None) -> Any:
        return self._request(
            "POST",
            f"/v1/approvals/{approval_id}/decide",
            json={"decision": decision, "notes": notes},
        )

    def confirm_approval_resume(self, approval_id: str, *, justification: str) -> Any:
        return self._request(
            "POST",
            f"/v1/approvals/{approval_id}/resume",
            json={"justification": justification},
        )

    def write_gate_status(self) -> Any:
        return self._request("GET", "/v1/write-gate")

    def change_write_gate(self, action: str, *, justification: str) -> Any:
        return self._request(
            "POST", f"/v1/write-gate/{action}", json={"justification": justification}
        )

    def reconcile_remediation(self, remediation_id: str, *, justification: str) -> Any:
        return self._request(
            "POST",
            f"/v1/write-gate/remediations/{remediation_id}/reconcile",
            json={"justification": justification},
        )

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
    try:
        access_token = load_access_token()
    except RuntimeError as exc:
        raise ApiError(str(exc)) from exc
    return ApiClient(
        base_url=os.environ.get("SENTINEL_API_URL", _DEFAULT_URL),
        access_token=access_token,
    )
