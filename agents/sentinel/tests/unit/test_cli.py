"""Unit tests for the CLI — the HTTP client is faked, no network."""

import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from sentinel.cli.auth import TokenStore
from sentinel.cli.client import ApiError
from sentinel.cli.commands import approvals as approvals_cmd
from sentinel.cli.commands import incidents as incidents_cmd
from sentinel.cli.commands import write_gate as write_gate_cmd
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
        return {"status": "accepted", "incident_id": "i1"}

    def confirm_approval_resume(self, approval_id: str, *, justification: str) -> Any:
        self.calls.append(("confirm_resume", approval_id, justification))
        return {"status": "accepted", "incident_id": "i1"}

    def write_gate_status(self) -> Any:
        self.calls.append(("gate_status",))
        return {"paused": True}

    def change_write_gate(self, action: str, *, justification: str) -> Any:
        self.calls.append(("gate", action, justification))
        return {"paused": action == "pause"}

    def reconcile_remediation(self, remediation_id: str, *, justification: str) -> Any:
        self.calls.append(("reconcile", remediation_id, justification))
        return {"status": "reconciled"}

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
    monkeypatch.setattr(write_gate_cmd, "get_client", lambda: client)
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


def test_approvals_confirm_resume_sends_justification(fake: FakeClient) -> None:
    result = runner.invoke(
        app,
        ["approvals", "confirm-resume", "a1", "--justification", "old executor stopped"],
    )
    assert result.exit_code == 0
    assert ("confirm_resume", "a1", "old executor stopped") in fake.calls


def test_approvals_confirm_resume_rejects_blank_justification(fake: FakeClient) -> None:
    result = runner.invoke(app, ["approvals", "confirm-resume", "a1", "--justification", " "])
    assert result.exit_code != 0
    assert fake.calls == []


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["status"], ("gate_status",)),
        (["pause", "--justification", "reviewed"], ("gate", "pause", "reviewed")),
        (["unpause", "--justification", "reviewed"], ("gate", "unpause", "reviewed")),
        (
            ["reconcile", "r1", "--justification", "reviewed"],
            ("reconcile", "r1", "reviewed"),
        ),
    ],
)
def test_write_gate_commands(fake: FakeClient, args: list[str], expected: tuple[Any, ...]) -> None:
    result = runner.invoke(app, ["write-gate", *args])
    assert result.exit_code == 0, result.output
    assert fake.calls == [expected]


@pytest.mark.parametrize("command", ["pause", "unpause", "reconcile"])
def test_write_gate_rejects_blank_justification(fake: FakeClient, command: str) -> None:
    args = ["write-gate", command]
    if command == "reconcile":
        args.append("r1")
    result = runner.invoke(app, [*args, "--justification", " "])
    assert result.exit_code != 0
    assert fake.calls == []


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


@pytest.mark.parametrize(
    ("command", "target"),
    [
        (["approvals", "pending"], approvals_cmd),
        (["approvals", "show", "a1"], approvals_cmd),
        (["approvals", "decide", "a1", "--approve"], approvals_cmd),
        (["incidents", "list"], incidents_cmd),
        (["incidents", "show", "i1"], incidents_cmd),
        (["incidents", "report", "--description", "x", "--severity", "sev2"], incidents_cmd),
    ],
)
def test_api_commands_report_login_failures(
    command: list[str], target: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail() -> None:
        raise ApiError("not logged in: run `sentinel login`")

    monkeypatch.setattr(target, "get_client", fail)
    result = runner.invoke(app, command)
    assert result.exit_code == 1
    assert "not logged in" in result.stderr


def test_api_command_reports_network_errors(
    fake: FakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(**kwargs: str) -> Any:
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(fake, "list_incidents", fail)
    result = runner.invoke(app, ["incidents", "list"])
    assert result.exit_code == 1
    assert "connection refused" in result.stderr


def test_login_requires_oidc_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SENTINEL_OIDC_ISSUER", raising=False)
    monkeypatch.delenv("SENTINEL_OIDC_CLIENT_ID", raising=False)
    result = runner.invoke(app, ["login"])
    assert result.exit_code != 0
    assert "SENTINEL_OIDC_ISSUER" in result.stderr


def test_logout_clears_cached_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    store = TokenStore()
    store.save(
        {
            "access_token": "access",
            "expires_at": 9999999999,
        }
    )
    result = runner.invoke(app, ["logout"])
    assert result.exit_code == 0
    assert "Logged out" in result.stdout
    assert store.load() is None


def test_whoami_reads_cached_jwt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    payload = (
        base64.urlsafe_b64encode(
            json.dumps({"sub": "u1", "email": "a@b.c", "groups": ["oncall"]}).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    store = TokenStore()
    store.save(
        {
            "access_token": f"header.{payload}.signature",
            "expires_at": 9999999999,
        }
    )
    result = runner.invoke(app, ["whoami"])
    assert result.exit_code == 0
    assert "Unverified token claims" in result.stdout
    assert "subject=u1" in result.stdout
    assert "email=a@b.c" in result.stdout


def test_doctor_reports_invalid_token_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("SENTINEL_OIDC_ISSUER", raising=False)
    monkeypatch.delenv("SENTINEL_OIDC_CLIENT_ID", raising=False)
    store = TokenStore()
    store.path.parent.mkdir(parents=True)
    store.path.write_text("{", encoding="utf-8")
    monkeypatch.setattr("sentinel.cli.commands.auth.httpx.Client", lambda **kwargs: FakeHealth())
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    assert "FAIL: cannot read Sentinel token file" in result.stdout


@pytest.mark.parametrize(
    ("identity", "error", "exit_code"),
    [
        ({"subject": "alice", "role": "viewer"}, None, 0),
        ({"subject": "alice", "role": []}, None, 1),
        (None, "HTTP 401: invalid token", 1),
        (None, "HTTP 403: requires viewer role", 1),
    ],
)
def test_doctor_checks_authenticated_api(
    identity: Any,
    error: str | None,
    exit_code: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("SENTINEL_OIDC_ISSUER", "https://issuer.test")
    monkeypatch.setenv("SENTINEL_OIDC_CLIENT_ID", "client")
    monkeypatch.setattr(
        "sentinel.cli.commands.auth.oidc_discovery",
        lambda issuer: {"authorization_endpoint": "https://issuer.test/auth"},
    )
    monkeypatch.setattr("sentinel.cli.commands.auth.httpx.Client", lambda **kwargs: FakeHealth())
    TokenStore().save(
        {
            "access_token": "access",
            "expires_at": 9999999999,
            "issuer": "https://issuer.test",
            "client_id": "client",
        }
    )

    class FakeIdentity:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "FakeIdentity":
            return self

        def __exit__(self, *exc: object) -> None:
            pass

        def get_identity(self) -> Any:
            if error:
                raise ApiError(error)
            return identity

    monkeypatch.setattr("sentinel.cli.commands.auth.ApiClient", FakeIdentity)
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == exit_code, result.stdout
    if exit_code:
        assert "FAIL: authenticated API access" in result.stdout
    else:
        assert "subject=alice role=viewer" in result.stdout


class FakeHealth:
    def __enter__(self) -> "FakeHealth":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def get(self, url: str) -> Any:
        return type("Response", (), {"status_code": 200})()
