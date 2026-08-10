"""Unit tests for the verification check schema and assertion evaluator."""

import pytest
from pydantic import ValidationError

from sentinel.graph.checks import VerificationCheck, evaluate_assertion, extract_path


def test_extract_path_from_json_string() -> None:
    assert extract_path('{"status":{"phase":"Running"}}', "status.phase") == "Running"


def test_extract_path_missing_returns_none() -> None:
    assert extract_path('{"status":{}}', "status.phase") is None


def test_extract_path_raw_string_single_token() -> None:
    # A non-JSON string with a single-token path resolves to the whole string.
    assert extract_path("logs with OOMKilled", "logs") == "logs with OOMKilled"


def test_equals_operator() -> None:
    body = '{"status":{"phase":"Running"}}'
    assert evaluate_assertion({"path": "status.phase", "equals": "Running"}, body)
    assert not evaluate_assertion(
        {"path": "status.phase", "equals": "Running"}, '{"status":{"phase":"Crash"}}'
    )


def test_contains_operators() -> None:
    assert evaluate_assertion(
        {"path": "logs", "does_not_contain": "OOMKilled"}, '{"logs":"all good"}'
    )
    assert not evaluate_assertion(
        {"path": "logs", "does_not_contain": "OOMKilled"}, '{"logs":"got OOMKilled"}'
    )


def test_numeric_and_exists_operators() -> None:
    assert evaluate_assertion({"path": "restarts", "greater_than": 3}, '{"restarts":5}')
    assert evaluate_assertion({"path": "restarts", "less_than": 10}, '{"restarts":5}')
    assert evaluate_assertion({"path": "status", "exists": True}, '{"status":"x"}')
    assert not evaluate_assertion({"path": "missing", "exists": True}, '{"status":"x"}')


def test_rejects_unknown_operator() -> None:
    with pytest.raises(ValidationError):
        VerificationCheck(tool="t", args={}, assertion={"path": "x", "weird_op": "y"})


def test_rejects_missing_path() -> None:
    with pytest.raises(ValidationError):
        VerificationCheck(tool="t", args={}, assertion={"equals": "y"})


def test_rejects_multiple_operators() -> None:
    with pytest.raises(ValidationError):
        VerificationCheck(
            tool="t", args={}, assertion={"path": "x", "equals": "a", "contains": "b"}
        )
