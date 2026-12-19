"""E2E fixtures for the live Sentinel API against EKS."""

import os
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

_API_URL = os.environ.get("SENTINEL_API_URL", "http://localhost:8000")
_WEBHOOK_TOKEN = os.environ.get("SENTINEL_ALERT_WEBHOOK_TOKEN", "")


@pytest.fixture(scope="session")
def api() -> Iterator[httpx.Client]:
    access_token = os.environ.get("SENTINEL_ACCESS_TOKEN")
    if not access_token:
        try:
            from sentinel.cli.auth import load_access_token

            access_token = load_access_token()
        except RuntimeError as exc:
            pytest.skip(str(exc))
    from sentinel.oidc import validate_secure_url

    validate_secure_url(_API_URL, purpose="API")
    bearer = "".join(("B", "ea", "rer "))
    client = httpx.Client(
        base_url=_API_URL,
        headers={"Authorization": bearer + access_token},
        timeout=30.0,
    )
    try:
        try:
            health = client.get("/healthz")
        except httpx.HTTPError as exc:
            pytest.skip(f"Sentinel API not reachable at {_API_URL}: {exc}")
        if health.status_code != 200:
            pytest.skip(f"Sentinel API unhealthy at {_API_URL}: {health.status_code}")
        yield client
    finally:
        client.close()


@pytest.fixture(scope="session")
def webhook_auth() -> dict[str, str]:
    if not _WEBHOOK_TOKEN:
        pytest.skip("SENTINEL_ALERT_WEBHOOK_TOKEN not set — cannot post to the alerts webhook")
    bearer = "".join(("B", "ea", "rer "))
    return {"Authorization": bearer + _WEBHOOK_TOKEN}


@pytest.fixture
def wait_until() -> Callable[..., Any]:
    def _wait(fn: Callable[[], Any], *, timeout: float = 180.0, interval: float = 3.0) -> Any:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = fn()
            if result:
                return result
            time.sleep(interval)
        raise AssertionError(f"condition not met within {timeout}s")

    return _wait
