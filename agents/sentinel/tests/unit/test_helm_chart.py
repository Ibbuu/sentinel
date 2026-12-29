"""Offline Helm rendering checks; set SENTINEL_HELM to a Helm executable."""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[4] / "k8s" / "sentinel"
ALERT_CHART = CHART.parent / "sentinel-alerts"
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

ALERT_VALUES = [
    "--set-string",
    "job=sentinel-pods,targetNamespace=default",
    "--set-string",
    "ruleLabels.release=monitoring",
    "--set-string",
    "severity=warning",
    "--set-string",
    "window=10m,pending=2m",
    "--set",
    "expectedTargets=2,graphFailures=1,relayFailures=1,deadLetters=1,leadershipFailures=1,"
    "traceExportFailures=1,traceDropped=1",
]

SLO_VALUES = [
    "--set",
    "slo.enabled=true,slo.graphMinimum=10,slo.probeMinimumSamples=3",
    "--set-string",
    "slo.graphWindow=10m,slo.graphTarget=0.95,slo.probeWindow=10m,slo.probeTarget=0.95",
    "--set-string",
    "slo.probeJob=sentinel-probe,slo.probeInstance=https://sentinel.example/readyz",
]


def render(*overrides: str) -> subprocess.CompletedProcess[str]:
    assert HELM is not None
    return subprocess.run(
        [HELM, "template", "test", str(CHART), *VALID_VALUES, *overrides],
        capture_output=True,
        text=True,
        check=False,
    )


def render_alerts(*overrides: str) -> subprocess.CompletedProcess[str]:
    assert HELM is not None
    return subprocess.run(
        [HELM, "template", "test", str(ALERT_CHART), *overrides],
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


def test_audit_requires_explicit_preenrolled_collector_configuration() -> None:
    assert render("--set", "config.audit.enabled=true").returncode != 0
    assert (
        render(
            "--set",
            "config.audit.enabled=true",
            "--set-string",
            "config.audit.collectorUrl=https://collector.example/checkpoints",
        ).returncode
        != 0
    )
    result = render(
        "--set",
        "config.audit.enabled=true",
        "--set-string",
        "config.audit.collectorUrl=https://collector.example/checkpoints",
        "--set-string",
        "config.audit.streamId=00000000-0000-0000-0000-000000000002",
        "--set-string",
        "secrets.audit.name=audit",
    )
    assert result.returncode == 0, result.stderr
    resources = {doc["kind"]: doc for doc in yaml.safe_load_all(result.stdout) if doc}
    env = {
        item["name"]: item
        for item in resources["Deployment"]["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    assert env["SENTINEL_AUDIT_ENABLED"]["value"] == "true"
    assert env["SENTINEL_AUDIT_COLLECTOR_URL"]["value"].startswith("https://")
    assert env["SENTINEL_AUDIT_STREAM_ID"]["value"] == "00000000-0000-0000-0000-000000000002"
    assert env["SENTINEL_AUDIT_COLLECTOR_TOKEN"]["valueFrom"]["secretKeyRef"] == {
        "name": "audit",
        "key": "token",
    }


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


def test_llm_budget_is_opt_in_and_requires_explicit_values() -> None:
    assert render("--set", "config.llmBudget.enabled=true").returncode != 0
    assert render("--set-string", "config.llmBudget.inputPrice=2").returncode != 0
    result = render(
        "--set",
        "config.llmBudget.enabled=true",
        "--set-string",
        "config.llmBudget.monthlyTokenLimit=1000,config.llmBudget.monthlyUsdLimit=50,"
        "config.llmBudget.warningFraction=0.8,config.llmBudget.inputPrice=2,"
        "config.llmBudget.outputPrice=10,config.llmBudget.cacheReadPrice=0",
    )
    assert result.returncode == 0, result.stderr
    resources = {doc["kind"]: doc for doc in yaml.safe_load_all(result.stdout) if doc}
    env = resources["Deployment"]["spec"]["template"]["spec"]["containers"][0]["env"]
    values = {item["name"]: item.get("value") for item in env}
    assert values["SENTINEL_LLM_BUDGET_ENABLED"] == "true"
    assert values["SENTINEL_LLM_MONTHLY_TOKEN_LIMIT"] == "1000"
    assert values["SENTINEL_LLM_CACHE_READ_PRICE"] == "0"
    assert "SENTINEL_LLM_CACHE_CREATION_PRICE" not in values
    assert (
        render(
            "--set",
            "config.llmBudget.enabled=true",
            "--set-string",
            "config.llmBudget.monthlyTokenLimit=1000,config.llmBudget.monthlyUsdLimit=0,"
            "config.llmBudget.warningFraction=0.8,config.llmBudget.inputPrice=2,"
            "config.llmBudget.outputPrice=10",
        ).returncode
        != 0
    )


def test_node_models_prices_and_provider_cache_chart() -> None:
    budget = (
        "--set",
        "config.llmBudget.enabled=true,config.llmProviderPromptCaching=true",
        "--set-string",
        "config.llmBudget.monthlyTokenLimit=1000,config.llmBudget.monthlyUsdLimit=50,"
        "config.llmBudget.warningFraction=0.8,config.llmBudget.inputPrice=2,"
        "config.llmBudget.outputPrice=10",
        "--set-string",
        "config.llmNodeModels.planner=other",
    )
    assert render(*budget).returncode != 0
    result = render(
        *budget,
        "--set-json",
        'config.llmModelPrices={"other":{"input_per_million":"3","output_per_million":"4"}}',
    )
    assert result.returncode == 0, result.stderr
    resources = {doc["kind"]: doc for doc in yaml.safe_load_all(result.stdout) if doc}
    env = resources["Deployment"]["spec"]["template"]["spec"]["containers"][0]["env"]
    values = {item["name"]: item.get("value") for item in env}
    assert yaml.safe_load(values["SENTINEL_LLM_NODE_MODELS"]) == {"planner": "other"}
    assert yaml.safe_load(values["SENTINEL_LLM_MODEL_PRICES"])["other"]["input_per_million"] == "3"
    assert values["SENTINEL_LLM_PROVIDER_PROMPT_CACHING"] == "true"
    assert render("--set-string", "config.llmNodeModels.unknown=other").returncode != 0


def test_llm_budget_alerts_are_opt_in() -> None:
    result = render_alerts(*ALERT_VALUES, "--set", "llmBudget.enabled=true")
    assert result.returncode == 0, result.stderr
    docs = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
    rules = next(doc for doc in docs if doc["metadata"]["name"].endswith("-llm-budget"))
    assert {rule["alert"] for rule in rules["spec"]["groups"][0]["rules"]} == {
        "SentinelLLMBudgetSnapshotMissing",
        "SentinelLLMBudgetWarning",
        "SentinelLLMUsageUncertain",
        "SentinelLLMAccountingFailures",
    }


def test_llm_rate_limit_chart_configuration_and_alerts() -> None:
    assert render("--set", "config.llmRateLimit.enabled=true").returncode != 0
    assert render("--set", "config.llmRateLimit.requestsPerMinute=1").returncode != 0
    result = render(
        "--set",
        "config.llmRateLimit.enabled=true,config.llmRateLimit.requestsPerMinute=10,"
        "config.llmRateLimit.maxConcurrent=2,config.llmRateLimit.waitSeconds=5",
    )
    assert result.returncode == 0, result.stderr
    resources = {doc["kind"]: doc for doc in yaml.safe_load_all(result.stdout) if doc}
    env = resources["Deployment"]["spec"]["template"]["spec"]["containers"][0]["env"]
    values = {item["name"]: item.get("value") for item in env}
    assert values["SENTINEL_LLM_REQUESTS_PER_MINUTE"] == "10"
    assert values["SENTINEL_LLM_MAX_CONCURRENT"] == "2"
    assert values["SENTINEL_LLM_RATE_WAIT_SECONDS"] == "5"
    alerts = render_alerts(*ALERT_VALUES, "--set", "llmRateLimit.enabled=true")
    assert alerts.returncode == 0, alerts.stderr
    docs = [doc for doc in yaml.safe_load_all(alerts.stdout) if doc]
    rules = next(doc for doc in docs if doc["metadata"]["name"].endswith("-llm-rate"))
    assert {rule["alert"] for rule in rules["spec"]["groups"][0]["rules"]} == {
        "SentinelLLMRateStateFailures",
        "SentinelLLMRateTimeouts",
    }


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


def test_optional_tracing_uses_secret_and_explicit_configuration() -> None:
    result = render(
        "--set-string",
        "config.tracing.endpoint=https://tracing.example,config.tracing.project=sentinel,"
        "config.tracing.samplingRate=0.25,secrets.tracing.name=tracing",
    )
    assert result.returncode == 0, result.stderr
    resources = {doc["kind"]: doc for doc in yaml.safe_load_all(result.stdout) if doc}
    env = resources["Deployment"]["spec"]["template"]["spec"]["containers"][0]["env"]
    values = {item["name"]: item for item in env}
    assert values["SENTINEL_TRACING_ENDPOINT"]["value"] == "https://tracing.example"
    assert values["SENTINEL_TRACING_SAMPLING_RATE"]["value"] == "0.25"
    assert values["SENTINEL_TRACING_API_KEY"]["valueFrom"]["secretKeyRef"] == {
        "name": "tracing",
        "key": "api-key",
    }


@pytest.mark.parametrize(
    "values",
    [
        "config.tracing.endpoint=https://tracing.example",
        "config.tracing.endpoint=http://tracing.example,config.tracing.project=sentinel,"
        "config.tracing.samplingRate=0.5,secrets.tracing.name=tracing",
        "config.tracing.endpoint=https://user:password@tracing.example,"
        "config.tracing.project=sentinel,config.tracing.samplingRate=0.5,"
        "secrets.tracing.name=tracing",
        "config.tracing.endpoint=https://tracing.example,config.tracing.project=sentinel,"
        "config.tracing.samplingRate=0,secrets.tracing.name=tracing",
        "config.tracing.endpoint=https://tracing.example,config.tracing.project=sentinel,"
        "config.tracing.samplingRate=1.1,secrets.tracing.name=tracing",
    ],
)
def test_invalid_tracing_configuration_fails(values: str) -> None:
    result = render("--set-string", values)
    assert result.returncode != 0
    assert result.stderr


def test_self_alerts_are_disabled_by_default() -> None:
    result = render()
    assert result.returncode == 0, result.stderr
    assert all(doc["kind"] != "PrometheusRule" for doc in yaml.safe_load_all(result.stdout) if doc)
    assert render_alerts().returncode != 0


def test_self_alerts_render_scoped_rules_without_a_receiver() -> None:
    result = render_alerts(*ALERT_VALUES)
    assert result.returncode == 0, result.stderr
    docs = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
    rules = next(doc for doc in docs if doc["kind"] == "PrometheusRule")
    assert all(doc["kind"] != "AlertmanagerConfig" for doc in docs)
    assert rules["metadata"]["labels"]["release"] == "monitoring"
    alerts = rules["spec"]["groups"][0]["rules"]
    assert {rule["alert"] for rule in alerts} == {
        "SentinelInsufficientScrapeTargets",
        "SentinelLeaderNotObserved",
        "SentinelMultipleLeadersObserved",
        "SentinelGraphRunFailures",
        "SentinelRelayFailures",
        "SentinelDeadLetteredEvents",
        "SentinelLeadershipSessionFailures",
        "SentinelTraceExportFailures",
        "SentinelTraceRecordsDropped",
    }
    for rule in alerts:
        assert 'job="sentinel-pods"' in rule["expr"]
        assert 'namespace="default"' in rule["expr"]
        assert rule["for"] == "2m"
        assert rule["labels"]["severity"] == "warning"
        assert rule["labels"]["sentinel_namespace"] == "default"
        assert rule["labels"]["sentinel_scrape_job"] == "sentinel-pods"


def test_slo_rules_are_opt_in_and_require_explicit_values() -> None:
    default = render_alerts(*ALERT_VALUES)
    assert default.returncode == 0, default.stderr
    assert len([doc for doc in yaml.safe_load_all(default.stdout) if doc]) == 1
    assert render_alerts(*ALERT_VALUES, "--set", "slo.enabled=true").returncode != 0

    enabled = render_alerts(*ALERT_VALUES, *SLO_VALUES)
    assert enabled.returncode == 0, enabled.stderr
    docs = [doc for doc in yaml.safe_load_all(enabled.stdout) if doc]
    assert len(docs) == 2
    slo = next(doc for doc in docs if doc["metadata"]["name"].endswith("-slo"))
    rules = slo["spec"]["groups"][0]["rules"]
    assert {rule.get("record") for rule in rules if "record" in rule} == {
        "sentinel:slo_graph_execution:success_ratio",
        "sentinel:slo_api_probe:success_ratio",
    }
    assert {rule.get("alert") for rule in rules if "alert" in rule} == {
        "SentinelGraphReliabilitySLOViolation",
        "SentinelAPIAvailabilitySLOViolation",
        "SentinelSLOProbeDataInvalid",
    }
    graph = next(
        rule for rule in rules if rule.get("record", "").endswith("graph_execution:success_ratio")
    )
    assert 'outcome=~"completed|failed"' in graph["expr"]
    assert "cancelled" not in graph["expr"]
    assert 'job="sentinel-pods"' in graph["expr"]
    probe = next(
        rule for rule in rules if rule.get("record", "").endswith("api_probe:success_ratio")
    )
    assert 'job="sentinel-probe"' in probe["expr"]
    assert 'instance="https://sentinel.example/readyz"' in probe["expr"]


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--set-string", "slo.graphWindow="),
        ("--set-string", "slo.graphTarget=0"),
        ("--set-string", "slo.graphTarget=1.1"),
        ("--set", "slo.graphMinimum=0"),
        ("--set-string", "slo.probeJob="),
        ("--set-string", "slo.probeInstance="),
        ("--set-string", "slo.probeWindow=0m"),
        ("--set-string", "slo.probeTarget=1.1"),
        ("--set", "slo.probeMinimumSamples=0"),
    ],
)
def test_slo_rules_reject_incomplete_configuration(flag: str, value: str) -> None:
    result = render_alerts(*ALERT_VALUES, *SLO_VALUES, flag, value)
    assert result.returncode != 0
    assert result.stderr


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--set-string", "job="),
        ("--set-string", "targetNamespace="),
        ("--set-string", "ruleLabels.release="),
        ("--set-string", "severity="),
        ("--set-string", "window=0m"),
        ("--set-string", "pending=invalid"),
        ("--set", "expectedTargets=0"),
        ("--set", "graphFailures=0"),
        ("--set", "relayFailures=0"),
        ("--set", "deadLetters=0"),
        ("--set", "leadershipFailures=0"),
        ("--set", "traceExportFailures=0"),
        ("--set", "traceDropped=0"),
    ],
)
def test_self_alerts_reject_incomplete_configuration(flag: str, value: str) -> None:
    result = render_alerts(*ALERT_VALUES, flag, value)
    assert result.returncode != 0
    assert result.stderr


def run_promtool(tmp_path: Path, groups: list, tests: list) -> None:
    image = (
        "prom/prometheus@sha256:63805ebb8d2b3920190daf1cb14a60871b16fd38bed42b857a3182bc621f4996"
    )
    pull = subprocess.run(
        ["docker", "pull", "--quiet", image],
        capture_output=True,
        text=True,
        check=False,
    )
    assert pull.returncode == 0, pull.stdout + pull.stderr
    with tempfile.TemporaryDirectory(prefix="sentinel-promtool-") as directory:
        work = Path(directory)
        work.chmod(0o755)
        rules = work / "rules.yml"
        cases = work / "cases.yml"
        rules.write_text(yaml.safe_dump({"groups": groups}), encoding="utf-8")
        cases.write_text(
            yaml.safe_dump(
                {"rule_files": ["rules.yml"], "evaluation_interval": "1m", "tests": tests}
            ),
            encoding="utf-8",
        )
        rules.chmod(0o644)
        cases.chmod(0o644)
        run = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--network=none",
                "--mount",
                f"type=bind,source={work},target=/work,readonly",
                "--entrypoint=promtool",
                image,
                "test",
                "rules",
                "/work/cases.yml",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert run.returncode == 0, run.stdout + run.stderr


@pytest.mark.skipif(
    os.environ.get("SENTINEL_PROMTOOL_DOCKER") != "1",
    reason="set SENTINEL_PROMTOOL_DOCKER=1 to run Prometheus rule behavior tests",
)
def test_llm_budget_alert_behavior(tmp_path: Path) -> None:
    result = render_alerts(*ALERT_VALUES, "--set", "llmBudget.enabled=true")
    assert result.returncode == 0, result.stderr
    docs = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
    rule = next(doc for doc in docs if doc["metadata"]["name"].endswith("-llm-budget"))
    entries = rule["spec"]["groups"][0]["rules"]
    annotations = {entry["alert"]: entry["annotations"] for entry in entries}
    labels = {
        "severity": "warning",
        "sentinel_namespace": "default",
        "sentinel_scrape_job": "sentinel-pods",
    }

    def series(metric: str, values: str, extra: str = "") -> dict:
        return {
            "series": f'{metric}{{job="sentinel-pods",namespace="default",instance="a"{extra}}}',
            "values": values,
        }

    def expected(name: str, extra: dict | None = None) -> dict:
        return {
            "eval_time": "5m",
            "alertname": name,
            "exp_alerts": [
                {"exp_labels": {**labels, **(extra or {})}, "exp_annotations": annotations[name]}
            ],
        }

    common = [
        series("sentinel_llm_budget_enabled", "1x6"),
        series("sentinel_llm_budget_warning", "1x6", ',kind="tokens"'),
        series("sentinel_llm_usage_uncertain_calls", "1x6"),
    ]
    run_promtool(
        tmp_path,
        rule["spec"]["groups"],
        [
            {
                "input_series": [
                    *common,
                    series("sentinel_llm_budget_snapshot_timestamp_seconds", "0+60x6"),
                ],
                "alert_rule_test": [
                    expected(
                        "SentinelLLMBudgetWarning",
                        {
                            "job": "sentinel-pods",
                            "namespace": "default",
                            "instance": "a",
                            "kind": "tokens",
                        },
                    ),
                    expected(
                        "SentinelLLMUsageUncertain",
                        {"job": "sentinel-pods", "namespace": "default", "instance": "a"},
                    ),
                ],
            },
            {
                "input_series": [
                    *common,
                    series("sentinel_llm_budget_snapshot_timestamp_seconds", "0x6"),
                ],
                "alert_rule_test": [
                    expected("SentinelLLMBudgetSnapshotMissing"),
                    {"eval_time": "5m", "alertname": "SentinelLLMBudgetWarning", "exp_alerts": []},
                    {"eval_time": "5m", "alertname": "SentinelLLMUsageUncertain", "exp_alerts": []},
                ],
            },
        ],
    )


@pytest.mark.skipif(
    os.environ.get("SENTINEL_PROMTOOL_DOCKER") != "1",
    reason="set SENTINEL_PROMTOOL_DOCKER=1 to run Prometheus rule behavior tests",
)
def test_llm_rate_alert_behavior(tmp_path: Path) -> None:
    result = render_alerts(*ALERT_VALUES, "--set", "llmRateLimit.enabled=true")
    assert result.returncode == 0, result.stderr
    docs = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
    rule = next(doc for doc in docs if doc["metadata"]["name"].endswith("-llm-rate"))
    annotations = {
        entry["alert"]: entry["annotations"] for entry in rule["spec"]["groups"][0]["rules"]
    }
    labels = {
        "severity": "warning",
        "sentinel_namespace": "default",
        "sentinel_scrape_job": "sentinel-pods",
    }
    run_promtool(
        tmp_path,
        rule["spec"]["groups"],
        [
            {
                "input_series": [
                    {
                        "series": 'sentinel_llm_rate_state_failures_total{job="sentinel-pods",namespace="default",instance="a"}',
                        "values": "0 0 2 2 2 2 2",
                    },
                    {
                        "series": 'sentinel_llm_rate_timeouts_total{job="sentinel-pods",namespace="default",instance="a"}',
                        "values": "0 0 2 2 2 2 2",
                    },
                ],
                "alert_rule_test": [
                    {
                        "eval_time": "5m",
                        "alertname": name,
                        "exp_alerts": [
                            {"exp_labels": labels, "exp_annotations": annotations[name]}
                        ],
                    }
                    for name in ("SentinelLLMRateStateFailures", "SentinelLLMRateTimeouts")
                ],
            }
        ],
    )


@pytest.mark.skipif(
    os.environ.get("SENTINEL_PROMTOOL_DOCKER") != "1",
    reason="set SENTINEL_PROMTOOL_DOCKER=1 to run Prometheus rule behavior tests",
)
def test_self_alerts_with_promtool(tmp_path: Path) -> None:
    result = render_alerts(*ALERT_VALUES)
    assert result.returncode == 0, result.stderr
    rule = next(doc for doc in yaml.safe_load_all(result.stdout) if doc)
    annotations = {
        entry["alert"]: entry["annotations"] for entry in rule["spec"]["groups"][0]["rules"]
    }
    labels = {
        "severity": "warning",
        "sentinel_namespace": "default",
        "sentinel_scrape_job": "sentinel-pods",
    }

    def expected(name: str) -> dict:
        return {
            "eval_time": "5m",
            "alertname": name,
            "exp_alerts": [{"exp_labels": labels, "exp_annotations": annotations[name]}],
        }

    def series(metric: str, pod: str, values: str) -> dict:
        return {
            "series": f'{metric}{{job="sentinel-pods",namespace="default",pod="{pod}"}}',
            "values": values,
        }

    healthy_targets = [series("up", "a", "1x6"), series("up", "b", "1x6")]
    tests = [
        {
            "input_series": [],
            "alert_rule_test": [
                {
                    "eval_time": "1m",
                    "alertname": "SentinelLeaderNotObserved",
                    "exp_alerts": [],
                },
                expected("SentinelInsufficientScrapeTargets"),
                expected("SentinelLeaderNotObserved"),
            ],
        },
        {
            "input_series": [
                {
                    "series": 'up{job="sentinel-pods",namespace="other",pod="a"}',
                    "values": "1x6",
                },
                {
                    "series": 'sentinel_leader{job="other-job",namespace="default",pod="a"}',
                    "values": "1x6",
                },
            ],
            "alert_rule_test": [
                expected("SentinelInsufficientScrapeTargets"),
                expected("SentinelLeaderNotObserved"),
            ],
        },
        {
            "input_series": [series("up", "a", "1x6"), series("sentinel_leader", "a", "1x6")],
            "alert_rule_test": [expected("SentinelInsufficientScrapeTargets")],
        },
        {
            "input_series": healthy_targets
            + [series("sentinel_leader", pod, "1x6") for pod in ("a", "b")],
            "alert_rule_test": [expected("SentinelMultipleLeadersObserved")],
        },
        {
            "input_series": healthy_targets
            + [
                series("sentinel_leader", "a", "1x6"),
                series("sentinel_leader", "b", "0x6"),
                series("sentinel_graph_run_failures_total", "a", "0+1x6"),
                series("sentinel_event_relay_pass_failures_total", "a", "0+1x6"),
                series("sentinel_leadership_session_failures_total", "a", "0+1x6"),
                series("sentinel_trace_export_failures_total", "a", "0+1x6"),
                series("sentinel_trace_records_dropped_total", "a", "0+1x6"),
                {
                    "series": 'sentinel_event_deliveries_total{job="sentinel-pods",'
                    'namespace="default",pod="a",outcome="dead_lettered"}',
                    "values": "0+1x6",
                },
            ],
            "alert_rule_test": [
                expected("SentinelGraphRunFailures"),
                expected("SentinelRelayFailures"),
                expected("SentinelDeadLetteredEvents"),
                expected("SentinelLeadershipSessionFailures"),
                expected("SentinelTraceExportFailures"),
                expected("SentinelTraceRecordsDropped"),
                {"eval_time": "5m", "alertname": "SentinelLeaderNotObserved", "exp_alerts": []},
                {
                    "eval_time": "5m",
                    "alertname": "SentinelInsufficientScrapeTargets",
                    "exp_alerts": [],
                },
                {
                    "eval_time": "5m",
                    "alertname": "SentinelMultipleLeadersObserved",
                    "exp_alerts": [],
                },
            ],
        },
    ]
    run_promtool(tmp_path, rule["spec"]["groups"], tests)


@pytest.mark.skipif(
    os.environ.get("SENTINEL_PROMTOOL_DOCKER") != "1",
    reason="set SENTINEL_PROMTOOL_DOCKER=1 to run Prometheus rule behavior tests",
)
def test_slo_rules_with_promtool(tmp_path: Path) -> None:
    result = render_alerts(*ALERT_VALUES, *SLO_VALUES)
    assert result.returncode == 0, result.stderr
    docs = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
    slo = next(doc for doc in docs if doc["metadata"]["name"].endswith("-slo"))
    groups = slo["spec"]["groups"]
    annotations = {
        rule["alert"]: rule["annotations"] for rule in groups[0]["rules"] if "alert" in rule
    }
    labels = {
        "severity": "warning",
        "sentinel_namespace": "default",
        "sentinel_scrape_job": "sentinel-pods",
    }

    def alert(name: str, fires: bool) -> dict:
        return {
            "eval_time": "5m",
            "alertname": name,
            "exp_alerts": [{"exp_labels": labels, "exp_annotations": annotations[name]}]
            if fires
            else [],
        }

    def graph(outcome: str, values: str) -> dict:
        return {
            "series": 'sentinel_graph_run_duration_seconds_count{job="sentinel-pods",'
            f'namespace="default",pod="a",outcome="{outcome}"' + "}",
            "values": values,
        }

    def probe(values: str, extra: str = "") -> dict:
        return {
            "series": 'probe_success{job="sentinel-probe",'
            f'instance="https://sentinel.example/readyz"{extra}' + "}",
            "values": values,
        }

    ratio_labels = '{sentinel_namespace="default",sentinel_scrape_job="sentinel-pods"}'
    tests = [
        {
            "input_series": [],
            "alert_rule_test": [
                alert("SentinelSLOProbeDataInvalid", True),
                alert("SentinelGraphReliabilitySLOViolation", False),
                alert("SentinelAPIAvailabilitySLOViolation", False),
            ],
            "promql_expr_test": [
                {
                    "expr": "sentinel:slo_graph_execution:success_ratio",
                    "eval_time": "5m",
                    "exp_samples": [],
                },
                {
                    "expr": "sentinel:slo_api_probe:success_ratio",
                    "eval_time": "5m",
                    "exp_samples": [],
                },
            ],
        },
        {
            "input_series": [
                graph("completed", "0+3x6"),
                graph("failed", "0+1x6"),
                graph("cancelled", "0+100x6"),
                probe("1x6"),
            ],
            "alert_rule_test": [
                alert("SentinelGraphReliabilitySLOViolation", True),
                alert("SentinelAPIAvailabilitySLOViolation", False),
                alert("SentinelSLOProbeDataInvalid", False),
            ],
            "promql_expr_test": [
                {
                    "expr": "sentinel:slo_graph_execution:success_ratio",
                    "eval_time": "5m",
                    "exp_samples": [
                        {
                            "labels": "sentinel:slo_graph_execution:success_ratio" + ratio_labels,
                            "value": 0.75,
                        }
                    ],
                },
                {
                    "expr": "sentinel:slo_api_probe:success_ratio",
                    "eval_time": "5m",
                    "exp_samples": [
                        {
                            "labels": "sentinel:slo_api_probe:success_ratio" + ratio_labels,
                            "value": 1,
                        }
                    ],
                },
            ],
        },
        {
            "input_series": [probe("0x6")],
            "alert_rule_test": [
                alert("SentinelAPIAvailabilitySLOViolation", True),
                alert("SentinelSLOProbeDataInvalid", False),
                alert("SentinelGraphReliabilitySLOViolation", False),
            ],
        },
        {
            "input_series": [probe("1x6", ',source="one"'), probe("1x6", ',source="two"')],
            "alert_rule_test": [
                alert("SentinelSLOProbeDataInvalid", True),
                alert("SentinelAPIAvailabilitySLOViolation", False),
            ],
            "promql_expr_test": [
                {
                    "expr": "sentinel:slo_api_probe:success_ratio",
                    "eval_time": "5m",
                    "exp_samples": [],
                },
            ],
        },
        {
            "input_series": [probe("1 _ _ _ _ _")],
            "alert_rule_test": [alert("SentinelSLOProbeDataInvalid", True)],
        },
        {
            "input_series": [probe("1 1 1 stale _ _")],
            "alert_rule_test": [
                alert("SentinelSLOProbeDataInvalid", True),
                alert("SentinelAPIAvailabilitySLOViolation", False),
            ],
            "promql_expr_test": [
                {
                    "expr": "sentinel:slo_api_probe:success_ratio",
                    "eval_time": "5m",
                    "exp_samples": [],
                },
            ],
        },
        {
            "input_series": [probe("2x6")],
            "alert_rule_test": [
                alert("SentinelSLOProbeDataInvalid", True),
                alert("SentinelAPIAvailabilitySLOViolation", False),
            ],
            "promql_expr_test": [
                {
                    "expr": "sentinel:slo_api_probe:success_ratio",
                    "eval_time": "5m",
                    "exp_samples": [],
                },
            ],
        },
        {
            "input_series": [probe("NaN NaN NaN NaN NaN NaN")],
            "alert_rule_test": [alert("SentinelSLOProbeDataInvalid", True)],
        },
        {
            "input_series": [graph("completed", "0+1x6"), graph("failed", "0x6"), probe("1x6")],
            "alert_rule_test": [alert("SentinelGraphReliabilitySLOViolation", False)],
            "promql_expr_test": [
                {
                    "expr": "sentinel:slo_graph_execution:success_ratio",
                    "eval_time": "5m",
                    "exp_samples": [],
                },
            ],
        },
    ]
    run_promtool(tmp_path, groups, tests)
