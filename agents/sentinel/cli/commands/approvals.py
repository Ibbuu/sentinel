"""``sentinel approvals`` commands (ADR 0006 §3)."""

from typing import Annotated

import typer

from sentinel.cli.client import ApiError, get_client
from sentinel.cli.render import echo_approvals, echo_json

app = typer.Typer(help="Review and decide remediation approvals.")


@app.command()
def pending(
    incident: Annotated[str | None, typer.Option(help="Only this incident's approvals.")] = None,
) -> None:
    """List approvals awaiting a decision."""
    with get_client() as client:
        echo_approvals(client.list_pending_approvals(incident=incident))


@app.command()
def show(approval_id: Annotated[str, typer.Argument(help="Approval id.")]) -> None:
    """Show one approval with its incident context."""
    with get_client() as client:
        echo_json(client.get_approval(approval_id))


@app.command()
def decide(
    approval_id: Annotated[str, typer.Argument(help="Approval id.")],
    approve: Annotated[bool, typer.Option("--approve", help="Approve the remediation.")] = False,
    reject: Annotated[bool, typer.Option("--reject", help="Reject the remediation.")] = False,
    notes: Annotated[str | None, typer.Option(help="Optional decision notes.")] = None,
) -> None:
    """Approve or reject, resuming the paused graph."""
    if approve == reject:
        raise typer.BadParameter("choose exactly one of --approve / --reject")
    decision = "approved" if approve else "rejected"
    try:
        with get_client() as client:
            echo_json(client.decide(approval_id, decision=decision, notes=notes))
    except ApiError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
