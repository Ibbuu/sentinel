"""Offline Helm rendering checks; set SENTINEL_HELM to a Helm executable."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[4] / "k8s" / "sentinel"
HELM = shutil.which(os.environ.get("SENTINEL_HELM", "helm"))
if "SENTINEL_HELM" in os.environ and HELM is None:
    raise RuntimeError("SENTINEL_HELM does not point to an executable Helm binary")
pytestmark = pytest.mark.skipif(HELM is None, reason="Helm is not installed")

VALID_VALUES = [
    "--set-string",
    "image.repository=registry.example/sentinel",
    "--set-string",
    f"image.digest=sha256:{'a' * 64}",
    "--set-string",
    "secrets.database.name=database",
    "--set-string",
    "secrets.llm.name=llm",
    "--set-string",
    "config.s3Bucket=bucket",
    "--set-string",
    "config.tenantId=00000000-0000-0000-0000-000000000001",
    "--set-string",
    "config.tenantName=default",
    "--set-string",
    "config.oidc.issuer=https://id.example",
    "--set-string",
    "config.oidc.audience=sentinel",
    "--set-json",
    'config.oidc.adminGroups=["admin"]',
]


def render(*overrides: str) -> subprocess.CompletedProcess[str]:
    assert HELM is not None
    return subprocess.run(
        [HELM, "template", "test", str(CHART), *VALID_VALUES, *overrides],
        capture_output=True,
        text=True,
        check=False,
    )


def test_stopped_by_default_and_restricted_active_only_service() -> None:
    result = render()
    assert result.returncode == 0, result.stderr
    resources = {doc["kind"]: doc for doc in yaml.safe_load_all(result.stdout) if doc}
    deploy = resources["Deployment"]["spec"]
    service = resources["Service"]["spec"]
    assert deploy["replicas"] == 0
    assert deploy["strategy"]["type"] == "Recreate"
    assert service["selector"] == deploy["selector"]["matchLabels"]
    pod = deploy["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    anti_affinity = pod["affinity"]["podAntiAffinity"][
        "requiredDuringSchedulingIgnoredDuringExecution"
    ]
    assert anti_affinity[0]["topologyKey"] == "kubernetes.io/hostname"
    assert anti_affinity[0]["labelSelector"]["matchLabels"] == service["selector"]
    container = pod["containers"][0]
    assert container["image"].endswith("@sha256:" + "a" * 64)
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    assert container["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert container["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert container["readinessProbe"]["httpGet"]["path"] == "/readyz"
    env = {item["name"]: item for item in container["env"]}
    assert env["SENTINEL_DATABASE_URL"]["valueFrom"]["secretKeyRef"]["name"] == "database"
    assert env["ANTHROPIC_API_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "llm"


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--set", "replicaCount=1"),
        ("--set-string", "image.digest=latest"),
        ("--set-string", "config.tenantId=not-a-uuid"),
        ("--set-string", "config.tenantName="),
        ("--set", "config.llmProvider=unknown"),
        ("--set-string", "config.oidc.issuer=http://id.example"),
        ("--set-string", "config.oidc.audience="),
        ("--set-json", "config.oidc.adminGroups=[]"),
        ("--set-string", "secrets.database.name="),
    ],
)
def test_invalid_deployment_configuration_fails(flag: str, value: str) -> None:
    result = render(flag, value)
    assert result.returncode != 0
    assert result.stderr


def test_openai_key_and_active_standby_replicas() -> None:
    result = render("--set", "replicaCount=2,config.llmProvider=openai")
    assert result.returncode == 0, result.stderr
    resources = {doc["kind"]: doc for doc in yaml.safe_load_all(result.stdout) if doc}
    deployment = resources["Deployment"]["spec"]
    assert deployment["replicas"] == 2
    env = deployment["template"]["spec"]["containers"][0]["env"]
    assert any(item["name"] == "OPENAI_API_KEY" for item in env)
    assert all(item["name"] != "ANTHROPIC_API_KEY" for item in env)


def test_custom_tenant_is_rendered() -> None:
    tenant = "9a7feeb9-2cf1-4d3a-91af-08e0d18df710"
    result = render("--set-string", f"config.tenantId={tenant},config.tenantName=customer")
    assert result.returncode == 0, result.stderr
    resources = {doc["kind"]: doc for doc in yaml.safe_load_all(result.stdout) if doc}
    env = resources["Deployment"]["spec"]["template"]["spec"]["containers"][0]["env"]
    values = {item["name"]: item.get("value") for item in env}
    assert values["SENTINEL_TENANT_ID"] == tenant
    assert values["SENTINEL_TENANT_NAME"] == "customer"


def test_optional_webhook_credentials_use_secret_references() -> None:
    result = render(
        "--set-string",
        "secrets.alertWebhook.name=alerts,secrets.slackWebhook.name=slack,secrets.metrics.name=metrics",
    )
    assert result.returncode == 0, result.stderr
    resources = {doc["kind"]: doc for doc in yaml.safe_load_all(result.stdout) if doc}
    env = resources["Deployment"]["spec"]["template"]["spec"]["containers"][0]["env"]
    by_name = {item["name"]: item for item in env}
    assert by_name["SENTINEL_ALERT_WEBHOOK_TOKEN"]["valueFrom"]["secretKeyRef"]["name"] == "alerts"
    assert by_name["SENTINEL_SLACK_WEBHOOK_URL"]["valueFrom"]["secretKeyRef"]["name"] == "slack"
    assert (
        by_name["SENTINEL_METRICS_BEARER_TOKEN"]["valueFrom"]["secretKeyRef"]["name"] == "metrics"
    )
