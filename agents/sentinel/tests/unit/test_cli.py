"""Unit tests for the CLI — the HTTP client is faked, no network."""

from typing import Any

import pytest
from typer.testing import CliRunner

from sentinel.cli.commands import approvals as approvals_cmd
from sentinel.cli.commands import incidents as incidents_cmd
from sentinel.cli.main import app

runner = CliRunner()


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def __enter__(self) -> "FakeClient":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def list_pending_approvals(self, *, incident: str | None = None) -> Any:
        self.calls.append(("pending", incident))
        return [
            {
                "id": "a1",
                "incident_id": "i1",
                "risk_score": 0.5,
                "proposed_action": {"action_type": "delete_pod"},
                "reason": "pod crashlooping",
                "resumeable": True,
            }
        ]

    def decide(self, approval_id: str, *, decision: str, notes: str | None) -> Any:
        self.calls.append(("decide", approval_id, decision, notes))
        return {"status": "resuming", "incident_id": "i1"}

    def list_incidents(self, *, status: str | None = None, reporter: str | None = None) -> Any:
        self.calls.append(("list", status, reporter))
        return [{"id": "i1", "status": "open", "alert_source": "alertmanager", "opened_at": "now"}]

    def create_incident(self, payload: dict[str, Any]) -> Any:
        self.calls.append(("report", payload))
        return {"incident_id": "i2", "deduped": False}


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeClient:
    client = FakeClient()
    monkeypatch.setattr(approvals_cmd, "get_client", lambda: client)
    monkeypatch.setattr(incidents_cmd, "get_client", lambda: client)
    return client


def test_approvals_pending_shows_resumeable(fake: FakeClient) -> None:
    result = runner.invoke(app, ["approvals", "pending"])
    assert result.exit_code == 0
    assert "a1" in result.stdout
    assert "[resumeable]" in result.stdout


def test_approvals_decide_approve_maps_to_approved(fake: FakeClient) -> None:
    result = runner.invoke(app, ["approvals", "decide", "a1", "--approve", "--notes", "ok"])
    assert result.exit_code == 0
    assert ("decide", "a1", "approved", "ok") in fake.calls


def test_approvals_decide_requires_exactly_one_flag(fake: FakeClient) -> None:
    both = runner.invoke(app, ["approvals", "decide", "a1", "--approve", "--reject"])
    neither = runner.invoke(app, ["approvals", "decide", "a1"])
    assert both.exit_code != 0
    assert neither.exit_code != 0


def test_incidents_list_renders(fake: FakeClient) -> None:
    result = runner.invoke(app, ["incidents", "list", "--status", "open"])
    assert result.exit_code == 0
    assert "i1" in result.stdout
    assert ("list", "open", None) in fake.calls


def test_incidents_report_posts_form(fake: FakeClient) -> None:
    result = runner.invoke(
        app,
        ["incidents", "report", "--description", "db down", "--severity", "sev2"],
    )
    assert result.exit_code == 0
    assert fake.calls[0][0] == "report"
    assert fake.calls[0][1]["description"] == "db down"
