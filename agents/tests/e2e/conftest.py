"""E2E fixtures — drive the *live* API against real EKS + real Anthropic.

Opt-in only (``pytest -m e2e``); never in CI. These talk to a running
Sentinel API (the local process from ADR 0006 decision (1), pointed at the
cluster via ``kubectl port-forward``). Configure with:

- ``SENTINEL_API_URL``            — the running API (default ``http://localhost:8000``)
- ``SENTINEL_OPERATOR``           — operator identity for the header
- ``SENTINEL_ALERT_WEBHOOK_TOKEN`` — the machine-webhook bearer token (ADR 0008),
  matching what the API was started with

If the API is unreachable, the whole tier skips with a clear message rather
than failing — you don't want a red suite just because the demo isn't up.
"""

import os
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

_API_URL = os.environ.get("SENTINEL_API_URL", "http://localhost:8000")
_OPERATOR = os.environ.get("SENTINEL_OPERATOR", "e2e-operator")
_WEBHOOK_TOKEN = os.environ.get("SENTINEL_ALERT_WEBHOOK_TOKEN", "")


@pytest.fixture(scope="session")
def api() -> Iterator[httpx.Client]:
    client = httpx.Client(
        base_url=_API_URL, headers={"X-Sentinel-Operator": _OPERATOR}, timeout=30.0
    )
    # The health probe below issues a request, which opens the client; a later
    # ``with client:`` would then raise "Cannot open a client instance more than
    # once", so close it explicitly in a finally instead of re-entering it.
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
    """The bearer header the Alertmanager webhook route requires (ADR 0008)."""
    if not _WEBHOOK_TOKEN:
        pytest.skip("SENTINEL_ALERT_WEBHOOK_TOKEN not set — cannot post to the alerts webhook")
    return {"Authorization": f"Bearer {_WEBHOOK_TOKEN}"}


@pytest.fixture
def wait_until() -> Callable[..., Any]:
    """Poll ``fn`` until it returns a truthy value or the timeout elapses.
    Real LLM latency means generous timeouts — an investigation to the approval
    interrupt can take a minute or two."""

    def _wait(fn: Callable[[], Any], *, timeout: float = 180.0, interval: float = 3.0) -> Any:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = fn()
            if result:
                return result
            time.sleep(interval)
        raise AssertionError(f"condition not met within {timeout}s")

    return _wait
