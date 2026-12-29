import json
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[4] / "k8s" / "sentinel-alerts"


def test_audit_alert_values_and_schema_are_valid() -> None:
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    schema = json.loads((CHART / "values.schema.json").read_text())
    assert values["audit"]["enabled"] is False
    assert values["audit"]["deliveryFailures"] >= 1
    assert values["audit"]["backlogRecords"] >= 1
    assert "audit" in schema["required"]
    assert "audit" in schema["properties"]


def test_audit_prometheus_rule_template_is_separate_and_fail_closed() -> None:
    template = (CHART / "templates" / "prometheus-audit.yaml").read_text()
    assert "{{- if .Values.audit.enabled }}" in template
    assert "SentinelAuditCollectorDeliveryFailures" in template
    assert "SentinelAuditBacklog" in template
    assert "SentinelAuditDisabledOnLeader" in template
