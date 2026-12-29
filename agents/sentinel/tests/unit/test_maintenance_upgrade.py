"""Fail-closed maintenance sequencing without a Kubernetes cluster."""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from sentinel.maintenance.upgrade import Options, Upgrade, UpgradeError, _run, main, parse_args


@pytest.fixture
def options(tmp_path: Path) -> Options:
    chart = tmp_path / "chart"
    chart.mkdir()
    (chart / "Chart.yaml").write_text("name: sentinel")
    values = tmp_path / "values.yaml"
    values.write_text("{}")
    kubeconfig = tmp_path / "config"
    kubeconfig.write_text("{}")
    return Options(
        context="local",
        kubeconfig=kubeconfig,
        expected_server="https://cluster.example",
        namespace="sentinel-system",
        namespace_uid="namespace-uid",
        release="test",
        chart=chart,
        values=values,
        repository="registry.example/sentinel",
        digest="sha256:" + "a" * 64,
        runtime_secret="runtime",
        migration_secret="migration",
        backup_reference="backup-123",
        timeout=30,
    )


class FakeKube:
    def __init__(self) -> None:
        self.lock: dict[str, Any] | None = None
        self.secrets = {
            name: {
                "metadata": {"name": name, "uid": name, "resourceVersion": "1"},
                "data": {"url": "not-printed"},
            }
            for name in ("runtime", "migration", "llm")
        }
        self.secrets["llm"]["data"]["api-key"] = "not-printed"
        self.deployment: dict[str, Any] | None = None
        self.pods: list[dict[str, Any]] = []
        self.hpas: list[dict[str, Any]] = []
        self.job_status = "Complete"
        self.jobs: list[dict[str, Any]] = []
        self.events: list[str] = []
        self.conflict = False

    def verify_config(self) -> None:
        pass

    def get(self, kind: str, name: str) -> dict[str, Any] | None:
        if kind == "namespace":
            result = {"metadata": {"uid": "namespace-uid"}}
        elif kind == "secret":
            result = self.secrets.get(name)
        elif kind == "configmap":
            result = self.lock
        elif kind == "deployment":
            result = self.deployment
        elif kind == "job":
            result = {"status": {"conditions": [{"type": self.job_status, "status": "True"}]}}
        else:
            raise AssertionError(kind)
        return copy.deepcopy(result)

    def list_selected(self, kind: str, selector: str) -> list[dict[str, Any]]:
        assert kind == "pods"
        assert selector == "app.kubernetes.io/name=sentinel,app.kubernetes.io/instance=test"
        return copy.deepcopy(self.pods)

    def all(self, kind: str) -> list[dict[str, Any]]:
        assert kind == "horizontalpodautoscalers"
        return copy.deepcopy(self.hpas)

    def write(self, verb: str, document: dict[str, Any]) -> dict[str, Any]:
        document = copy.deepcopy(document)
        if document["kind"] == "ConfigMap":
            if self.conflict or (verb == "create" and self.lock is not None):
                raise UpgradeError("simulated optimistic concurrency conflict")
            if verb == "replace":
                assert self.lock is not None
                assert (
                    document["metadata"]["resourceVersion"]
                    == self.lock["metadata"]["resourceVersion"]
                )
            revision = int(self.lock["metadata"]["resourceVersion"]) + 1 if self.lock else 1
            document["metadata"].update(uid="lock-uid", resourceVersion=str(revision))
            self.lock = document
            self.events.append(document["data"]["phase"])
        elif document["kind"] == "Job":
            assert not self.pods
            assert self.deployment is not None and self.deployment["spec"]["replicas"] == 0
            self.jobs.append(document)
            self.events.append("job")
        else:
            raise AssertionError(document["kind"])
        return copy.deepcopy(document)


class FakeUpgrade(Upgrade):
    def __init__(self, options: Options, kube: FakeKube) -> None:
        super().__init__(options, kube)  # type: ignore[arg-type]
        self.fake_kube = kube

    def helm(self, action: str, replicas: int) -> str:
        if self.inputs is not None and self.input_digest() != self.inputs:
            raise UpgradeError("chart or values changed during maintenance")
        env = [
            {
                "name": "SENTINEL_DATABASE_URL",
                "valueFrom": {"secretKeyRef": {"name": "runtime", "key": "url"}},
            },
            {"name": "SENTINEL_TENANT_ID", "value": "00000000-0000-0000-0000-000000000001"},
            {"name": "SENTINEL_TENANT_NAME", "value": "default"},
        ]
        container = {
            "name": "sentinel",
            "image": f"{self.options.repository}@{self.options.digest}",
            "imagePullPolicy": "IfNotPresent",
            "env": env,
            "readinessProbe": {"httpGet": {"path": "/readyz"}},
            "livenessProbe": {"httpGet": {"path": "/healthz"}},
            "startupProbe": {"httpGet": {"path": "/healthz"}},
        }
        if action == "template":
            return yaml.safe_dump_all(
                [
                    {
                        "kind": "Service",
                        "metadata": {"name": "test-sentinel"},
                        "spec": {"selector": self.options.selector_labels, "type": "ClusterIP"},
                    },
                    {
                        "kind": "Deployment",
                        "metadata": {"name": "test-sentinel"},
                        "spec": {
                            "replicas": replicas,
                            "strategy": {"type": "Recreate"},
                            "selector": {"matchLabels": self.options.selector_labels},
                            "template": {
                                "metadata": {"labels": self.options.selector_labels},
                                "spec": {
                                    "serviceAccountName": "default",
                                    "automountServiceAccountToken": False,
                                    "containers": [container],
                                },
                            },
                        },
                    },
                ]
            )
        self.fake_kube.events.append(f"helm-{replicas}")
        self.fake_kube.deployment = {
            "metadata": {"generation": 1},
            "spec": {
                "replicas": replicas,
                "selector": {"matchLabels": self.options.selector_labels},
            },
            "status": {"observedGeneration": 1},
        }
        self.fake_kube.pods = (
            []
            if replicas == 0
            else [
                {
                    "metadata": {},
                    "spec": {"containers": [container]},
                    "status": {
                        "phase": "Running",
                        "conditions": [{"type": "Ready", "status": ready}],
                        "containerStatuses": [
                            {
                                "name": "sentinel",
                                "started": True,
                                "state": {"running": {"startedAt": "2026-01-01T00:00:00Z"}},
                            }
                        ],
                    },
                }
                for ready in ("True", "False")
            ]
        )
        return ""


@pytest.fixture
def fake_upgrade(options: Options) -> FakeUpgrade:
    return FakeUpgrade(options, FakeKube())


def _config(*args: Any, **kwargs: Any) -> str:
    return json.dumps({"clusters": [{"cluster": {"server": "https://cluster.example"}}]})


def test_complete_upgrade_preserves_persistent_completed_lock(fake_upgrade: FakeUpgrade) -> None:
    with patch("sentinel.maintenance.upgrade._run", side_effect=_config):
        fake_upgrade.execute()
    kube = fake_upgrade.fake_kube
    assert kube.events == [
        "preflight",
        "stopping",
        "helm-0",
        "migrating",
        "job",
        "starting",
        "helm-2",
        "complete",
    ]
    assert kube.lock is not None
    assert kube.lock["data"]["status"] == "complete"
    assert kube.lock["data"]["backupReference"] == "backup-123"
    job = kube.jobs[0]
    container = job["spec"]["template"]["spec"]["containers"][0]
    assert container["command"] == ["python", "-m", "sentinel.maintenance.migrate"]
    assert container["securityContext"]["readOnlyRootFilesystem"]
    assert {
        e["valueFrom"]["secretKeyRef"]["name"] for e in container["env"] if "valueFrom" in e
    } == {
        "runtime",
        "migration",
    }
    assert {e["name"]: e.get("value") for e in container["env"]}["SENTINEL_TENANT_ID"] == (
        "00000000-0000-0000-0000-000000000001"
    )


def test_failed_migration_leaves_lock_and_never_restarts(fake_upgrade: FakeUpgrade) -> None:
    fake_upgrade.fake_kube.job_status = "Failed"
    with (
        patch("sentinel.maintenance.upgrade._run", side_effect=_config),
        pytest.raises(UpgradeError, match="migration Job .* failed"),
    ):
        fake_upgrade.execute()
    assert fake_upgrade.fake_kube.lock is not None
    assert fake_upgrade.fake_kube.lock["data"]["phase"] == "migrating"
    assert fake_upgrade.fake_kube.lock["data"]["status"] == "running"
    assert "helm-2" not in fake_upgrade.fake_kube.events


def test_timed_out_migration_leaves_job_and_lock_for_reconciliation(
    fake_upgrade: FakeUpgrade,
) -> None:
    with (
        patch("sentinel.maintenance.upgrade._run", side_effect=_config),
        patch.object(
            fake_upgrade, "wait_migration", side_effect=UpgradeError("Job may still be running")
        ),
        pytest.raises(UpgradeError, match="still be running"),
    ):
        fake_upgrade.execute()
    assert len(fake_upgrade.fake_kube.jobs) == 1
    assert fake_upgrade.fake_kube.lock is not None
    assert fake_upgrade.fake_kube.lock["data"]["phase"] == "migrating"
    assert fake_upgrade.fake_kube.lock["data"]["status"] == "running"
    assert "helm-2" not in fake_upgrade.fake_kube.events


def test_existing_running_lock_blocks_all_mutations(fake_upgrade: FakeUpgrade) -> None:
    fake_upgrade.fake_kube.lock = {
        "metadata": {
            "uid": "u",
            "resourceVersion": "1",
            "labels": {
                "app.kubernetes.io/managed-by": "sentinel-maintenance",
                "app.kubernetes.io/instance": "test",
            },
        },
        "data": {
            "status": "running",
            "schemaVersion": "1",
        },
    }
    with (
        patch("sentinel.maintenance.upgrade._run", side_effect=_config),
        pytest.raises(UpgradeError, match="unfinished upgrade lock"),
    ):
        fake_upgrade.execute()
    assert fake_upgrade.fake_kube.events == []


def test_completed_lock_can_be_reacquired_with_version(fake_upgrade: FakeUpgrade) -> None:
    fake_upgrade.fake_kube.lock = {
        "metadata": {
            "uid": "lock-uid",
            "resourceVersion": "42",
            "labels": {
                "app.kubernetes.io/managed-by": "sentinel-maintenance",
                "app.kubernetes.io/instance": "test",
            },
        },
        "data": {"status": "complete", "schemaVersion": "1"},
    }
    with patch("sentinel.maintenance.upgrade._run", side_effect=_config):
        fake_upgrade.execute()
    assert fake_upgrade.fake_kube.lock is not None
    assert int(fake_upgrade.fake_kube.lock["metadata"]["resourceVersion"]) > 42


def test_unrelated_configmap_is_not_adopted(fake_upgrade: FakeUpgrade) -> None:
    fake_upgrade.fake_kube.lock = {
        "metadata": {"uid": "other", "resourceVersion": "1"},
        "data": {"status": "complete"},
    }
    with (
        patch("sentinel.maintenance.upgrade._run", side_effect=_config),
        pytest.raises(UpgradeError, match="not a recognized maintenance lock"),
    ):
        fake_upgrade.execute()
    assert fake_upgrade.fake_kube.events == []


def test_lock_conflict_stops_before_work(fake_upgrade: FakeUpgrade) -> None:
    fake_upgrade.fake_kube.conflict = True
    with (
        patch("sentinel.maintenance.upgrade._run", side_effect=_config),
        pytest.raises(UpgradeError, match="concurrency conflict"),
    ):
        fake_upgrade.execute()
    assert fake_upgrade.fake_kube.events == []


def test_hpa_fails_before_lock(fake_upgrade: FakeUpgrade) -> None:
    fake_upgrade.fake_kube.hpas = [
        {"spec": {"scaleTargetRef": {"kind": "Deployment", "name": "test-sentinel"}}}
    ]
    with (
        patch("sentinel.maintenance.upgrade._run", side_effect=_config),
        pytest.raises(UpgradeError, match="HPA targets"),
    ):
        fake_upgrade.execute()
    assert fake_upgrade.fake_kube.lock is None


def test_chart_changes_between_stopped_and_running_modes_fail_preflight(
    fake_upgrade: FakeUpgrade,
) -> None:
    helm = fake_upgrade.helm

    def conditional_chart(action: str, replicas: int) -> str:
        rendered = helm(action, replicas)
        if action == "template" and replicas == 2:
            documents = list(yaml.safe_load_all(rendered))
            documents[0]["spec"]["type"] = "LoadBalancer"
            return yaml.safe_dump_all(documents)
        return rendered

    with (
        patch.object(fake_upgrade, "helm", side_effect=conditional_chart),
        patch("sentinel.maintenance.upgrade._run", side_effect=_config),
        pytest.raises(UpgradeError, match="beyond replica count"),
    ):
        fake_upgrade.execute()
    assert fake_upgrade.fake_kube.lock is None


def test_chart_requires_liveness_startup_probe(fake_upgrade: FakeUpgrade) -> None:
    helm = fake_upgrade.helm

    def wrong_startup_probe(action: str, replicas: int) -> str:
        rendered = helm(action, replicas)
        if action == "template":
            documents = list(yaml.safe_load_all(rendered))
            container = documents[1]["spec"]["template"]["spec"]["containers"][0]
            container["startupProbe"]["httpGet"]["path"] = "/readyz"
            return yaml.safe_dump_all(documents)
        return rendered

    with (
        patch.object(fake_upgrade, "helm", side_effect=wrong_startup_probe),
        patch("sentinel.maintenance.upgrade._run", side_effect=_config),
        pytest.raises(UpgradeError, match="startup probes"),
    ):
        fake_upgrade.execute()
    assert fake_upgrade.fake_kube.lock is None


def test_changed_secret_fails_closed(fake_upgrade: FakeUpgrade) -> None:
    with patch("sentinel.maintenance.upgrade._run", side_effect=_config):
        original = fake_upgrade.preflight()
    fake_upgrade.fake_kube.secrets["runtime"]["metadata"]["resourceVersion"] = "2"
    with pytest.raises(UpgradeError, match="Secret changed"):
        fake_upgrade.verify_secrets(original)


def test_secret_change_after_shutdown_prevents_migration(fake_upgrade: FakeUpgrade) -> None:
    helm = fake_upgrade.helm

    def change_secret(action: str, replicas: int) -> str:
        result = helm(action, replicas)
        if action == "upgrade" and replicas == 0:
            fake_upgrade.fake_kube.secrets["runtime"]["metadata"]["resourceVersion"] = "2"
        return result

    with (
        patch.object(fake_upgrade, "helm", side_effect=change_secret),
        patch("sentinel.maintenance.upgrade._run", side_effect=_config),
        pytest.raises(UpgradeError, match="Secret changed"),
    ):
        fake_upgrade.execute()
    assert fake_upgrade.fake_kube.jobs == []
    assert fake_upgrade.fake_kube.lock is not None
    assert fake_upgrade.fake_kube.lock["data"]["phase"] == "stopping"


def test_unobserved_zero_replicas_do_not_allow_migration(fake_upgrade: FakeUpgrade) -> None:
    fake_upgrade.fake_kube.deployment = {
        "metadata": {"generation": 2},
        "spec": {"replicas": 0, "selector": {"matchLabels": fake_upgrade.options.selector_labels}},
        "status": {"observedGeneration": 1},
    }
    with (
        patch("sentinel.maintenance.upgrade.time.monotonic", side_effect=[0, 0, 31]),
        patch("sentinel.maintenance.upgrade.time.sleep"),
        pytest.raises(UpgradeError, match="timed out waiting"),
    ):
        fake_upgrade.wait_stopped()
    assert fake_upgrade.fake_kube.jobs == []


def test_restarted_deployment_blocks_migration(fake_upgrade: FakeUpgrade) -> None:
    fake_upgrade.fake_kube.deployment = {
        "metadata": {"generation": 1},
        "spec": {"replicas": 2},
        "status": {"observedGeneration": 1},
    }
    with pytest.raises(UpgradeError, match="restarted"):
        fake_upgrade.wait_stopped()
    assert fake_upgrade.fake_kube.jobs == []


def test_insecure_cluster_configuration_is_rejected(fake_upgrade: FakeUpgrade) -> None:
    insecure = json.dumps(
        {
            "clusters": [
                {"cluster": {"server": "https://cluster.example", "insecure-skip-tls-verify": True}}
            ]
        }
    )
    with (
        patch("sentinel.maintenance.upgrade._run", return_value=insecure),
        pytest.raises(UpgradeError, match="certificate verification"),
    ):
        fake_upgrade.preflight()
    assert fake_upgrade.fake_kube.lock is None


def test_values_changes_block_helm(fake_upgrade: FakeUpgrade) -> None:
    with patch("sentinel.maintenance.upgrade._run", side_effect=_config):
        fake_upgrade.preflight()
    fake_upgrade.options.values.write_text("changed")
    with pytest.raises(UpgradeError, match="chart or values changed"):
        fake_upgrade.helm("upgrade", 0)


def test_multiple_ready_pods_fail_closed(fake_upgrade: FakeUpgrade) -> None:
    fake_upgrade.helm("upgrade", 2)
    fake_upgrade.fake_kube.pods[1]["status"]["conditions"][0]["status"] = "True"
    with pytest.raises(UpgradeError, match="more than one"):
        fake_upgrade.wait_active_standby()


@pytest.mark.parametrize(
    "statuses",
    [
        [],
        [{"name": "sentinel", "started": False, "state": {"running": {}}}],
        [
            {
                "name": "sentinel",
                "started": True,
                "state": {"waiting": {"reason": "CrashLoopBackOff"}},
            }
        ],
    ],
)
def test_standby_must_have_a_started_running_container(
    fake_upgrade: FakeUpgrade, statuses: list[dict[str, Any]]
) -> None:
    fake_upgrade.helm("upgrade", 2)
    fake_upgrade.fake_kube.pods[1]["status"]["containerStatuses"] = statuses
    with (
        patch("sentinel.maintenance.upgrade.time.monotonic", side_effect=[0, 0, 31]),
        patch("sentinel.maintenance.upgrade.time.sleep"),
        pytest.raises(UpgradeError, match="timed out"),
    ):
        fake_upgrade.wait_active_standby()


def test_command_errors_do_not_echo_secret_output() -> None:
    with patch("sentinel.maintenance.upgrade.subprocess.run") as run:
        run.return_value.returncode = 1
        run.return_value.stderr = "sensitive data"
        with pytest.raises(UpgradeError) as error:
            _run(["kubectl", "get"])
    assert "sensitive" not in str(error.value)


def test_cli_requires_explicit_attestations() -> None:
    with pytest.raises(SystemExit):
        parse_args([])


@pytest.mark.parametrize("tracing_enabled", [False, True])
def test_preflight_renders_real_helm_chart(
    options: Options, monkeypatch: pytest.MonkeyPatch, tracing_enabled: bool
) -> None:
    helm = shutil.which(os.environ.get("SENTINEL_HELM", "helm"))
    if helm is None:
        pytest.skip("Helm is not installed")
    monkeypatch.setenv("PATH", str(Path(helm).parent) + os.pathsep + os.environ.get("PATH", ""))
    values = {
        "secrets": {"llm": {"name": "llm"}},
        "config": {
            "s3Bucket": "bucket",
            "tenantId": "00000000-0000-0000-0000-000000000001",
            "tenantName": "default",
            "oidc": {
                "issuer": "https://id.example",
                "audience": "sentinel",
                "adminGroups": ["admin"],
            },
        },
    }
    if tracing_enabled:
        values["secrets"]["tracing"] = {"name": "tracing"}
        values["config"]["tracing"] = {
            "endpoint": "https://tracing.example",
            "project": "sentinel",
            "samplingRate": "0.5",
        }
    options.values.write_text(yaml.safe_dump(values))
    chart = Path(__file__).resolve().parents[4] / "k8s" / "sentinel"
    kube = FakeKube()
    if tracing_enabled:
        kube.secrets["tracing"] = {
            "metadata": {"name": "tracing", "uid": "tracing", "resourceVersion": "1"},
            "data": {"api-key": "not-printed"},
        }
    upgrade = Upgrade(replace(options, chart=chart), kube)  # type: ignore[arg-type]

    def run(args: list[str], *, stdin: str | None = None) -> str:
        if args[0] == "kubectl":
            return _config()
        return _run(args, stdin=stdin)

    with patch("sentinel.maintenance.upgrade._run", side_effect=run):
        upgrade.preflight()
    assert upgrade.service_account == "default"
    assert upgrade.image_pull_policy == "IfNotPresent"
    if tracing_enabled:
        del kube.secrets["tracing"]
        with (
            patch("sentinel.maintenance.upgrade._run", side_effect=run),
            pytest.raises(UpgradeError, match="Secret tracing"),
        ):
            upgrade.preflight()


@pytest.mark.parametrize("job_status", ["Complete", "Failed"])
def test_cli_runs_real_helm_render_and_kubectl_protocol(
    options: Options, job_status: str, capsys: pytest.CaptureFixture[str]
) -> None:
    helm = shutil.which(os.environ.get("SENTINEL_HELM", "helm"))
    if helm is None:
        pytest.skip("Helm is not installed")
    options.values.write_text(
        yaml.safe_dump(
            {
                "secrets": {"llm": {"name": "llm"}},
                "config": {
                    "s3Bucket": "bucket",
                    "tenantId": "00000000-0000-0000-0000-000000000001",
                    "tenantName": "default",
                    "oidc": {
                        "issuer": "https://id.example",
                        "audience": "sentinel",
                        "adminGroups": ["admin"],
                    },
                },
            }
        )
    )
    chart = Path(__file__).resolve().parents[4] / "k8s" / "sentinel"
    options = replace(options, chart=chart)
    kube = FakeKube()
    kube.job_status = job_status
    fake_upgrade = FakeUpgrade(options, kube)
    real_run = subprocess.run
    invocations: list[list[str]] = []

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        invocations.append(args)
        if args[:2] == ["helm", "template"]:
            return real_run([helm, *args[1:]], **kwargs)
        if args[:2] == ["helm", "upgrade"]:
            replicas = int(
                next(value.split("=", 1)[1] for value in args if value.startswith("replicaCount="))
            )
            fake_upgrade.helm("upgrade", replicas)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        assert args[0] == "kubectl"
        assert args[1:7] == [
            "--kubeconfig",
            str(options.kubeconfig),
            "--context",
            options.context,
            "--namespace",
            options.namespace,
        ] or args[1:5] == ["--kubeconfig", str(options.kubeconfig), "--context", options.context]
        if "config" in args:
            output = _config()
        else:
            command = args[7:]
            verb, kind = command[:2]
            if verb == "get" and "-l" in command:
                output = json.dumps(
                    {"items": kube.list_selected(kind, command[command.index("-l") + 1])}
                )
            elif verb == "get" and kind == "horizontalpodautoscalers":
                output = json.dumps({"items": kube.all(kind)})
            elif verb == "get":
                obj = kube.get(kind, command[2])
                output = json.dumps(obj) if obj is not None else ""
            elif verb in ("create", "replace"):
                output = json.dumps(kube.write(verb, json.loads(kwargs["input"])))
            else:
                raise AssertionError(command)
        return subprocess.CompletedProcess(args, 0, stdout=output, stderr="")

    argv = [
        "--context",
        options.context,
        "--kubeconfig",
        str(options.kubeconfig),
        "--expected-server",
        options.expected_server,
        "--namespace",
        options.namespace,
        "--namespace-uid",
        options.namespace_uid,
        "--release",
        options.release,
        "--chart",
        str(options.chart),
        "--values",
        str(options.values),
        "--repository",
        options.repository,
        "--digest",
        options.digest,
        "--runtime-secret",
        options.runtime_secret,
        "--migration-secret",
        options.migration_secret,
        "--backup-reference",
        options.backup_reference,
        "--attest-verified-backup",
        "--attest-dedicated-database",
        "--attest-reconcilers-suspended",
    ]
    with patch("sentinel.maintenance.upgrade.subprocess.run", side_effect=run):
        result = main(argv)
    output = capsys.readouterr()
    assert kube.lock is not None
    assert len(kube.jobs) == 1
    assert all("not-printed" not in repr(args) for args in invocations)
    assert "not-printed" not in output.out + output.err
    if job_status == "Complete":
        assert result == 0
        assert kube.lock["data"]["status"] == "complete"
        assert "Remediation remains paused" in output.out
    else:
        assert result == 1
        assert kube.lock["data"]["phase"] == "migrating"
        assert kube.lock["data"]["status"] == "running"
        assert "helm-2" not in kube.events
