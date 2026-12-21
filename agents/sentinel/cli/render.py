"""Rendering helpers for CLI output — plain, greppable text."""

import json
from typing import Any

import typer


def echo_json(data: Any) -> None:
    typer.echo(json.dumps(data, indent=2, default=str))


def echo_approvals(rows: list[dict[str, Any]]) -> None:
    if not rows:
        typer.echo("No pending approvals.")
        return
    for row in rows:
        action = row.get("proposed_action", {})
        dispatch = row.get("resume_dispatch")
        flag = (
            f" [resume={dispatch}]"
            if dispatch
            else (" [resumeable]" if row.get("resumeable") else "")
        )
        typer.echo(
            f"{row['id']}  incident={row['incident_id']}  "
            f"risk={row['risk_score']}  {action.get('action_type', '?')}{flag}"
        )
        typer.echo(f"    {row.get('reason', '')}")


def echo_incidents(rows: list[dict[str, Any]]) -> None:
    if not rows:
        typer.echo("No incidents.")
        return
    for row in rows:
        typer.echo(
            f"{row['id']}  {row['status']:<22}  {row['alert_source']:<12}  "
            f"opened={row['opened_at']}"
        )
