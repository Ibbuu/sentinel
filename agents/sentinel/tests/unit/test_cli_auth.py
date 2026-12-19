import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import pytest

from sentinel.cli import auth
from sentinel.cli.auth import TokenStore, load_access_token, oidc_discovery
from sentinel.cli.client import ApiClient


def test_token_store_writes_mode_0600(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.save(
        {
            "access_token": "access",
            "refresh_token": "refresh",
            "expires_at": 1234567890,
            "issuer": "https://issuer.test",
            "client_id": "sentinel-cli",
        }
    )
    assert store.load()["access_token"] == "access"
    if os.name != "nt":
        assert store.path.stat().st_mode & 0o777 == 0o600


def test_token_store_missing_file(tmp_path: Path) -> None:
    assert TokenStore(tmp_path / "missing.json").load() is None


@pytest.mark.skipif(os.name != "nt", reason="Windows ACLs are only available on Windows")
def test_windows_token_store_disables_acl_inheritance(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.save({"access_token": "access"})
    env = {**os.environ, "SENTINEL_TEST_TOKEN_FILE": str(store.path)}
    command = (
        "$acl = Get-Acl -LiteralPath $env:SENTINEL_TEST_TOKEN_FILE; "
        "@{protected=$acl.AreAccessRulesProtected; userSid="
        "[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
        "rules=@($acl.Access | ForEach-Object { "
        "@{inherited=$_.IsInherited; type=$_.AccessControlType.ToString(); "
        "sid=$_.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value} })} "
        "| ConvertTo-Json -Compress -Depth 4"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    acl = json.loads(result.stdout)
    assert acl["protected"] is True
    assert len(acl["rules"]) == 1
    assert acl["rules"][0] == {"inherited": False, "type": "Allow", "sid": acl["userSid"]}


def test_load_access_token_rejects_missing_token(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="not logged in"):
        load_access_token(TokenStore(tmp_path / "missing.json"))


@pytest.mark.parametrize("field", ["issuer", "client_id"])
def test_load_rejects_malformed_cached_identity(
    field: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.save({"access_token": "access", "expires_at": time.time() + 3600, field: 42})
    monkeypatch.setenv("SENTINEL_OIDC_ISSUER", "https://issuer.test")
    monkeypatch.setenv("SENTINEL_OIDC_CLIENT_ID", "client")
    with pytest.raises(RuntimeError, match="invalid"):
        load_access_token(store)


def test_api_client_sends_bearer_token() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.headers)
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    client = ApiClient(
        base_url="https://test",
        access_token="test-access",
        transport=transport,
    )
    with client:
        assert client._request("GET", "/v1/test") == {"ok": True}
    bearer = "".join(("B", "ea", "rer "))
    assert seen["authorization"] == bearer + "test-access"


def test_api_client_rejects_insecure_remote_url() -> None:
    with pytest.raises(RuntimeError, match="API URLs must use HTTPS"):
        ApiClient(base_url="http://remote.test", access_token="test-access")


def test_oidc_discovery_requires_issuer_metadata_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/.well-known/openid-configuration"
        return httpx.Response(
            200,
            json={
                "authorization_endpoint": "https://issuer.test/auth",
                "token_endpoint": "https://issuer.test/token",
                "issuer": "https://issuer.test",
            },
        )

    discovery = oidc_discovery(
        "https://issuer.test",
        transport=httpx.MockTransport(handler),
    )
    assert discovery["token_endpoint"] == "https://issuer.test/token"


def test_discovery_preserves_trailing_slash_in_issuer() -> None:
    metadata = {
        "issuer": "https://issuer.test/",
        "authorization_endpoint": "https://issuer.test/auth",
        "token_endpoint": "https://issuer.test/token",
    }
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=metadata))
    assert oidc_discovery("https://issuer.test/", transport=transport) == metadata
    with pytest.raises(RuntimeError, match="issuer"):
        oidc_discovery("https://issuer.test", transport=transport)


def test_discovery_rejects_mismatched_issuer() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "issuer": "https://other.test",
                "authorization_endpoint": "https://other.test/auth",
                "token_endpoint": "https://other.test/token",
            },
        )
    )
    with pytest.raises(RuntimeError, match="issuer"):
        oidc_discovery("https://issuer.test", transport=transport)


@pytest.mark.parametrize(
    "endpoint",
    [
        "authorization_endpoint",
        "token_endpoint",
        "device_authorization_endpoint",
        "revocation_endpoint",
    ],
)
def test_discovery_rejects_insecure_provider_endpoints(endpoint: str) -> None:
    metadata = {
        "issuer": "https://issuer.test",
        "authorization_endpoint": "https://issuer.test/auth",
        "token_endpoint": "https://issuer.test/token",
        endpoint: "http://remote.test/endpoint",
    }
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=metadata))
    with pytest.raises(RuntimeError, match="HTTPS"):
        oidc_discovery("https://issuer.test", transport=transport)


def test_refresh_uses_cached_issuer_and_saves_rotated_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.save(
        {
            "access_token": "old",
            "refresh_token": "old-refresh",
            "expires_at": 1,
            "issuer": "https://issuer.test",
            "client_id": "client",
        }
    )
    monkeypatch.delenv("SENTINEL_OIDC_ISSUER", raising=False)
    monkeypatch.delenv("SENTINEL_OIDC_CLIENT_ID", raising=False)
    calls = []

    def refresh(*, issuer: str, client_id: str, refresh_token: str) -> dict[str, object]:
        calls.append((issuer, client_id, refresh_token))
        return {
            "access_token": "new",
            "refresh_token": "new-refresh",
            "expires_at": time.time() + 3600,
        }

    monkeypatch.setattr(auth, "refresh_access_token", refresh)
    assert load_access_token(store) == "new"
    assert calls == [("https://issuer.test", "client", "old-refresh")]
    assert store.load()["refresh_token"] == "new-refresh"


def test_concurrent_processes_refresh_once(tmp_path: Path) -> None:
    refreshes = []

    class Provider(BaseHTTPRequestHandler):
        def respond(self, payload: dict[str, object]) -> None:
            data = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            self.respond(
                {
                    "issuer": issuer,
                    "authorization_endpoint": f"{issuer}/auth",
                    "token_endpoint": f"{issuer}/token",
                }
            )

        def do_POST(self) -> None:  # noqa: N802
            refreshes.append(1)
            time.sleep(1)
            self.respond({"access_token": "new", "refresh_token": "rotated", "expires_in": 300})

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    issuer = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    store = TokenStore(tmp_path / "tokens.json")
    store.save(
        {
            "access_token": "old",
            "refresh_token": "old-refresh",
            "expires_at": 1,
            "issuer": issuer,
            "client_id": "client",
        }
    )
    env = {**os.environ, "SENTINEL_OIDC_ISSUER": issuer, "SENTINEL_OIDC_CLIENT_ID": "client"}
    env.pop("SENTINEL_OIDC_CLIENT_SECRET", None)
    processes = []
    try:
        for _ in range(4):
            processes.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        "from pathlib import Path; import sys; "
                        "from sentinel.cli.auth import TokenStore, load_access_token; "
                        "print(load_access_token(TokenStore(Path(sys.argv[1]))))",
                        str(store.path),
                    ],
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )
        for process in processes:
            stdout, stderr = process.communicate(timeout=30)
            assert process.returncode == 0, stderr
            assert stdout.strip() == "new"
        assert len(refreshes) == 1
        assert store.load()["refresh_token"] == "rotated"
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait()
        server.shutdown()
        thread.join(timeout=10)
        server.server_close()


def test_refresh_rejects_different_configured_issuer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.save(
        {
            "access_token": "old",
            "refresh_token": "old-refresh",
            "expires_at": 1,
            "issuer": "https://issuer.test",
            "client_id": "client",
        }
    )
    monkeypatch.setenv("SENTINEL_OIDC_ISSUER", "https://other.test")
    monkeypatch.setenv("SENTINEL_OIDC_CLIENT_ID", "client")
    with pytest.raises(RuntimeError, match="issuer"):
        load_access_token(store)


def test_token_without_expiry_is_rejected() -> None:
    with pytest.raises(RuntimeError, match="expires_in"):
        auth.normalize_token_payload({"access_token": "access"})


def test_logout_revokes_refresh_token_and_clears_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.save(
        {
            "access_token": "access",
            "refresh_token": "refresh",
            "issuer": "https://issuer.test",
            "client_id": "client",
            "expires_at": 1,
        }
    )
    revoked = []
    monkeypatch.setattr(
        auth,
        "revoke_refresh_token",
        lambda **kwargs: revoked.append(kwargs),
    )
    auth.logout(store)
    assert revoked == [
        {"issuer": "https://issuer.test", "client_id": "client", "refresh_token": "refresh"}
    ]
    assert store.load() is None


def test_logout_clears_store_if_revocation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.save(
        {
            "access_token": "access",
            "refresh_token": "refresh",
            "issuer": "https://issuer.test",
            "client_id": "client",
            "expires_at": 1,
        }
    )

    def fail(**kwargs: str) -> None:
        raise RuntimeError("revocation unavailable")

    monkeypatch.setattr(auth, "revoke_refresh_token", fail)
    with pytest.raises(RuntimeError, match="revocation unavailable"):
        auth.logout(store)
    assert store.load() is None


def test_device_flow_polls_until_authorized(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/device":
            return httpx.Response(
                200,
                json={
                    "device_code": "device",
                    "user_code": "CODE",
                    "verification_uri": "https://issuer.test/verify",
                    "expires_in": 60,
                    "interval": 0.01,
                },
            )
        return httpx.Response(
            200, json={"access_token": "access", "refresh_token": "refresh", "expires_in": 300}
        )

    real_client = httpx.Client
    monkeypatch.setattr(
        auth.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(handler))
    )
    tokens = auth.device_login(
        discovery={
            "device_authorization_endpoint": "https://issuer.test/device",
            "token_endpoint": "https://issuer.test/token",
        },
        issuer="https://issuer.test",
        client_id="client",
        scope="openid",
    )
    assert tokens["access_token"] == "access"
    assert seen == ["https://issuer.test/device", "https://issuer.test/token"]


def test_headless_login_selects_device_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth.webbrowser, "open", lambda url: False)
    monkeypatch.setattr(auth, "device_login", lambda **kwargs: {"access_token": "device-access"})
    assert auth._loopback_login(
        discovery={
            "authorization_endpoint": "https://issuer.test/auth",
            "device_authorization_endpoint": "https://issuer.test/device",
        },
        issuer="https://issuer.test",
        client_id="client",
        scope="openid",
    ) == {"access_token": "device-access"}


@pytest.mark.parametrize(
    ("errors", "expected_sleeps", "expected_error"),
    [
        (["authorization_pending", "slow_down", "success"], [1, 1, 6], None),
        (["access_denied"], [1], "access_denied"),
        (["expired_token"], [1], "expired_token"),
    ],
)
def test_device_flow_pending_slow_down_and_errors(
    errors: list[str],
    expected_sleeps: list[int],
    expected_error: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    sleeps = []
    responses = iter(errors)
    monkeypatch.setattr(auth.time, "monotonic", lambda: now[0])

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    def handler(request: httpx.Request) -> httpx.Response:
        data = parse_qs(request.content.decode())
        assert data["client_secret"] == ["test-secret"]
        if request.url.path == "/device":
            return httpx.Response(
                200,
                json={
                    "device_code": "device",
                    "user_code": "CODE",
                    "verification_uri": "https://issuer.test/verify",
                    "expires_in": 30,
                    "interval": 1,
                },
            )
        error = next(responses)
        if error == "success":
            return httpx.Response(200, json={"access_token": "access", "expires_in": 300})
        return httpx.Response(400, json={"error": error})

    real_client = httpx.Client
    monkeypatch.setenv("SENTINEL_OIDC_CLIENT_SECRET", "test-secret")
    monkeypatch.setattr(auth.time, "sleep", sleep)
    monkeypatch.setattr(
        auth.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(handler))
    )
    args = {
        "discovery": {
            "device_authorization_endpoint": "https://issuer.test/device",
            "token_endpoint": "https://issuer.test/token",
        },
        "issuer": "https://issuer.test",
        "client_id": "client",
        "scope": "openid",
    }
    if expected_error:
        with pytest.raises(RuntimeError, match=expected_error):
            auth.device_login(**args)
    else:
        assert auth.device_login(**args)["access_token"] == "access"
    assert sleeps == expected_sleeps


def test_headless_copy_paste_preserves_pkce_and_state(monkeypatch: pytest.MonkeyPatch) -> None:
    authorization_url = []
    real_client = httpx.Client

    def browser(url: str) -> bool:
        authorization_url.append(url)
        return False

    def callback(_prompt: str) -> str:
        params = parse_qs(urlparse(authorization_url[0]).query)
        return (
            params["redirect_uri"][0]
            + "?"
            + urlencode({"code": "test-code", "state": params["state"][0]})
        )

    def handler(request: httpx.Request) -> httpx.Response:
        params = parse_qs(request.content.decode())
        assert params["code"] == ["test-code"]
        verifier = params["code_verifier"][0]
        expected = parse_qs(urlparse(authorization_url[0]).query)["code_challenge"][0]
        import base64
        import hashlib

        assert (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
            == expected
        )
        return httpx.Response(200, json={"access_token": "access", "expires_in": 300})

    monkeypatch.setattr(auth.webbrowser, "open", browser)
    monkeypatch.setattr("builtins.input", callback)
    monkeypatch.setattr(
        auth.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(handler))
    )
    tokens = auth._loopback_login(
        discovery={
            "authorization_endpoint": "https://issuer.test/auth",
            "token_endpoint": "https://issuer.test/token",
        },
        issuer="https://issuer.test",
        client_id="client",
        scope="openid",
    )
    assert tokens["access_token"] == "access"


def test_discovery_rejects_non_loopback_http() -> None:
    with pytest.raises(RuntimeError, match="HTTPS"):
        oidc_discovery("http://issuer.test")
