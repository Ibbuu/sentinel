"""External, fail-closed maintenance upgrades for a dedicated deployment."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


class UpgradeError(RuntimeError):
    """An upgrade safety condition or command failed."""


@dataclass(frozen=True)
class Options:
    context: str
    kubeconfig: Path
    expected_server: str
    namespace: str
    namespace_uid: str
    release: str
    chart: Path
    values: Path
    repository: str
    digest: str
    runtime_secret: str
    migration_secret: str
    backup_reference: str
    timeout: int

    @property
    def deployment(self) -> str:
        return f"{self.release}-sentinel"

    @property
    def lock(self) -> str:
        return f"{self.release}-sentinel-upgrade"

    @property
    def selector(self) -> str:
        return f"app.kubernetes.io/name=sentinel,app.kubernetes.io/instance={self.release}"

    @property
    def selector_labels(self) -> dict[str, str]:
        return {"app.kubernetes.io/name": "sentinel", "app.kubernetes.io/instance": self.release}


def _run(args: list[str], *, stdin: str | None = None) -> str:
    try:
        result = subprocess.run(
            args, input=stdin, text=True, capture_output=True, check=False, timeout=120
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpgradeError(f"could not execute {args[0]}") from exc
    if result.returncode:
        # A failed command may include secret material in its output.
        raise UpgradeError(f"{args[0]} {args[1]} failed (exit {result.returncode})")
    return result.stdout


class Kubernetes:
    def __init__(self, options: Options) -> None:
        self.options = options
        self.config_digest = hashlib.sha256(options.kubeconfig.read_bytes()).digest()

    def verify_config(self) -> None:
        if hashlib.sha256(self.options.kubeconfig.read_bytes()).digest() != self.config_digest:
            raise UpgradeError("kubeconfig changed during maintenance")

    def command(self, *args: str, stdin: str | None = None) -> str:
        self.verify_config()
        return _run(
            [
                "kubectl",
                "--kubeconfig",
                str(self.options.kubeconfig),
                "--context",
                self.options.context,
                "--namespace",
                self.options.namespace,
                *args,
            ],
            stdin=stdin,
        )

    def get(self, kind: str, name: str) -> dict[str, Any] | None:
        result = self.command("get", kind, name, "--ignore-not-found", "-o", "json")
        return json.loads(result) if result.strip() else None

    def list_selected(self, kind: str, selector: str) -> list[dict[str, Any]]:
        return json.loads(self.command("get", kind, "-l", selector, "-o", "json"))["items"]

    def all(self, kind: str) -> list[dict[str, Any]]:
        return json.loads(self.command("get", kind, "-o", "json"))["items"]

    def write(self, verb: str, document: dict[str, Any]) -> dict[str, Any]:
        return json.loads(self.command(verb, "-f", "-", "-o", "json", stdin=json.dumps(document)))


class Upgrade:
    def __init__(self, options: Options, kube: Kubernetes) -> None:
        self.options = options
        self.kube = kube
        self.run_id = uuid.uuid4().hex
        self.lock: dict[str, Any] | None = None
        self.phase = "preflight"
        self.inputs: str | None = None
        self.service_account: str | None = None
        self.image_pull_policy: str | None = None
        self.tenant_id: str | None = None
        self.tenant_name: str | None = None

    def input_digest(self) -> str:
        digest = hashlib.sha256()
        for path in sorted(self.options.chart.rglob("*")):
            if path.is_symlink():
                raise UpgradeError("chart must not contain symbolic links")
            if path.is_file():
                digest.update(str(path.relative_to(self.options.chart)).encode())
                digest.update(b"\0")
                digest.update(path.read_bytes())
                digest.update(b"\0")
        digest.update(self.options.values.read_bytes())
        return digest.hexdigest()

    def helm(self, action: str, replicas: int) -> str:
        o = self.options
        self.kube.verify_config()
        if self.inputs is not None and self.input_digest() != self.inputs:
            raise UpgradeError("chart or values changed during maintenance")
        overrides = [
            "--set-string",
            f"image.repository={o.repository}",
            "--set-string",
            f"image.digest={o.digest}",
            "--set-string",
            f"secrets.database.name={o.runtime_secret}",
            "--set-string",
            "secrets.database.key=url",
            "--set",
            f"replicaCount={replicas}",
        ]
        if action == "template":
            args = ["template", o.release, str(o.chart)]
        else:
            args = ["upgrade", "--install", o.release, str(o.chart), "--reset-values"]
        return _run(
            [
                "helm",
                *args,
                "--kubeconfig",
                str(o.kubeconfig),
                "--kube-context",
                o.context,
                "--namespace",
                o.namespace,
                "--values",
                str(o.values),
                *overrides,
            ]
        )

    def acquire(self) -> None:
        o = self.options
        existing = self.kube.get("configmap", o.lock)
        document: dict[str, Any] = {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {
                "name": o.lock,
                "namespace": o.namespace,
                "labels": {
                    "app.kubernetes.io/managed-by": "sentinel-maintenance",
                    "app.kubernetes.io/instance": o.release,
                },
            },
            "data": {
                "schemaVersion": "1",
                "status": "running",
                "phase": self.phase,
                "runId": self.run_id,
                "backupReference": o.backup_reference,
            },
        }
        if existing is None:
            self.lock = self.kube.write("create", document)
        else:
            labels = existing.get("metadata", {}).get("labels", {})
            if (
                labels.get("app.kubernetes.io/managed-by") != "sentinel-maintenance"
                or labels.get("app.kubernetes.io/instance") != o.release
                or existing.get("data", {}).get("schemaVersion") != "1"
            ):
                raise UpgradeError("existing ConfigMap is not a recognized maintenance lock")
            if existing.get("data", {}).get("status") != "complete":
                raise UpgradeError("an unfinished upgrade lock already exists")
            document["metadata"]["resourceVersion"] = existing["metadata"]["resourceVersion"]
            document["metadata"]["uid"] = existing["metadata"]["uid"]
            self.lock = self.kube.write("replace", document)

    def record(self, phase: str, *, status: str = "running") -> None:
        if self.lock is None:
            raise UpgradeError("upgrade lock is not held")
        self.lock["data"]["phase"] = phase
        self.lock["data"]["status"] = status
        self.lock = self.kube.write("replace", self.lock)
        self.phase = phase
        print(f"Upgrade phase: {phase}", flush=True)

    def preflight(self) -> tuple[dict[str, Any], dict[str, Any]]:
        o = self.options
        self.kube.verify_config()
        config = json.loads(
            _run(
                [
                    "kubectl",
                    "--kubeconfig",
                    str(o.kubeconfig),
                    "--context",
                    o.context,
                    "config",
                    "view",
                    "--minify",
                    "-o",
                    "json",
                ]
            )
        )
        clusters = config.get("clusters", [])
        if len(clusters) != 1 or clusters[0]["cluster"].get("server") != o.expected_server:
            raise UpgradeError("selected Kubernetes server does not match the confirmed server")
        if not o.expected_server.startswith("https://") or clusters[0]["cluster"].get(
            "insecure-skip-tls-verify"
        ):
            raise UpgradeError("Kubernetes API must use HTTPS with certificate verification")
        namespace = self.kube.get("namespace", o.namespace)
        if namespace is None or namespace["metadata"]["uid"] != o.namespace_uid:
            raise UpgradeError("namespace UID does not match the confirmed namespace")
        secrets = []
        for name in (o.runtime_secret, o.migration_secret):
            secret = self.kube.get("secret", name)
            if secret is None or not secret.get("data", {}).get("url"):
                raise UpgradeError(f"Secret {name} must contain a nonempty url key")
            secrets.append(secret)
        if o.runtime_secret == o.migration_secret:
            raise UpgradeError("runtime and migration Secrets must be distinct")
        for autoscaler in self.kube.all("horizontalpodautoscalers"):
            target = autoscaler.get("spec", {}).get("scaleTargetRef", {})
            if target.get("kind") == "Deployment" and target.get("name") == o.deployment:
                raise UpgradeError("an HPA targets the Sentinel deployment")
        self.inputs = self.input_digest()
        documents = [d for d in yaml.safe_load_all(self.helm("template", 0)) if d]
        if sorted(doc.get("kind") for doc in documents) != ["Deployment", "Service"]:
            raise UpgradeError("chart must render exactly one deployment and one service")
        active_documents = [d for d in yaml.safe_load_all(self.helm("template", 2)) if d]
        if sorted(doc.get("kind") for doc in active_documents) != ["Deployment", "Service"]:
            raise UpgradeError("active chart must render exactly one deployment and one service")
        active_deployment = next(doc for doc in active_documents if doc["kind"] == "Deployment")
        if active_deployment["spec"]["replicas"] != 2:
            raise UpgradeError("chart did not render two active-standby replicas")
        normalized = copy.deepcopy(active_documents)
        next(doc for doc in normalized if doc["kind"] == "Deployment")["spec"]["replicas"] = 0
        if sorted(documents, key=lambda doc: doc["kind"]) != sorted(
            normalized, key=lambda doc: doc["kind"]
        ):
            raise UpgradeError(
                "chart differs between stopped and active modes beyond replica count"
            )
        if any(
            doc.get("metadata", {}).get("annotations", {}).get("helm.sh/hook") for doc in documents
        ):
            raise UpgradeError("Helm hooks are not permitted during maintenance")
        deployments = [d for d in documents if d.get("kind") == "Deployment"]
        if len(deployments) != 1 or deployments[0]["metadata"]["name"] != o.deployment:
            raise UpgradeError("chart did not render the expected deployment")
        deployment = deployments[0]["spec"]
        if deployment["replicas"] != 0:
            raise UpgradeError("chart did not render a stopped deployment")
        if deployment["strategy"]["type"] != "Recreate":
            raise UpgradeError("chart must use the Recreate deployment strategy")
        if (
            deployment["selector"].get("matchLabels") != o.selector_labels
            or deployment["selector"].get("matchExpressions")
            or deployment["template"]["metadata"]["labels"] != o.selector_labels
        ):
            raise UpgradeError("chart did not render the expected executor pod selector")
        service = next(doc for doc in documents if doc["kind"] == "Service")
        if (
            service["metadata"]["name"] != o.deployment
            or service["spec"]["selector"] != o.selector_labels
            or service["spec"]["type"] != "ClusterIP"
        ):
            raise UpgradeError("chart did not render the expected active-only service")
        pod_spec = deployment["template"]["spec"]
        if (
            pod_spec.get("initContainers")
            or pod_spec.get("automountServiceAccountToken") is not False
        ):
            raise UpgradeError("chart pod has unexpected initialization or API token access")
        self.service_account = pod_spec["serviceAccountName"]
        container = pod_spec["containers"]
        if len(container) != 1 or container[0]["image"] != f"{o.repository}@{o.digest}":
            raise UpgradeError("chart did not render the confirmed image")
        if (
            container[0]["readinessProbe"]["httpGet"]["path"] != "/readyz"
            or container[0]["livenessProbe"]["httpGet"]["path"] != "/healthz"
            or container[0]["startupProbe"]["httpGet"]["path"] != "/healthz"
        ):
            raise UpgradeError("chart must use Sentinel readiness, liveness, and startup probes")
        self.image_pull_policy = container[0]["imagePullPolicy"]
        env = {item["name"]: item for item in container[0]["env"]}
        self.tenant_id = env.get("SENTINEL_TENANT_ID", {}).get("value")
        self.tenant_name = env.get("SENTINEL_TENANT_NAME", {}).get("value")
        try:
            if self.tenant_id is None or str(uuid.UUID(self.tenant_id)) != self.tenant_id:
                raise ValueError("invalid tenant ID")
        except ValueError as exc:
            raise UpgradeError("chart must render a canonical tenant UUID") from exc
        if not self.tenant_name or self.tenant_name.strip() != self.tenant_name:
            raise UpgradeError("chart must render a nonempty tenant name")
        secret_ref = env["SENTINEL_DATABASE_URL"]["valueFrom"]["secretKeyRef"]
        if secret_ref != {"name": o.runtime_secret, "key": "url"}:
            raise UpgradeError("chart did not render the confirmed runtime Secret and key")
        for item in env.values():
            ref = item.get("valueFrom", {}).get("secretKeyRef")
            if ref:
                secret = self.kube.get("secret", ref["name"])
                if secret is None or not secret.get("data", {}).get(ref["key"]):
                    raise UpgradeError(
                        f"Secret {ref['name']} must contain a nonempty {ref['key']} key"
                    )
        return secrets[0], secrets[1]

    def verify_secrets(self, original: tuple[dict[str, Any], dict[str, Any]]) -> None:
        for secret in original:
            metadata = secret["metadata"]
            current = self.kube.get("secret", metadata["name"])
            if current is None or any(
                current["metadata"].get(key) != metadata.get(key)
                for key in ("uid", "resourceVersion")
            ):
                raise UpgradeError("a database Secret changed during maintenance")

    def wait_stopped(self) -> None:
        deadline = time.monotonic() + self.options.timeout
        while time.monotonic() < deadline:
            deployment = self.kube.get("deployment", self.options.deployment)
            if deployment is None or deployment["spec"].get("replicas") != 0:
                raise UpgradeError("deployment is missing or has been restarted")
            selector = deployment["spec"]["selector"]
            if selector.get("matchLabels") != self.options.selector_labels or selector.get(
                "matchExpressions"
            ):
                raise UpgradeError("deployment selector changed during maintenance")
            status = deployment.get("status", {})
            if (
                status.get("observedGeneration", 0) >= deployment["metadata"]["generation"]
                and status.get("replicas", 0) == 0
                and not self.kube.list_selected("pods", self.options.selector)
            ):
                return
            time.sleep(2)
        raise UpgradeError("timed out waiting for all executor pods to disappear")

    def migration_job(self, name: str) -> dict[str, Any]:
        o = self.options
        if (
            self.service_account is None
            or self.image_pull_policy is None
            or self.tenant_id is None
            or self.tenant_name is None
        ):
            raise UpgradeError("migration Job cannot be created before chart preflight")
        return {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": name, "namespace": o.namespace},
            "spec": {
                "backoffLimit": 0,
                "activeDeadlineSeconds": o.timeout,
                "template": {
                    "spec": {
                        "restartPolicy": "Never",
                        "serviceAccountName": self.service_account,
                        "automountServiceAccountToken": False,
                        "securityContext": {
                            "runAsNonRoot": True,
                            "runAsUser": 10001,
                            "runAsGroup": 10001,
                            "seccompProfile": {"type": "RuntimeDefault"},
                        },
                        "containers": [
                            {
                                "name": "migrate",
                                "image": f"{o.repository}@{o.digest}",
                                "imagePullPolicy": self.image_pull_policy,
                                "command": ["python", "-m", "sentinel.maintenance.migrate"],
                                "securityContext": {
                                    "allowPrivilegeEscalation": False,
                                    "readOnlyRootFilesystem": True,
                                    "capabilities": {"drop": ["ALL"]},
                                },
                                "env": [
                                    {
                                        "name": "SENTINEL_DATABASE_URL",
                                        "valueFrom": {
                                            "secretKeyRef": {
                                                "name": o.migration_secret,
                                                "key": "url",
                                            }
                                        },
                                    },
                                    {
                                        "name": "SENTINEL_RUNTIME_DATABASE_URL",
                                        "valueFrom": {
                                            "secretKeyRef": {"name": o.runtime_secret, "key": "url"}
                                        },
                                    },
                                    {"name": "SENTINEL_TENANT_ID", "value": self.tenant_id},
                                    {"name": "SENTINEL_TENANT_NAME", "value": self.tenant_name},
                                ],
                            }
                        ],
                    }
                },
            },
        }

    def wait_migration(self, name: str) -> None:
        deadline = time.monotonic() + self.options.timeout
        while time.monotonic() < deadline:
            job = self.kube.get("job", name)
            if job is None:
                raise UpgradeError("migration Job disappeared")
            for condition in job.get("status", {}).get("conditions", []):
                if condition.get("status") == "True":
                    if condition.get("type") == "Failed":
                        raise UpgradeError(
                            f"migration Job {name} failed; inspect its logs securely"
                        )
                    if condition.get("type") == "Complete":
                        return
            time.sleep(2)
        raise UpgradeError(f"migration Job {name} did not complete; it may still be running")

    def wait_active_standby(self) -> None:
        deadline = time.monotonic() + self.options.timeout
        while time.monotonic() < deadline:
            deployment = self.kube.get("deployment", self.options.deployment)
            pods = self.kube.list_selected("pods", self.options.selector)
            if deployment is None or deployment["spec"].get("replicas") != 2:
                raise UpgradeError("deployment is missing or replicas changed during startup")
            ready = sum(
                any(
                    c.get("type") == "Ready" and c.get("status") == "True"
                    for c in pod.get("status", {}).get("conditions", [])
                )
                for pod in pods
            )
            if ready > 1:
                raise UpgradeError("more than one executor pod is ready")
            if (
                len(pods) == 2
                and ready == 1
                and deployment.get("status", {}).get("observedGeneration", 0)
                >= deployment["metadata"]["generation"]
                and all(
                    pod.get("status", {}).get("phase") == "Running"
                    and not pod["metadata"].get("deletionTimestamp")
                    and len(pod["spec"]["containers"]) == 1
                    and pod["spec"]["containers"][0]["image"]
                    == f"{self.options.repository}@{self.options.digest}"
                    and len(pod.get("status", {}).get("containerStatuses", [])) == 1
                    and pod["status"]["containerStatuses"][0]["name"]
                    == pod["spec"]["containers"][0]["name"]
                    and pod["status"]["containerStatuses"][0].get("started") is True
                    and "running" in pod["status"]["containerStatuses"][0].get("state", {})
                    for pod in pods
                )
            ):
                return
            time.sleep(2)
        raise UpgradeError("timed out waiting for one ready leader and one running standby")

    def execute(self) -> None:
        original = self.preflight()
        self.acquire()
        self.record("stopping")
        self.helm("upgrade", 0)
        self.wait_stopped()
        self.verify_secrets(original)
        self.record("migrating")
        job_name = f"{self.options.release}-migration-{self.run_id[:12]}"
        self.kube.write("create", self.migration_job(job_name))
        self.wait_migration(job_name)
        self.wait_stopped()
        self.verify_secrets(original)
        self.record("starting")
        self.helm("upgrade", 2)
        self.wait_active_standby()
        self.verify_secrets(original)
        self.record("complete", status="complete")


def parse_args(argv: list[str]) -> Options:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "context",
        "kubeconfig",
        "expected-server",
        "namespace",
        "namespace-uid",
        "release",
        "chart",
        "values",
        "repository",
        "digest",
        "runtime-secret",
        "migration-secret",
        "backup-reference",
    ):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--attest-verified-backup", action="store_true", required=True)
    parser.add_argument("--attest-dedicated-database", action="store_true", required=True)
    parser.add_argument("--attest-reconcilers-suspended", action="store_true", required=True)
    args = parser.parse_args(argv)
    for value in (args.namespace, args.release, args.runtime_secret, args.migration_secret):
        if not re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", value) or len(value) > 40:
            parser.error(
                "namespace, release and Secret names must be DNS labels of at most 40 characters"
            )
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", args.digest):
        parser.error("digest must be a lowercase sha256 image digest")
    if not re.fullmatch(r"[A-Za-z0-9._:/-]+", args.repository):
        parser.error("invalid image repository")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", args.backup_reference):
        parser.error("backup reference must be an opaque identifier, not a URL or secret")
    if args.timeout < 30:
        parser.error("timeout must be at least 30 seconds")
    chart, values, kubeconfig = (
        Path(args.chart).resolve(),
        Path(args.values).resolve(),
        Path(args.kubeconfig).resolve(),
    )
    if not (chart / "Chart.yaml").is_file() or not values.is_file() or not kubeconfig.is_file():
        parser.error("chart directory, values file, and kubeconfig must exist")
    return Options(
        context=args.context,
        kubeconfig=kubeconfig,
        expected_server=args.expected_server,
        namespace=args.namespace,
        namespace_uid=args.namespace_uid,
        release=args.release,
        chart=chart,
        values=values,
        repository=args.repository,
        digest=args.digest,
        runtime_secret=args.runtime_secret,
        migration_secret=args.migration_secret,
        backup_reference=args.backup_reference,
        timeout=args.timeout,
    )


def main(argv: list[str] | None = None) -> int:
    options = parse_args(sys.argv[1:] if argv is None else argv)
    upgrade: Upgrade | None = None
    try:
        upgrade = Upgrade(options, Kubernetes(options))
        upgrade.execute()
    except (UpgradeError, KeyError, ValueError, yaml.YAMLError, OSError) as exc:
        message = str(exc) if isinstance(exc, UpgradeError) else "invalid input or command response"
        print(
            f"Upgrade stopped in phase {upgrade.phase if upgrade else 'preflight'}: {message}. "
            "Do not retry or remove the lock until the outcome is reconciled.",
            file=sys.stderr,
        )
        return 1
    print("Upgrade complete. Remediation remains paused; reconcile before unpausing.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
