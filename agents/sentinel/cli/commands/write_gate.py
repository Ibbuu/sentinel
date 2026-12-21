"""Inspect and administer the remediation write gate."""

from typing import Annotated

import typer

from sentinel.cli.client import get_client, report_api_errors
from sentinel.cli.render import echo_json

app = typer.Typer(help="Inspect or administer remediation writes.")
Justification = Annotated[str, typer.Option(help="Explain the action and reconciliation.")]


def _validate_justification(justification: str) -> None:
    if not justification.strip():
        raise typer.BadParameter("justification must not be blank")


@app.command("status")
def status() -> None:
    with report_api_errors(), get_client() as client:
        echo_json(client.write_gate_status())


@app.command("pause")
def pause(justification: Justification) -> None:
    _validate_justification(justification)
    with report_api_errors(), get_client() as client:
        echo_json(client.change_write_gate("pause", justification=justification))


@app.command("unpause")
def unpause(justification: Justification) -> None:
    _validate_justification(justification)
    with report_api_errors(), get_client() as client:
        echo_json(client.change_write_gate("unpause", justification=justification))


@app.command("reconcile")
def reconcile(remediation_id: str, justification: Justification) -> None:
    _validate_justification(justification)
    with report_api_errors(), get_client() as client:
        echo_json(client.reconcile_remediation(remediation_id, justification=justification))
