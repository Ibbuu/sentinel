"""Unit tests for the risk node's assessment parsing."""

import json

import pytest

from sentinel.graph.nodes.risk import (
    RiskError,
    blast_radius_error,
    grounding_error,
    parse_risk_assessment,
    tool_grounding_error,
)

_VALID = json.dumps(
    {
        "hypothesis": "OOMKilled",
        "confidence": 0.8,
        "remediable": True,
        "recommendation": "Raise the cartservice memory limit.",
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


def test_grounding_passes_when_target_in_evidence() -> None:
    assessment = parse_risk_assessment(_VALID)  # targets pod_name="cart"
    evidence = (
        '### pods_list\n{"output": {"pods": [{"name": "cart", "phase": "CrashLoopBackOff"}]}}'
    )
    assert grounding_error(assessment, evidence) is None


def test_grounding_rejects_hallucinated_target() -> None:
    assessment = parse_risk_assessment(_VALID)  # targets pod_name="cart"
    evidence = '### pods_list\n{"output": {"pods": [{"name": "frontend"}]}}'  # no "cart"
    err = grounding_error(assessment, evidence)
    assert err is not None and "pod_name" in err and "cart" in err


_RECOMMEND_ONLY = json.dumps(
    {
        "hypothesis": "ImagePullBackOff: image tag does not exist",
        "confidence": 0.9,
        "remediable": False,
        "recommendation": "Correct the image reference to a tag that exists in the registry.",
        "action_type": None,
        "action_input": {},
        "reason": "the correct tag is not knowable from the cluster",
        "verification": [],
    }
)


def test_recommend_only_parses_without_action() -> None:
    assessment = parse_risk_assessment(_RECOMMEND_ONLY)
    assert assessment.remediable is False
    assert assessment.action_type is None
    assert "image reference" in assessment.recommendation


def test_tool_grounding_skips_recommend_only() -> None:
    # A recommend-only assessment names no tools, so the tool guard has nothing
    # to reject.
    assert tool_grounding_error(parse_risk_assessment(_RECOMMEND_ONLY)) is None


def test_tool_grounding_requires_action_when_remediable() -> None:
    data = json.loads(_RECOMMEND_ONLY)
    data["remediable"] = True  # claims remediable but still gives no action_type
    with pytest.raises(RiskError, match="rollback|verification"):
        parse_risk_assessment(json.dumps(data))


def test_tool_grounding_rejects_unknown_write_tool() -> None:
    assessment = parse_risk_assessment(_VALID)  # action_type="delete_pod" (not a real tool)
    err = tool_grounding_error(assessment)
    assert err is not None and "delete_pod" in err


def test_remediable_assessment_requires_rollback_and_verification() -> None:
    data = json.loads(_VALID)
    data["rollback_plan"] = ""
    with pytest.raises(RiskError):
        parse_risk_assessment(json.dumps(data))
    data = json.loads(_VALID)
    data["verification"] = []
    with pytest.raises(RiskError):
        parse_risk_assessment(json.dumps(data))
    data = json.loads(_VALID)
    data["risk_score"] = 0.9
    with pytest.raises(RiskError):
        parse_risk_assessment(json.dumps(data))


def test_blast_radius_rejects_cross_namespace_action() -> None:
    assessment = parse_risk_assessment(_VALID)
    assessment.action_type = "resources_scale"
    assessment.action_input = {"name": "cart", "namespace": "other-team", "scale": 3}
    err = blast_radius_error(assessment, "online-boutique")
    assert err is not None and "differs" in err


def test_blast_radius_rejects_cluster_scoped_manifest() -> None:
    assessment = parse_risk_assessment(_VALID)
    assessment.action_type = "resources_create_or_update"
    assessment.action_input = {
        "resource": "apiVersion: v1\nkind: Node\nmetadata:\n  name: worker-1\n"
    }
    err = blast_radius_error(assessment, "online-boutique")
    assert err is not None and "cluster-scoped" in err


def test_blast_radius_accepts_namespaced_manifest() -> None:
    assessment = parse_risk_assessment(_VALID)
    assessment.action_type = "resources_create_or_update"
    assessment.action_input = {
        "resource": (
            "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n"
            "  name: cart\n  namespace: online-boutique\n"
        )
    }
    assert blast_radius_error(assessment, "online-boutique") is None
