"""Exercise the CLI against a disposable Keycloak provider, without AWS."""

import asyncio
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any
from urllib.parse import urljoin, urlparse

import httpx
import pytest
import uvicorn
from alembic import command
from alembic.config import Config
from fastapi import Depends, FastAPI
from sqlalchemy.ext.asyncio import create_async_engine
from typer.testing import CliRunner

import sentinel.db as sentinel_db
from sentinel.api.app import create_app
from sentinel.api.auth import OidcValidator, Principal, Role
from sentinel.api.dependencies import require_admin, require_operator, require_viewer
from sentinel.cli import auth
from sentinel.cli.main import app as cli_app
from sentinel.config import Settings
from sentinel.db.engine import create_session_factory
from sentinel.tenancy import DEFAULT_TENANT_ID

pytestmark = pytest.mark.oidc


class _FormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.action: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "form" and attributes.get("id") == "kc-form-login":
            self.action = attributes.get("action")


class _DeviceForms(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, Any]] = []
        self.current: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "form":
            self.current = {
                "action": values.get("action"),
                "method": values.get("method", "get").lower(),
                "fields": {},
            }
            self.forms.append(self.current)
        elif tag == "input" and self.current is not None and values.get("name"):
            self.current["fields"][values["name"]] = values.get("value") or ""

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self.current = None


@pytest.fixture(scope="module")
def keycloak() -> Any:
    from testcontainers.core.container import DockerContainer

    container = (
        DockerContainer("quay.io/keycloak/keycloak:26.3.3")
        .with_exposed_ports(8080)
        .with_env("KC_BOOTSTRAP_ADMIN_USERNAME", "admin")
        .with_env("KC_BOOTSTRAP_ADMIN_PASSWORD", "test-admin-only")
        .with_command("start-dev --http-host=0.0.0.0")
    )
    container.ports[8080] = ("127.0.0.1", None)
    with container:
        base = f"http://127.0.0.1:{container.get_exposed_port(8080)}"
        with httpx.Client(timeout=5.0) as client:
            deadline = time.monotonic() + 180
            while True:
                try:
                    response = client.get(f"{base}/realms/master/.well-known/openid-configuration")
                    if response.status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError("local Keycloak did not become ready")
                time.sleep(2)
            admin = client.post(
                f"{base}/realms/master/protocol/openid-connect/token",
                data={
                    "grant_type": "password",
                    "client_id": "admin-cli",
                    "username": "admin",
                    "password": "test-admin-only",
                },
            )
            admin.raise_for_status()
            admin_token = admin.json()["access_token"]
            authorization = " ".join(("Bearer", admin_token))
            realm = {
                "realm": "sentinel",
                "enabled": True,
                "sslRequired": "none",
                "revokeRefreshToken": True,
                "refreshTokenMaxReuse": 0,
                "oauth2DeviceCodeLifespan": 30,
                "oauth2DevicePollingInterval": 1,
                "groups": [{"name": "operators"}],
                "users": [
                    {
                        "username": "operator",
                        "enabled": True,
                        "email": "operator@example.test",
                        "emailVerified": True,
                        "firstName": "Test",
                        "lastName": "Operator",
                        "groups": ["/operators"],
                        "credentials": [
                            {"type": "password", "value": "test-user-only", "temporary": False}
                        ],
                    }
                ],
                "clients": [
                    {
                        "clientId": "sentinel-cli",
                        "enabled": True,
                        "publicClient": True,
                        "standardFlowEnabled": True,
                        "attributes": {"oauth2.device.authorization.grant.enabled": "true"},
                        "redirectUris": ["http://127.0.0.1/*"],
                        "protocolMappers": [
                            {
                                "name": "audience",
                                "protocol": "openid-connect",
                                "protocolMapper": "oidc-audience-mapper",
                                "config": {
                                    "included.client.audience": "sentinel-cli",
                                    "access.token.claim": "true",
                                },
                            },
                            {
                                "name": "groups",
                                "protocol": "openid-connect",
                                "protocolMapper": "oidc-group-membership-mapper",
                                "config": {
                                    "claim.name": "groups",
                                    "full.path": "false",
                                    "access.token.claim": "true",
                                },
                            },
                        ],
                    }
                ],
            }
            response = client.post(
                f"{base}/admin/realms", json=realm, headers={"Authorization": authorization}
            )
            response.raise_for_status()
        yield f"{base}/realms/sentinel"


@pytest.fixture(scope="module")
def postgres_url() -> Iterator[str]:
    from testcontainers.postgres import PostgresContainer

    container = PostgresContainer("postgres:16", driver="psycopg")
    container.ports[5432] = ("127.0.0.1", None)
    with container:
        url = container.get_connection_url()
        cfg = Config()
        cfg.set_main_option(
            "script_location", str(Path(sentinel_db.__file__).parent / "migrations")
        )
        cfg.set_main_option("sqlalchemy.url", url)
        command.upgrade(cfg, "head")
        yield url


@pytest.fixture
def sentinel_api(keycloak: str, postgres_url: str) -> Iterator[tuple[str, FastAPI]]:
    settings = Settings(
        database_url=postgres_url,
        s3_bucket="local-test",
        oidc_issuer=keycloak,
        oidc_audience="sentinel-cli",
        oidc_operator_groups=["operators"],
    )  # type: ignore[call-arg]

    @asynccontextmanager
    async def runtime_factory(_settings: Settings) -> AsyncIterator[Any]:
        engine = create_async_engine(postgres_url)
        try:
            yield SimpleNamespace(
                session_factory=create_session_factory(engine), tenant_id=DEFAULT_TENANT_ID
            )
        finally:
            await engine.dispose()

    app = create_app(settings=settings, runtime_factory=runtime_factory)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", loop="asyncio"))

    def serve() -> None:
        loop = asyncio.SelectorEventLoop()
        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(server.serve(sockets=[sock]))
        finally:
            loop.close()

    thread = threading.Thread(target=serve)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started:
            if not thread.is_alive() or time.monotonic() >= deadline:
                raise RuntimeError("local Sentinel API did not start")
            time.sleep(0.05)
        yield f"http://127.0.0.1:{port}", app
    finally:
        server.should_exit = True
        thread.join(timeout=30)
        sock.close()
        if thread.is_alive():
            raise RuntimeError("local Sentinel API did not stop")


async def test_login_refresh_roles_and_logout(
    keycloak: str,
    sentinel_api: tuple[str, FastAPI],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SENTINEL_OIDC_ISSUER", keycloak)
    monkeypatch.setenv("SENTINEL_OIDC_CLIENT_ID", "sentinel-cli")
    monkeypatch.setenv("SENTINEL_OIDC_SCOPE", "openid profile email")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("SENTINEL_API_URL", sentinel_api[0])
    monkeypatch.setattr(auth, "_CALLBACK_TIMEOUT_SECONDS", 30)
    errors: list[Exception] = []
    browser_threads: list[threading.Thread] = []

    def browser(url: str) -> bool:
        def navigate() -> None:
            try:
                with httpx.Client(follow_redirects=True, timeout=30) as client:
                    page = client.get(url)
                    page.raise_for_status()
                    parser = _FormParser()
                    parser.feed(page.text)
                    if parser.action is None:
                        raise RuntimeError("Keycloak login form missing")
                    # The local test uses HTTP loopback; httpx does not apply the
                    # browser localhost exception for cookies marked Secure.
                    for cookie in client.cookies.jar:
                        if cookie.domain == "127.0.0.1":
                            cookie.secure = False
                    result = client.post(
                        urljoin(str(page.url), parser.action),
                        data={"username": "operator", "password": "test-user-only"},
                    )
                    if result.status_code >= 400:
                        raise RuntimeError(f"Keycloak login failed: HTTP {result.status_code}")
                    if not result.url.path == "/callback":
                        raise RuntimeError("Keycloak did not redirect to the local callback")
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=navigate)
        browser_threads.append(thread)
        thread.start()
        return True

    monkeypatch.setattr(auth.webbrowser, "open", browser)
    store = auth.TokenStore()
    result = CliRunner().invoke(cli_app, ["login"])
    for thread in browser_threads:
        thread.join(timeout=30)
    assert result.exit_code == 0, f"local browser login failed: {errors}, {result.exception}"
    assert not errors
    tokens = store.load()
    assert tokens is not None
    assert isinstance(tokens["refresh_token"], str)

    doctor = CliRunner().invoke(cli_app, ["doctor"])
    assert doctor.exit_code == 0, doctor.stdout
    assert "role=operator" in doctor.stdout
    incidents = CliRunner().invoke(cli_app, ["incidents", "list"])
    assert incidents.exit_code == 0, incidents.stderr
    real_api = sentinel_api[1]
    original_validator = real_api.state.oidc_validator
    real_api.state.oidc_validator = OidcValidator(
        issuer=keycloak, audience="sentinel-cli", groups_claim="groups", group_roles={}
    )
    try:
        denied = CliRunner().invoke(cli_app, ["doctor"])
        assert denied.exit_code == 1
        assert "FAIL: authenticated API access: HTTP 403" in denied.stdout
        real_api.state.oidc_validator = OidcValidator(
            issuer=keycloak,
            audience="wrong-audience",
            groups_claim="groups",
            group_roles={"operators": Role.operator},
        )
        wrong_audience = CliRunner().invoke(cli_app, ["doctor"])
        assert wrong_audience.exit_code == 1
        assert "FAIL: authenticated API access: HTTP 401" in wrong_audience.stdout
    finally:
        real_api.state.oidc_validator = original_validator

    app = FastAPI()
    app.state.oidc_validator = OidcValidator(
        issuer=keycloak,
        audience="sentinel-cli",
        groups_claim="groups",
        group_roles={"operators": Role.operator},
    )

    @app.get("/viewer")
    async def viewer(principal: Annotated[Principal, Depends(require_viewer)]) -> dict[str, str]:
        return {"role": str(principal.role)}

    @app.get("/operator")
    async def operator(
        principal: Annotated[Principal, Depends(require_operator)],
    ) -> dict[str, str]:
        return {"role": str(principal.role)}

    @app.get("/admin")
    async def admin(principal: Annotated[Principal, Depends(require_admin)]) -> dict[str, str]:
        return {"role": str(principal.role)}

    bearer = " ".join(("Bearer", tokens["access_token"]))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://sentinel.test"
    ) as client:
        assert (await client.get("/viewer", headers={"Authorization": bearer})).status_code == 200
        assert (await client.get("/operator", headers={"Authorization": bearer})).status_code == 200
        assert (await client.get("/admin", headers={"Authorization": bearer})).status_code == 403
        app.state.oidc_validator = OidcValidator(
            issuer=keycloak,
            audience="wrong-audience",
            groups_claim="groups",
            group_roles={"operators": Role.operator},
        )
        assert (await client.get("/viewer", headers={"Authorization": bearer})).status_code == 401

    original_refresh = tokens["refresh_token"]
    tokens["expires_at"] = 1
    store.save(tokens)
    processes = [
        subprocess.Popen(
            [sys.executable, "-m", "sentinel.cli.main", "whoami"],
            env=os.environ.copy(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(4)
    ]
    for process in processes:
        stdout, stderr = process.communicate(timeout=90)
        assert process.returncode == 0, stderr
        assert "subject=" in stdout
    refresh_token = store.load()["refresh_token"]
    assert refresh_token != original_refresh
    with pytest.raises(httpx.HTTPStatusError):
        auth.refresh_access_token(
            issuer=keycloak, client_id="sentinel-cli", refresh_token=original_refresh
        )
    assert auth.logout(store)
    assert store.load() is None
    with pytest.raises(httpx.HTTPStatusError):
        auth.refresh_access_token(
            issuer=keycloak, client_id="sentinel-cli", refresh_token=refresh_token
        )


@pytest.mark.parametrize("entry", ["prefilled", "manual"])
def test_headless_device_login_against_keycloak(
    keycloak: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry: str,
) -> None:
    monkeypatch.setenv("SENTINEL_OIDC_ISSUER", keycloak)
    monkeypatch.setenv("SENTINEL_OIDC_CLIENT_ID", "sentinel-cli")
    monkeypatch.setenv("SENTINEL_OIDC_SCOPE", "openid profile email")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("SENTINEL_OIDC_CLIENT_SECRET", raising=False)
    monkeypatch.setattr(auth.webbrowser, "open", lambda url: False)
    errors: list[Exception] = []
    threads: list[threading.Thread] = []
    seen_forms: list[list[str]] = []
    seen_pages: list[tuple[int, str]] = []
    real_client = httpx.Client

    class BoundedClient(real_client):
        def post(self, url: Any, **kwargs: Any) -> httpx.Response:
            response = super().post(url, **kwargs)
            if str(url).endswith("/auth/device") and response.is_success:
                payload = response.json()
                payload["expires_in"] = min(payload["expires_in"], 25)
                return httpx.Response(response.status_code, json=payload, request=response.request)
            return response

    monkeypatch.setattr(auth.httpx, "Client", BoundedClient)

    def show_device_code(message: str) -> None:
        prefix, separator, code = message.partition(" and enter code ")
        assert separator and prefix.startswith("Visit ")
        uri = prefix.removeprefix("Visit ")

        def approve() -> None:
            try:
                with httpx.Client(
                    follow_redirects=False,
                    timeout=15,
                    headers={"Accept": "text/html,application/xhtml+xml"},
                ) as client:
                    if entry == "manual":
                        page = client.get(uri)
                    else:
                        page = client.get(uri, params={"user_code": code})
                    for _ in range(12):
                        seen_pages.append((page.status_code, page.url.path))
                        if page.status_code >= 500:
                            page.raise_for_status()
                        for cookie in client.cookies.jar:
                            if cookie.domain == "127.0.0.1":
                                cookie.secure = False
                        if page.is_redirect:
                            page = client.get(urljoin(str(page.url), page.headers["location"]))
                            continue
                        parser = _DeviceForms()
                        parser.feed(page.text)
                        forms = [form for form in parser.forms if form["action"]]
                        if not forms:
                            if page.status_code >= 400:
                                raise RuntimeError(f"device page returned HTTP {page.status_code}")
                            return
                        form = forms[0]
                        fields = form["fields"]
                        seen_forms.append(list(fields))
                        if "user_code" in fields:
                            fields["user_code"] = code
                        if "device_user_code" in fields:
                            fields["device_user_code"] = code
                        if "username" in fields:
                            fields.update(username="operator", password="test-user-only")
                        if "accept" in fields:
                            fields["accept"] = "Yes"
                        action = urljoin(str(page.url), form["action"])
                        seen_pages.append((0, f"{form['method']} {urlparse(action).path}"))
                        if form["method"] == "get":
                            page = client.get(action, params=fields)
                        else:
                            page = client.post(action, data=fields)
                    raise RuntimeError("device approval exceeded expected browser steps")
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=approve)
        threads.append(thread)
        thread.start()

    monkeypatch.setattr("builtins.print", show_device_code)
    result = CliRunner().invoke(cli_app, ["login"])
    for thread in threads:
        thread.join(timeout=20)
    assert threads and not errors, (
        f"device approval failed: {errors}; forms={seen_forms}; pages={seen_pages}"
    )
    assert result.exit_code == 0, (
        f"device login failed: {result.stderr} {result.exception}; "
        f"forms={seen_forms}; pages={seen_pages}"
    )
    tokens = auth.TokenStore().load()
    assert tokens and tokens.get("refresh_token")
    validator = OidcValidator(
        issuer=keycloak,
        audience="sentinel-cli",
        groups_claim="groups",
        group_roles={"operators": Role.operator},
    )
    principal = asyncio.run(validator.principal(tokens["access_token"]))
    assert principal.role == Role.operator
    assert auth.logout()


def test_headless_copy_paste_callback_against_keycloak(
    keycloak: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SENTINEL_OIDC_ISSUER", keycloak)
    monkeypatch.setenv("SENTINEL_OIDC_CLIENT_ID", "sentinel-cli")
    monkeypatch.setenv("SENTINEL_OIDC_SCOPE", "openid profile email")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("SENTINEL_OIDC_CLIENT_SECRET", raising=False)
    monkeypatch.setattr(auth.webbrowser, "open", lambda url: False)
    discovery = auth.oidc_discovery(keycloak)
    discovery.pop("device_authorization_endpoint", None)
    original_discovery = auth.oidc_discovery
    monkeypatch.setattr(auth, "oidc_discovery", lambda issuer: discovery)
    urls: list[str] = []

    def show_url(message: str) -> None:
        prefix = "Open this URL in a browser: "
        assert message.startswith(prefix)
        urls.append(message.removeprefix(prefix))

    def copy_callback(prompt: str) -> str:
        assert urls
        with httpx.Client(follow_redirects=True, timeout=30) as client:
            page = client.get(urls[0])
            page.raise_for_status()
            parser = _FormParser()
            parser.feed(page.text)
            assert parser.action
            for cookie in client.cookies.jar:
                if cookie.domain == "127.0.0.1":
                    cookie.secure = False
            response = client.post(
                urljoin(str(page.url), parser.action),
                data={"username": "operator", "password": "test-user-only"},
                follow_redirects=False,
            )
            assert response.status_code in {302, 303}
            callback = response.headers["location"]
            assert urlparse(callback).path == "/callback"
            return callback

    monkeypatch.setattr("builtins.print", show_url)
    monkeypatch.setattr("builtins.input", copy_callback)
    result = CliRunner().invoke(cli_app, ["login"])
    assert result.exit_code == 0, f"copy-paste login failed: {result.stderr} {result.exception}"
    tokens = auth.TokenStore().load()
    assert tokens and tokens.get("refresh_token")
    validator = OidcValidator(
        issuer=keycloak,
        audience="sentinel-cli",
        groups_claim="groups",
        group_roles={"operators": Role.operator},
    )
    assert asyncio.run(validator.principal(tokens["access_token"])).role == Role.operator
    monkeypatch.setattr(auth, "oidc_discovery", original_discovery)
    assert auth.logout()
