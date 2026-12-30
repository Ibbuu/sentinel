from pathlib import Path

import yaml

from sentinel.graph.nodes.runtime_evidence import correlate_runtime_evidence


def test_correlates_monitoring_and_logging_signals() -> None:
    findings, confidence = correlate_runtime_evidence(
        "cartservice",
        "online-boutique",
        [{"values": {"error_rate": 0.14, "latency_p95": 1850}}],
        [{"lines": ["ERROR upstream timeout", "INFO request ok"]}],
    )
    assert confidence == 1.0
    assert len(findings) == 2
    assert "monitoring" in findings[0]
    assert "logging" in findings[1]


def test_correlates_no_signals_with_zero_confidence() -> None:
    findings, confidence = correlate_runtime_evidence(
        "frontend",
        "online-boutique",
        [{"values": {"availability": 1.0, "error_rate": 0.0}}],
        [{"lines": ["INFO request ok"]}],
    )
    assert findings == []
    assert confidence == 0.0


def test_evidence_compose_is_loopback_only_and_nonprivileged() -> None:
    root = Path(__file__).resolve().parents[4]
    compose = yaml.safe_load((root / "docker-compose.evidence.yml").read_text())
    service = compose["services"]["synthetic-evidence"]
    assert service["ports"] == ["127.0.0.1:8002:8002"]
    assert service["read_only"] is True
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert service["cap_drop"] == ["ALL"]
