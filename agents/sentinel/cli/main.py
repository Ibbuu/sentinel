"""``sentinel`` CLI entrypoint (ADR 0006 §3).

A pure HTTP client for the API. Configure it with ``SENTINEL_API_URL`` (default ``http://localhost:8000``),
``SENTINEL_OIDC_ISSUER``, and ``SENTINEL_OIDC_CLIENT_ID``.
"""

import typer

from sentinel.cli.commands import approvals, auth, incidents, write_gate

app = typer.Typer(help="Project Sentinel operator CLI.", no_args_is_help=True)
app.add_typer(auth.app)
app.add_typer(approvals.app, name="approvals")
app.add_typer(incidents.app, name="incidents")
app.add_typer(write_gate.app, name="write-gate")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
