"""Offline invariants for the supplied Kubernetes MCP permissions."""

from pathlib import Path

import yaml

MCP_DIR = Path(__file__).resolve().parents[4] / "k8s" / "mcp-servers"


def test_readonly_mcp_has_no_secret_or_write_rbac() -> None:
    role, binding = list(yaml.safe_load_all((MCP_DIR / "readonly-rbac.yaml").read_text()))
    assert role["kind"] == "ClusterRole"
    assert role["metadata"]["name"] == "k8s-mcp-readonly"
    for rule in role["rules"]:
        assert set(rule["verbs"]) <= {"get", "list", "watch"}
        assert "*" not in rule["apiGroups"]
        assert "*" not in rule["resources"]
        assert "secrets" not in rule["resources"]
    assert binding["roleRef"] == {
        "apiGroup": "rbac.authorization.k8s.io",
        "kind": "ClusterRole",
        "name": "k8s-mcp-readonly",
    }
    assert binding["subjects"] == [
        {"kind": "ServiceAccount", "name": "k8s-mcp-readonly", "namespace": "sentinel-system"}
    ]


def test_readonly_values_do_not_enable_chart_rbac_or_ingress() -> None:
    values = yaml.safe_load((MCP_DIR / "readonly-values.yaml").read_text())
    assert values["config"]["read_only"] is True
    assert values["rbac"]["create"] is False
    assert values["ingress"]["enabled"] is False
    assert values["serviceAccount"]["name"] == "k8s-mcp-readonly"


def test_namespace_scoped_readonly_example_cannot_grant_cluster_or_secret_access() -> None:
    role, binding = list(
        yaml.safe_load_all((MCP_DIR / "readonly-namespaced-rbac.yaml").read_text())
    )
    assert role["kind"] == "Role"
    assert binding["kind"] == "RoleBinding"
    assert role["metadata"]["namespace"] == binding["metadata"]["namespace"] == "online-boutique"
    assert binding["roleRef"] == {
        "apiGroup": "rbac.authorization.k8s.io",
        "kind": "Role",
        "name": role["metadata"]["name"],
    }
    assert binding["subjects"] == [
        {"kind": "ServiceAccount", "name": "k8s-mcp-readonly", "namespace": "sentinel-system"}
    ]
    for rule in role["rules"]:
        assert set(rule["verbs"]) <= {"get", "list", "watch"}
        assert not {"*", "secrets", "nodes", "namespaces"} & set(rule["resources"])
        assert "*" not in rule["apiGroups"]
    assert {
        (tuple(rule["apiGroups"]), tuple(rule["resources"]), tuple(rule["verbs"]))
        for rule in role["rules"]
    } == {
        (("",), ("pods", "events", "services"), ("get", "list", "watch")),
        (("",), ("pods/log",), ("get",)),
        (
            ("apps",),
            ("deployments", "replicasets", "statefulsets", "daemonsets"),
            ("get", "list", "watch"),
        ),
    }
    logs = next(rule for rule in role["rules"] if "pods/log" in rule["resources"])
    assert logs["resources"] == ["pods/log"]
    assert logs["verbs"] == ["get"]
