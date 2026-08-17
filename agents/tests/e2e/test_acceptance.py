"""The §9 acceptance scenarios, end-to-end against the live system — driving the
*intelligent* remediation agent (ADR 0013) against REAL induced faults.

The old suite assumed "any alert → delete a pod → close". The agent no longer
works that way: it diagnoses the root cause and either applies the appropriate
fix (with approval) or escalates with a recommendation, and it will not take a
destructive action against a healthy service. So these tests induce genuine,
resolvable and un-resolvable faults with ``kubectl`` and assert the intelligent
outcome.

Opt-in only (``pytest -m e2e``); never in CI. Requires a live cluster with
``kubectl`` configured, the MCP servers, and the running Sentinel API (the local
process from ADR 0006). The fault workloads live in ``online-boutique`` and are
cleaned up after each test.
"""

import shutil
import subprocess
import time
from collections.abc import Callable, Iterator

import httpx
import pytest

pytestmark = pytest.mark.e2e

_NS = "online-boutique"

# A resolvable fault: OOMKilled because the memory limit is far below what the
# container needs. The agent should raise the limit and the service recovers.
_OOM_MANIFEST = """
apiVersion: apps/v1
kind: Deployment
metadata: {{name: {name}, namespace: {ns}}}
spec:
  replicas: 1
  selector: {{matchLabels: {{app: {name}}}}}
  template:
    metadata: {{labels: {{app: {name}}}}}
    spec:
      containers:
      - name: c
        image: polinux/stress
        command: ["stress"]
        args: ["--vm", "1", "--vm-bytes", "200M", "--vm-hang", "1"]
        resources: {{requests: {{memory: 50Mi}}, limits: {{memory: 80Mi}}}}
"""

# An un-resolvable-by-the-agent fault: the image tag does not exist and cannot be
# guessed. The agent should escalate with a recommendation.
_IMAGEPULL_MANIFEST = """
apiVersion: apps/v1
kind: Deployment
metadata: {{name: {name}, namespace: {ns}}}
spec:
  replicas: 1
  selector: {{matchLabels: {{app: {name}}}}}
  template:
    metadata: {{labels: {{app: {name}}}}}
    spec:
      containers:
      - name: c
        image: registry.invalid/nope:v9.9.9
"""


def _kubectl(*args: str, stdin: str | None = None, check: bool = True) -> None:
    subprocess.run(
        ["kubectl", *args],
        input=stdin,
        text=True,
        capture_output=True,
        check=check,
    )


@pytest.fixture
def fault() -> Iterator[Callable[[str, str], str]]:
    """Apply a fault Deployment (by name + manifest template) and delete it after
    the test. Skips the whole test if kubectl is unavailable."""
    if shutil.which("kubectl") is None:
        pytest.skip("kubectl not on PATH — the e2e fault tests need cluster access")
    created: list[str] = []

    def _make(name: str, manifest_tmpl: str) -> str:
        _kubectl("apply", "-f", "-", stdin=manifest_tmpl.format(name=name, ns=_NS))
        created.append(name)
        return name

    yield _make
    for name in created:
        _kubectl("delete", "deployment", name, "-n", _NS, "--ignore-not-found", check=False)


def _trigger(api: httpx.Client, auth: dict[str, str], alertname: str, service: str) -> str:
    payload = {
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": alertname, "namespace": _NS, "pod": service},
                "annotations": {"summary": f"{service} down"},
            }
        ]
    }
    resp = api.post("/v1/alerts/alertmanager", json=payload, headers=auth)
    assert resp.status_code == 202, resp.text
    ingested = resp.json()["ingested"]
    assert ingested and ingested[0]["deduped"] is False
    return str(ingested[0]["incident_id"])


_TERMINAL = {"closed", "failed", "failed_awaiting_human", "rejected", "escalated"}


def _drive_to_terminal(
    api: httpx.Client, incident_id: str, decision: str, wait_until: Callable[..., object]
) -> dict:
    """Decide every approval the loop produces (up to the cap) until the incident
    is terminal. A recommend-only incident produces no approval and still
    terminates."""
    decided: set[str] = set()

    def _terminal() -> object:
        for row in api.get("/v1/approvals", params={"incident": incident_id}).json():
            if row.get("decision") is None and row["id"] not in decided:
                api.post(
                    f"/v1/approvals/{row['id']}/decide",
                    json={"decision": decision, "notes": "e2e"},
                )
                decided.add(row["id"])
        detail = api.get(f"/v1/incidents/{incident_id}").json()
        return detail if detail["incident"]["status"] in _TERMINAL else None

    return wait_until(_terminal, timeout=420, interval=4)  # type: ignore[return-value]


def _await_pod_reason(service: str, reasons: set[str], wait_until: Callable[..., object]) -> None:
    """Wait until the fault has actually manifested before triggering."""

    def _seen() -> object:
        out = subprocess.run(
            ["kubectl", "get", "pods", "-n", _NS, "-l", f"app={service}", "-o", "wide"],
            text=True,
            capture_output=True,
            check=False,
        ).stdout
        return out if any(r in out for r in reasons) else None

    wait_until(_seen, timeout=120, interval=4)


def test_healthy_service_resolves(
    api: httpx.Client, webhook_auth: dict[str, str], wait_until: Callable[..., object]
) -> None:
    # A transient alarm on a healthy service: the agent must NOT take a
    # destructive action; it recognises the service is healthy and resolves.
    incident_id = _trigger(api, webhook_auth, "AcceptHealthy", "cartservice")
    detail = _drive_to_terminal(api, incident_id, "approved", wait_until)
    assert detail["incident"]["status"] == "closed"


def test_oom_is_auto_remediated(
    api: httpx.Client,
    webhook_auth: dict[str, str],
    wait_until: Callable[..., object],
    fault: Callable[[str, str], str],
) -> None:
    # A resolvable fault: the agent raises the memory limit and the service
    # recovers → closed with a succeeded remediation.
    svc = fault("acc-oom", _OOM_MANIFEST)
    _await_pod_reason(svc, {"OOMKilled", "CrashLoopBackOff"}, wait_until)
    incident_id = _trigger(api, webhook_auth, "AcceptOom", svc)
    detail = _drive_to_terminal(api, incident_id, "approved", wait_until)
    assert detail["incident"]["status"] == "closed"
    assert any(r["status"] == "succeeded" for r in detail["remediations"])


def test_imagepull_escalates_with_recommendation(
    api: httpx.Client,
    webhook_auth: dict[str, str],
    wait_until: Callable[..., object],
    fault: Callable[[str, str], str],
) -> None:
    # The correct image tag is unknowable from the cluster: the agent escalates
    # with a recommendation instead of guessing a destructive action.
    svc = fault("acc-img", _IMAGEPULL_MANIFEST)
    _await_pod_reason(svc, {"ImagePullBackOff", "ErrImagePull"}, wait_until)
    incident_id = _trigger(api, webhook_auth, "AcceptImg", svc)
    detail = _drive_to_terminal(api, incident_id, "approved", wait_until)
    assert detail["incident"]["status"] == "escalated"
    assert detail["remediations"] == []


def test_rejection_path(
    api: httpx.Client,
    webhook_auth: dict[str, str],
    wait_until: Callable[..., object],
    fault: Callable[[str, str], str],
) -> None:
    # A resolvable fault the operator rejects → failed_awaiting_human, no
    # remediation executed.
    svc = fault("acc-rej", _OOM_MANIFEST)
    _await_pod_reason(svc, {"OOMKilled", "CrashLoopBackOff"}, wait_until)
    incident_id = _trigger(api, webhook_auth, "AcceptRej", svc)
    detail = _drive_to_terminal(api, incident_id, "rejected", wait_until)
    assert detail["incident"]["status"] == "failed_awaiting_human"
    assert detail["remediations"] == []


def test_manual_trigger_is_owned(
    api: httpx.Client, wait_until: Callable[..., object], fault: Callable[[str, str], str]
) -> None:
    # A manually-reported incident on a resolvable fault is driven to resolution
    # the same way an alert is.
    svc = fault("acc-manual", _OOM_MANIFEST)
    _await_pod_reason(svc, {"OOMKilled", "CrashLoopBackOff"}, wait_until)
    resp = api.post(
        "/v1/incidents",
        json={
            "description": f"{svc} keeps restarting",
            "severity": "sev3",
            "suspected_service": svc,
            "suspected_namespace": _NS,
            "tags": ["e2e"],
        },
    )
    assert resp.status_code == 202, resp.text
    incident_id = str(resp.json()["incident_id"])
    detail = _drive_to_terminal(api, incident_id, "approved", wait_until)
    assert detail["incident"]["status"] in {"closed", "escalated"}


def test_healthy_dedup(api: httpx.Client, webhook_auth: dict[str, str]) -> None:
    # The same alert twice collapses into one incident (ADR 0007).
    first = _trigger(api, webhook_auth, "AcceptDedup", "cartservice")
    time.sleep(1)
    payload = {
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "AcceptDedup", "namespace": _NS, "pod": "cartservice"},
                "annotations": {"summary": "dup"},
            }
        ]
    }
    again = api.post("/v1/alerts/alertmanager", json=payload, headers=webhook_auth).json()
    assert again["ingested"][0]["deduped"] is True
    assert str(again["ingested"][0]["incident_id"]) == first
