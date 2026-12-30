"""Unit tests for the decision-phase routing and final-status logic."""

from uuid import uuid4

from sentinel.graph.builder import (
    route_after_critic,
    route_after_risk,
    route_after_verification,
)
from sentinel.graph.nodes.rca_sink import _final_status
from sentinel.graph.state import ApprovalDecision, CriticReview, VerificationResult


def _approval(decision: str) -> ApprovalDecision:
    return ApprovalDecision(approval_id=uuid4(), decision=decision, decided_by="alice")


def test_route_approved_goes_to_automation() -> None:
    assert route_after_risk({"approval": _approval("approved")}) == "automation"  # type: ignore[typeddict-item]


def test_route_rejected_skips_to_rca_sink() -> None:
    assert route_after_risk({"approval": _approval("rejected")}) == "rca_sink"  # type: ignore[typeddict-item]


def test_route_missing_approval_goes_to_rca_sink() -> None:
    assert route_after_risk({"approval": None}) == "critic"  # type: ignore[typeddict-item]


def test_route_critic_escalate_goes_to_rca_sink() -> None:
    state = {"approval": None, "critic": CriticReview(verdict="escalate", issues=[])}
    assert route_after_critic(state) == "rca_sink"  # type: ignore[typeddict-item]


def test_route_critic_accept_recommend_only_goes_to_rca_sink() -> None:
    state = {"approval": None, "critic": CriticReview(verdict="accept", issues=[])}
    assert route_after_critic(state) == "rca_sink"  # type: ignore[typeddict-item]


def test_final_status_rejected() -> None:
    state = {"approval": _approval("rejected"), "verification_result": None}
    assert _final_status(state) == "failed_awaiting_human"  # type: ignore[typeddict-item]


def test_final_status_escalated_when_attempts_exhausted() -> None:
    # An approved action that never verified means the loop exhausted its attempts
    # — escalate to a human with the recommendation, not a bare 'failed' (ADR 0012).
    state = {
        "approval": _approval("approved"),
        "verification_result": VerificationResult(verification_id=uuid4(), outcome="failed"),
    }
    assert _final_status(state) == "escalated"  # type: ignore[typeddict-item]


def test_final_status_escalated_recommend_only() -> None:
    # No approval was created (the agent recommended a human fix) → escalated.
    assert _final_status({"approval": None, "verification_result": None}) == "escalated"  # type: ignore[typeddict-item]


def test_final_status_closed_on_success() -> None:
    state = {
        "approval": _approval("approved"),
        "verification_result": VerificationResult(verification_id=uuid4(), outcome="succeeded"),
    }
    assert _final_status(state) == "closed"  # type: ignore[typeddict-item]


def test_verification_success_finishes() -> None:
    state = {
        "verification_result": VerificationResult(verification_id=uuid4(), outcome="succeeded")
    }
    assert route_after_verification(state) == "done"  # type: ignore[typeddict-item]


def test_verification_failure_retries_under_cap() -> None:
    state = {
        "verification_result": VerificationResult(verification_id=uuid4(), outcome="failed"),
        "remediation_attempts": 1,
    }
    assert route_after_verification(state) == "retry"  # type: ignore[typeddict-item]


def test_verification_failure_finishes_at_cap() -> None:
    state = {
        "verification_result": VerificationResult(verification_id=uuid4(), outcome="failed"),
        "remediation_attempts": 3,
    }
    assert route_after_verification(state) == "done"  # type: ignore[typeddict-item]
