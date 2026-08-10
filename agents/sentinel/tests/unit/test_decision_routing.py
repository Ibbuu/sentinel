"""Unit tests for the decision-phase routing and final-status logic."""

from uuid import uuid4

from sentinel.graph.builder import route_after_risk
from sentinel.graph.nodes.rca_sink import _final_status
from sentinel.graph.state import ApprovalDecision, VerificationResult


def _approval(decision: str) -> ApprovalDecision:
    return ApprovalDecision(approval_id=uuid4(), decision=decision, decided_by="alice")


def test_route_approved_goes_to_automation() -> None:
    assert route_after_risk({"approval": _approval("approved")}) == "automation"  # type: ignore[typeddict-item]


def test_route_rejected_skips_to_rca_sink() -> None:
    assert route_after_risk({"approval": _approval("rejected")}) == "rca_sink"  # type: ignore[typeddict-item]


def test_route_missing_approval_goes_to_rca_sink() -> None:
    assert route_after_risk({"approval": None}) == "rca_sink"  # type: ignore[typeddict-item]


def test_final_status_rejected() -> None:
    state = {"approval": _approval("rejected"), "verification_result": None}
    assert _final_status(state) == "failed_awaiting_human"  # type: ignore[typeddict-item]


def test_final_status_verification_failed() -> None:
    state = {
        "approval": _approval("approved"),
        "verification_result": VerificationResult(verification_id=uuid4(), outcome="failed"),
    }
    assert _final_status(state) == "failed"  # type: ignore[typeddict-item]


def test_final_status_closed_on_success() -> None:
    state = {
        "approval": _approval("approved"),
        "verification_result": VerificationResult(verification_id=uuid4(), outcome="succeeded"),
    }
    assert _final_status(state) == "closed"  # type: ignore[typeddict-item]
