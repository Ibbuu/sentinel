import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]


def test_p2_compose_has_prometheus_loki_grafana_and_synthetic() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.p2.yml").read_text())
    services = compose["services"]
    assert {"synthetic-evidence", "prometheus", "loki", "promtail", "grafana"} <= set(services)
    assert services["synthetic-evidence"]["ports"] == ["127.0.0.1:8002:8002"]
    assert services["grafana"]["ports"] == ["127.0.0.1:3000:3000"]
    assert services["prometheus"]["ports"] == ["127.0.0.1:9090:9090"]
    assert services["loki"]["ports"] == ["127.0.0.1:3100:3100"]


def test_p2_datasources_and_dashboard_are_provisioned() -> None:
    datasources = yaml.safe_load((ROOT / "observability" / "grafana-datasources.yml").read_text())
    assert {item["name"] for item in datasources["datasources"]} == {
        "Prometheus",
        "Loki",
    }
    dashboard = json.loads((ROOT / "observability" / "sentinel-p2-dashboard.json").read_text())
    assert dashboard["uid"] == "sentinel-p2"
    assert len(dashboard["panels"]) == 3
