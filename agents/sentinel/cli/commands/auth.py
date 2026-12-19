"""OIDC login, logout, whoami, and configuration diagnostics."""

from __future__ import annotations

import os
import time

import httpx
import typer

from sentinel.cli.auth import (
    DEFAULT_API_URL,
    TokenStore,
    jwt_claims,
    load_access_token,
    login,
    oidc_discovery,
)
from sentinel.cli.auth import logout as revoke_and_logout
from sentinel.cli.client import ApiClient, ApiError

app = typer.Typer(help="Authenticate and diagnose Sentinel CLI configuration.")


@app.command("login")
def login_command() -> None:
    """Log in through the configured OIDC provider with PKCE."""
    try:
        tokens = login()
    except (RuntimeError, httpx.HTTPError) as exc:
        typer.echo(f"Login failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo("Login successful.")
    expires_at = tokens.get("expires_at")
    if isinstance(expires_at, (int, float)):
        typer.echo(
            f"Access token expires at {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(expires_at))}."
        )


@app.command()
def logout() -> None:
    """Revoke the refresh token when supported and remove the local login."""
    try:
        logged_out = revoke_and_logout()
    except (RuntimeError, httpx.HTTPError) as exc:
        typer.echo(f"Local login removed, but token revocation failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    if not logged_out:
        typer.echo("Already logged out.")
        return
    typer.echo("Logged out.")


@app.command()
def whoami() -> None:
    """Show unverified claims from the cached access token."""
    try:
        token = load_access_token()
        claims = jwt_claims(token)
    except RuntimeError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo("Unverified token claims (authorization is determined by the API):")
    typer.echo(f"subject={claims.get('sub', 'unknown')}")
    if claims.get("email"):
        typer.echo(f"email={claims['email']}")
    groups = claims.get("groups")
    if isinstance(groups, list):
        typer.echo(f"groups={','.join(str(group) for group in groups)}")


@app.command()
def doctor() -> None:
    """Check OIDC, token, API, and local CLI configuration."""
    failures = 0
    issuer = os.environ.get("SENTINEL_OIDC_ISSUER")
    client_id = os.environ.get("SENTINEL_OIDC_CLIENT_ID")
    api_url = os.environ.get("SENTINEL_API_URL", DEFAULT_API_URL)

    if not issuer:
        typer.echo("FAIL: SENTINEL_OIDC_ISSUER is not set")
        failures += 1
    else:
        typer.echo(f"OK: issuer={issuer}")
    if not client_id:
        typer.echo("FAIL: SENTINEL_OIDC_CLIENT_ID is not set")
        failures += 1
    else:
        typer.echo(f"OK: client_id={client_id}")

    if issuer:
        try:
            discovery = oidc_discovery(issuer)
            typer.echo("OK: OIDC discovery reachable")
            if not discovery.get("authorization_endpoint"):
                failures += 1
        except (RuntimeError, httpx.HTTPError) as exc:
            typer.echo(f"FAIL: OIDC discovery unavailable: {exc}")
            failures += 1

    store = TokenStore()
    access_token: str | None = None
    try:
        tokens = store.load()
        if tokens is None:
            typer.echo("FAIL: no cached login; run `sentinel login`")
            failures += 1
        else:
            typer.echo(f"OK: token file={store.path}")
            access_token = load_access_token(store)
            typer.echo("OK: access token available")
    except RuntimeError as exc:
        typer.echo(f"FAIL: {exc}")
        failures += 1

    try:
        with httpx.Client(timeout=10.0) as client:
            response = client.get(f"{api_url.rstrip('/')}/healthz")
        if response.status_code == 200:
            typer.echo(f"OK: API reachable={api_url}")
        else:
            typer.echo(f"FAIL: API health returned HTTP {response.status_code}")
            failures += 1
    except httpx.HTTPError as exc:
        typer.echo(f"FAIL: API unreachable: {exc}")
        failures += 1

    if access_token:
        try:
            with ApiClient(base_url=api_url, access_token=access_token) as client:
                identity = client.get_identity()
            if (
                not isinstance(identity, dict)
                or not isinstance(identity.get("subject"), str)
                or not isinstance(identity.get("role"), str)
                or identity.get("role") not in {"viewer", "operator", "admin"}
            ):
                raise ApiError("invalid identity response")
            typer.echo(
                f"OK: API authenticated subject={identity['subject']} role={identity['role']}"
            )
        except (ApiError, httpx.HTTPError) as exc:
            typer.echo(f"FAIL: authenticated API access: {exc}")
            failures += 1

    if failures:
        raise typer.Exit(1)
