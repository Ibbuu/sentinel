"""``sentinel incidents`` commands (ADR 0006 §3)."""

from pathlib import Path
from typing import Annotated, Any

import typer

from sentinel.cli.client import ApiError, get_client
from sentinel.cli.render import echo_incidents, echo_json

app = typer.Typer(help="List, inspect, and report incidents.")


@app.command("list")
def list_incidents(
    status: Annotated[str | None, typer.Option(help="Filter by status.")] = None,
    reporter: Annotated[str | None, typer.Option(help="Filter by reporter.")] = None,
) -> None:
    """List incidents, newest first."""
    with get_client() as client:
        echo_incidents(client.list_incidents(status=status, reporter=reporter))


@app.command()
def show(incident_id: Annotated[str, typer.Argument(help="Incident id.")]) -> None:
    """Show one incident with all its linked children."""
    with get_client() as client:
        echo_json(client.get_incident(incident_id))


@app.command()
def report(
    description: Annotated[
        str | None, typer.Option(help="What's wrong (prompted if omitted).")
    ] = None,
    severity: Annotated[str | None, typer.Option(help="sev1..sev4.")] = None,
    service: Annotated[str | None, typer.Option(help="Suspected service.")] = None,
    namespace: Annotated[str | None, typer.Option(help="Suspected namespace.")] = None,
) -> None:
    """File a manual incident. Prompts for missing required fields."""
    description = description or typer.prompt("Description")
    severity = severity or typer.prompt("Severity (sev1..sev4)")
    payload: dict[str, Any] = {
        "description": description,
        "severity": severity,
        "suspected_service": service,
        "suspected_namespace": namespace,
        "tags": [],
    }
    with get_client() as client:
        echo_json(client.create_incident(payload))


@app.command()
def attach(
    incident_id: Annotated[str, typer.Argument(help="Incident id.")],
    file: Annotated[Path, typer.Argument(help="File to attach.")],
) -> None:
    """Request a presigned URL and upload a file to an incident's report."""
    if not file.is_file():
        raise typer.BadParameter(f"no such file: {file}")
    payload = {
        "filename": file.name,
        "content_type": "application/octet-stream",
        "size_bytes": file.stat().st_size,
    }
    try:
        with get_client() as client:
            result = client.create_attachment(incident_id, payload)
    except ApiError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    echo_json(result)
    typer.echo("Upload the file bytes to the returned upload_url with an HTTP PUT.")
