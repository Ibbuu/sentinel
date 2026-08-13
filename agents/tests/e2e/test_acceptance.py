"""The §9 acceptance scenarios, end-to-end against the live system.

These are the tests that certify Phase 1 done (design §9). They drive the
real API — which runs the real Supervisor→…→RCA graph against the real EKS
cluster (via the MCP servers) and real Anthropic — exactly as an operator
would, and assert the incident reaches its terminal state.

The Chaos Mesh fault and the alert are simulated here by POSTing an
Alertmanager-shaped payload straight to the webhook, so the test is
self-contained; verifying that a *real* Alertmanager rule fires is a separate
manual step (see ``k8s/observability/``).
"""

from collections.abc import Callable
from typing import Any

import httpx
import pytest

pytestmark = pytest.mark.e2e

_ALERT = {
    "alerts": [
        {
            "status": "firing",
            "labels": {
                "alertname": "CartservicePodDown",
                "namespace": "online-boutique",
                "pod": "cartservice",
            },
            "annotations": {"summary": "cartservice is down"},
        }
    ]
}


def _pending_approval(api: httpx.Client, incident_id: str) -> Callable[[], Any]:
    def check() -> Any:
        rows = api.get("/v1/approvals", params={"incident": incident_id}).json()
        return rows[0] if rows else None

    return check


def _incident_status(api: httpx.Client, incident_id: str, *, want: str) -> Callable[[], Any]:
    def check() -> Any:
        detail = api.get(f"/v1/incidents/{incident_id}").json()
        return detail if detail["incident"]["status"] == want else None

    return check


def _trigger_alert(api: httpx.Client, auth: dict[str, str]) -> str:
    resp = api.post("/v1/alerts/alertmanager", json=_ALERT, headers=auth)
    assert resp.status_code == 202, resp.text
    ingested = resp.json()["ingested"]
    assert ingested and ingested[0]["deduped"] is False
    return str(ingested[0]["incident_id"])


def test_happy_path_approve(
    api: httpx.Client, webhook_auth: dict[str, str], wait_until: Callable[..., Any]
) -> None:
    incident_id = _trigger_alert(api, webhook_auth)

    approval = wait_until(_pending_approval(api, incident_id))
    assert approval["proposed_action"]["action_type"]  # a remediation was proposed

    decide = api.post(
        f"/v1/approvals/{approval['id']}/decide",
        json={"decision": "approved", "notes": "e2e approve"},
    )
    assert decide.status_code == 202

    detail = wait_until(_incident_status(api, incident_id, want="closed"))
    assert detail["remediations"][0]["status"] == "succeeded"
    assert detail["verifications"][0]["outcome"] == "succeeded"


def test_rejection_path(
    api: httpx.Client, webhook_auth: dict[str, str], wait_until: Callable[..., Any]
) -> None:
    incident_id = _trigger_alert(api, webhook_auth)

    approval = wait_until(_pending_approval(api, incident_id))
    decide = api.post(
        f"/v1/approvals/{approval['id']}/decide",
        json={"decision": "rejected", "notes": "e2e reject"},
    )
    assert decide.status_code == 202

    detail = wait_until(_incident_status(api, incident_id, want="failed_awaiting_human"))
    assert detail["remediations"] == []


def test_manual_trigger(api: httpx.Client, wait_until: Callable[..., Any]) -> None:
    resp = api.post(
        "/v1/incidents",
        json={
            "description": "checkout failing intermittently",
            "severity": "sev3",
            "suspected_service": "cartservice",
            "suspected_namespace": "online-boutique",
            "tags": ["e2e"],
        },
    )
    assert resp.status_code == 202, resp.text
    incident_id = str(resp.json()["incident_id"])

    approval = wait_until(_pending_approval(api, incident_id))
    api.post(
        f"/v1/approvals/{approval['id']}/decide",
        json={"decision": "approved", "notes": "e2e manual approve"},
    )
    wait_until(_incident_status(api, incident_id, want="closed"))
