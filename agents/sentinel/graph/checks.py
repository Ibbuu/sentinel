"""Structured verification checks (ADR 0004 §Amendment — verification as
structured checks).

A check names one read-only MCP tool, concrete args, and a single assertion
over the tool's return value: a dotted ``path`` plus exactly one operator
from :data:`VALID_OPERATORS`. The verification node runs each check and
evaluates its assertion — no LLM interpretation between "what was promised"
and "what was checked", which is what makes the design §4.6 invariant
enforceable. The risk node produces these; a validation pass (the pydantic
model below) rejects malformed checks so the risk node can re-prompt once.
"""

import json
from typing import Any

from pydantic import BaseModel, Field, model_validator

VALID_OPERATORS: frozenset[str] = frozenset(
    {
        "equals",
        "not_equals",
        "contains",
        "does_not_contain",
        "greater_than",
        "less_than",
        "exists",
    }
)


class VerificationCheck(BaseModel):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    assertion: dict[str, Any]

    @model_validator(mode="after")
    def _validate_assertion(self) -> "VerificationCheck":
        if "path" not in self.assertion:
            raise ValueError("assertion must include a 'path'")
        operators = [k for k in self.assertion if k != "path"]
        if len(operators) != 1 or operators[0] not in VALID_OPERATORS:
            raise ValueError(
                f"assertion must have exactly one operator from {sorted(VALID_OPERATORS)}"
            )
        return self


def extract_path(value: Any, path: str) -> Any:
    """Resolve a dotted ``path`` against a tool return value. The value may be
    a JSON string (parsed first) or already-structured. A single-token path
    over a non-JSON string resolves to the whole string (so ``"logs"`` can be
    asserted against raw log text)."""
    obj = value
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except json.JSONDecodeError:
            return value if "." not in path else None
    current: Any = obj
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.lstrip("-").isdigit():
            current = current[int(part)]
        else:
            return None
    return current


def _contains(actual: Any, expected: Any) -> bool:
    try:
        return expected in actual
    except TypeError:
        return False


def evaluate_assertion(assertion: dict[str, Any], value: Any) -> bool:
    actual = extract_path(value, assertion["path"])
    operator = next(k for k in assertion if k != "path")
    expected = assertion[operator]
    match operator:
        case "equals":
            return bool(actual == expected)
        case "not_equals":
            return bool(actual != expected)
        case "contains":
            return _contains(actual, expected)
        case "does_not_contain":
            return not _contains(actual, expected)
        case "greater_than":
            return isinstance(actual, int | float) and actual > expected
        case "less_than":
            return isinstance(actual, int | float) and actual < expected
        case "exists":
            return actual is not None
        case _:  # pragma: no cover — the model_validator already rejects these
            return False
