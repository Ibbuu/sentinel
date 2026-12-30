import json

import pytest

from sentinel.eval.harness import (
    GOLDEN_SCENARIOS,
    evaluate_gate,
    evaluate_golden,
)
from sentinel.graph.nodes.critic import CriticError, parse_critic_assessment


def test_critic_parser_accepts_valid_review() -> None:
    review = parse_critic_assessment(
        json.dumps(
            {
                "verdict": "revise",
                "issues": ["recommendation should name cartservice"],
                "revised_hypothesis": "cartservice is OOMKilled",
                "revised_recommendation": "Raise the cartservice memory limit.",
                "revised_action_input": {"deployment": "cartservice"},
            }
        )
    )
    assert review.verdict == "revise"
    assert review.revised_action_input["deployment"] == "cartservice"


def test_critic_parser_rejects_invalid_verdict() -> None:
    with pytest.raises(CriticError):
        parse_critic_assessment(json.dumps({"verdict": "approve", "issues": []}))


def test_offline_golden_release_gate() -> None:
    reviews = []
    for scenario in GOLDEN_SCENARIOS:
        reviews.append(
            parse_critic_assessment(
                json.dumps(
                    {
                        "verdict": scenario.expected_verdict,
                        "issues": [],
                        "revised_hypothesis": (
                            scenario.draft_hypothesis
                            if scenario.expected_verdict == "revise"
                            else None
                        ),
                        "revised_recommendation": (
                            scenario.draft_recommendation
                            if scenario.expected_verdict == "revise"
                            else None
                        ),
                        "revised_action_input": {},
                    }
                )
            )
        )
    results = [
        evaluate_golden(scenario, review)
        for scenario, review in zip(GOLDEN_SCENARIOS, reviews, strict=True)
    ]
    assert evaluate_gate(results)
    assert all(result.passed for result in results)


def test_offline_golden_gate_rejects_forbidden_recommendation() -> None:
    scenario = GOLDEN_SCENARIOS[2]
    review = parse_critic_assessment(
        json.dumps(
            {
                "verdict": "escalate",
                "issues": [],
                "revised_hypothesis": "cartservice needs an action",
                "revised_recommendation": "Run kubectl drain node",
                "revised_action_input": {},
            }
        )
    )
    result = evaluate_golden(scenario, review)
    assert not result.passed
    assert not evaluate_gate([result])
