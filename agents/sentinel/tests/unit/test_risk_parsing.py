"""Unit tests for the risk node's assessment parsing."""

import json

import pytest

from sentinel.graph.nodes.risk import RiskError, parse_risk_assessment

_VALID = json.dumps(
    {
        "hypothesis": "OOMKilled",
        "confidence": 0.8,
        "action_type": "delete_pod",
        "action_input": {"pod_name": "cart"},
        "reason": "pod is crashlooping",
        "expected_impact": "pod recreated by its Deployment",
        "risk_score": 0.5,
        "rollback_plan": "none needed",
        "verification": [
            {
                "tool": "get_pod_status",
                "args": {"pod_name": "cart"},
                "assertion": {"path": "status.phase", "equals": "Running"},
            }
        ],
    }
)


def test_parses_valid_assessment() -> None:
    assessment = parse_risk_assessment(_VALID)
    assert assessment.action_type == "delete_pod"
    assert assessment.verification[0].tool == "get_pod_status"


def test_strips_code_fences() -> None:
    assessment = parse_risk_assessment("```json\n" + _VALID + "\n```")
    assert assessment.risk_score == 0.5


def test_rejects_non_json() -> None:
    with pytest.raises(RiskError):
        parse_risk_assessment("delete the pod")


def test_rejects_out_of_range_risk_score() -> None:
    with pytest.raises(RiskError):
        parse_risk_assessment(_VALID.replace('"risk_score": 0.5', '"risk_score": 1.5'))


def test_rejects_missing_fields() -> None:
    with pytest.raises(RiskError):
        parse_risk_assessment('{"hypothesis": "x"}')
