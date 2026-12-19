"""OIDC authorization and secure token storage for the Sentinel CLI."""

from __future__ import annotations

import base64
import contextlib
import csv
import hashlib
import io
import json
import os
import secrets
import subprocess
import tempfile
import time
import webbrowser
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
from filelock import FileLock, Timeout

from sentinel.oidc import validate_secure_url

DEFAULT_SCOPE = "openid profile email offline_access"
DEFAULT_API_URL = "http://localhost:8000"
_CALLBACK_TIMEOUT_SECONDS = 300
_TOKEN_LOCK_TIMEOUT_SECONDS = 120


def _secure_windows_file(path: Path) -> None:
    system32 = Path(os.environ["SYSTEMROOT"]) / "System32"
    try:
        identity = subprocess.run(
            [str(system32 / "whoami.exe"), "/user", "/fo", "csv", "/nh"],
            check=True,
            capture_output=True,
            text=True,
        )
        row = next(csv.reader(io.StringIO(identity.stdout)))
        sid = row[1]
        if not sid.startswith("S-1-"):
            raise RuntimeError("could not determine Windows user SID")
        subprocess.run(
            [str(system32 / "icacls.exe"), str(path), "/inheritance:r", "/grant:r", f"*{sid}:F"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError, StopIteration, IndexError) as exc:
        raise RuntimeError("could not restrict Windows token-file permissions") from exc


def default_token_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "sentinel" / "tokens.json"
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "sentinel" / "tokens.json"


class TokenStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_token_path()

    def load(self) -> dict[str, Any] | None:
        if not self.path.is_file():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"cannot read Sentinel token file {self.path}: {exc}") from exc
        if not isinstance(data, dict):
            raise RuntimeError(f"invalid Sentinel token file {self.path}")
        return data

    def save(self, tokens: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".tokens-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                if os.name == "nt":
                    _secure_windows_file(Path(tmp_name))
                json.dump(tokens, handle)
                handle.write("\n")
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, self.path)
            if os.name != "nt":
                os.chmod(self.path, 0o600)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def clear(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with FileLock(str(self.path) + ".lock", timeout=_TOKEN_LOCK_TIMEOUT_SECONDS):
                yield
        except Timeout as exc:
            raise RuntimeError("timed out waiting for the local token lock") from exc
        except OSError as exc:
            raise RuntimeError(f"cannot access local token file or lock: {exc}") from exc


def oidc_discovery(
    issuer: str,
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    validate_secure_url(issuer, purpose="OIDC")
    url = f"{issuer.rstrip('/')}/.well-known/openid-configuration"
    with httpx.Client(timeout=30.0, transport=transport) as client:
        response = client.get(url)
        response.raise_for_status()
        metadata = response.json()
    if not isinstance(metadata, dict):
        raise RuntimeError("OIDC discovery document is not a JSON object")
    if metadata.get("issuer") != issuer:
        raise RuntimeError("OIDC discovery issuer does not match the configured issuer")
    for required in ("authorization_endpoint", "token_endpoint"):
        if not isinstance(metadata.get(required), str) or not metadata[required]:
            raise RuntimeError(f"OIDC discovery document has no {required}")
        validate_secure_url(metadata[required], purpose="OIDC")
    for optional in ("device_authorization_endpoint", "revocation_endpoint"):
        if optional in metadata:
            if not isinstance(metadata[optional], str) or not metadata[optional]:
                raise RuntimeError(f"OIDC discovery document has an invalid {optional}")
            validate_secure_url(metadata[optional], purpose="OIDC")
    return metadata


def load_access_token(store: TokenStore | None = None) -> str:
    store = store or TokenStore()
    with store.locked():
        return _load_access_token_locked(store)


def _load_access_token_locked(store: TokenStore) -> str:
    tokens = store.load()
    if tokens is None:
        raise RuntimeError("not logged in: run `sentinel login`")
    issuer = tokens.get("issuer")
    client_id = tokens.get("client_id")
    if issuer is not None and not isinstance(issuer, str):
        raise RuntimeError("stored login has an invalid issuer; run `sentinel login`")
    if client_id is not None and not isinstance(client_id, str):
        raise RuntimeError("stored login has an invalid client ID; run `sentinel login`")
    configured_issuer = os.environ.get("SENTINEL_OIDC_ISSUER")
    configured_client_id = os.environ.get("SENTINEL_OIDC_CLIENT_ID")
    if configured_issuer and issuer and configured_issuer != issuer:
        raise RuntimeError(
            "stored login issuer differs from configured issuer; run `sentinel login`"
        )
    if configured_client_id and client_id and configured_client_id != client_id:
        raise RuntimeError(
            "stored login client ID differs from configuration; run `sentinel login`"
        )
    access_token = tokens.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        raise RuntimeError("stored login is missing an access token")

    expires_at = tokens.get("expires_at")
    if isinstance(expires_at, (int, float)) and expires_at > time.time() + 60:
        return access_token

    refresh_token = tokens.get("refresh_token")
    if not isinstance(issuer, str) or not isinstance(client_id, str):
        raise RuntimeError("stored login is missing issuer or client ID; run `sentinel login`")
    if not isinstance(refresh_token, str) or not refresh_token:
        raise RuntimeError("login is expired: run `sentinel login`")

    try:
        refreshed = refresh_access_token(
            issuer=issuer,
            client_id=client_id,
            refresh_token=refresh_token,
        )
    except httpx.HTTPError as exc:
        raise RuntimeError(
            "token refresh failed; check the provider or run `sentinel login`"
        ) from exc
    refreshed.update(
        {
            "issuer": tokens.get("issuer", issuer),
            "client_id": tokens.get("client_id", client_id),
        }
    )
    if not refreshed.get("refresh_token"):
        refreshed["refresh_token"] = refresh_token
    store.save(refreshed)
    return str(refreshed["access_token"])


def refresh_access_token(
    *,
    issuer: str,
    client_id: str,
    refresh_token: str,
) -> dict[str, Any]:
    discovery = oidc_discovery(issuer)
    data: dict[str, str] = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
    }
    client_secret = os.environ.get("SENTINEL_OIDC_CLIENT_SECRET")
    if client_secret:
        data["client_secret"] = client_secret
    with httpx.Client(timeout=30.0) as client:
        response = client.post(str(discovery["token_endpoint"]), data=data)
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("access_token"), str):
        raise RuntimeError("OIDC provider did not return an access token")
    return normalize_token_payload(payload)


def revoke_refresh_token(*, issuer: str, client_id: str, refresh_token: str) -> None:
    discovery = oidc_discovery(issuer)
    endpoint = discovery.get("revocation_endpoint")
    if endpoint is None:
        return
    if not isinstance(endpoint, str) or not endpoint:
        raise RuntimeError("OIDC discovery document has an invalid revocation endpoint")
    data = {"token": refresh_token, "token_type_hint": "refresh_token", "client_id": client_id}
    client_secret = os.environ.get("SENTINEL_OIDC_CLIENT_SECRET")
    if client_secret:
        data["client_secret"] = client_secret
    with httpx.Client(timeout=30.0) as client:
        response = client.post(endpoint, data=data)
        response.raise_for_status()


def logout(store: TokenStore | None = None) -> bool:
    store = store or TokenStore()
    with store.locked():
        return _logout_locked(store)


def _logout_locked(store: TokenStore) -> bool:
    tokens = store.load()
    if tokens is None:
        return False
    try:
        refresh_token = tokens.get("refresh_token")
        if refresh_token:
            issuer = tokens.get("issuer")
            client_id = tokens.get("client_id")
            if (
                not isinstance(issuer, str)
                or not issuer
                or not isinstance(client_id, str)
                or not client_id
                or not isinstance(refresh_token, str)
            ):
                raise RuntimeError("stored login lacks information needed for token revocation")
            revoke_refresh_token(issuer=issuer, client_id=client_id, refresh_token=refresh_token)
    finally:
        store.clear()
    return True


def normalize_token_payload(payload: dict[str, Any]) -> dict[str, Any]:
    expires_in = payload.get("expires_in")
    if isinstance(expires_in, bool) or not isinstance(expires_in, (int, float)) or expires_in <= 0:
        raise RuntimeError("OIDC token response must contain a positive expires_in")
    expires_at = time.time() + float(expires_in)
    return {
        "access_token": payload["access_token"],
        "refresh_token": payload.get("refresh_token"),
        "id_token": payload.get("id_token"),
        "expires_at": expires_at,
    }


def device_login(
    *, discovery: dict[str, Any], issuer: str, client_id: str, scope: str
) -> dict[str, Any]:
    endpoint = discovery.get("device_authorization_endpoint")
    if not isinstance(endpoint, str) or not endpoint:
        raise RuntimeError("OIDC provider does not advertise device authorization")
    client_secret = os.environ.get("SENTINEL_OIDC_CLIENT_SECRET")
    device_data = {"client_id": client_id, "scope": scope}
    if client_secret:
        device_data["client_secret"] = client_secret
    with httpx.Client(timeout=30.0) as client:
        response = client.post(endpoint, data=device_data)
        response.raise_for_status()
        device = response.json()
        if not isinstance(device, dict):
            raise RuntimeError("invalid device authorization response")
        code = device.get("device_code")
        user_code = device.get("user_code")
        uri = device.get("verification_uri")
        expires_in = device.get("expires_in")
        interval = device.get("interval", 5)
        if (
            not isinstance(code, str)
            or not code
            or not isinstance(user_code, str)
            or not user_code
            or not isinstance(uri, str)
            or not uri
            or isinstance(expires_in, bool)
            or not isinstance(expires_in, (int, float))
            or expires_in <= 0
            or isinstance(interval, bool)
            or not isinstance(interval, (int, float))
            or interval <= 0
        ):
            raise RuntimeError("invalid device authorization response")
        validate_secure_url(uri, purpose="OIDC")
        print(f"Visit {uri} and enter code {user_code}")
        deadline = time.monotonic() + expires_in
        while time.monotonic() < deadline:
            time.sleep(min(interval, max(0, deadline - time.monotonic())))
            if time.monotonic() >= deadline:
                break
            token_data = {
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": code,
                "client_id": client_id,
            }
            if client_secret:
                token_data["client_secret"] = client_secret
            result = client.post(str(discovery["token_endpoint"]), data=token_data)
            if result.is_success:
                payload = result.json()
                if not isinstance(payload, dict) or not isinstance(
                    payload.get("access_token"), str
                ):
                    raise RuntimeError("OIDC provider did not return an access token")
                tokens = normalize_token_payload(payload)
                tokens.update({"issuer": issuer, "client_id": client_id})
                return tokens
            try:
                error = result.json().get("error")
            except (ValueError, AttributeError):
                result.raise_for_status()
                raise
            if error == "authorization_pending":
                continue
            if error == "slow_down":
                interval += 5
                continue
            raise RuntimeError(f"device authorization failed: {error or result.status_code}")
    raise RuntimeError("device authorization expired")


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    return verifier, challenge


def _loopback_login(
    *,
    discovery: dict[str, Any],
    issuer: str,
    client_id: str,
    scope: str,
) -> dict[str, Any]:
    state = secrets.token_urlsafe(32)
    verifier, challenge = _pkce_pair()
    result: dict[str, Any] = {}

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            from urllib.parse import parse_qs, urlparse

            query = parse_qs(urlparse(self.path).query)
            result["error"] = query.get("error", [None])[0]
            result["error_description"] = query.get("error_description", [None])[0]
            returned_state = query.get("state", [None])[0]
            if returned_state != state:
                result["error"] = "invalid_state"
                result["error_description"] = "OIDC callback state did not match"
            else:
                result["code"] = query.get("code", [None])[0]
            body = b"Login received. You may close this browser window."
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), CallbackHandler)
    server.timeout = _CALLBACK_TIMEOUT_SECONDS
    port = int(server.server_address[1])
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    authorization_url = f"{discovery['authorization_endpoint']}?{urlencode(params)}"

    if not webbrowser.open(authorization_url):
        server.server_close()
        if discovery.get("device_authorization_endpoint"):
            return device_login(
                discovery=discovery, issuer=issuer, client_id=client_id, scope=scope
            )
        print(f"Open this URL in a browser: {authorization_url}")
        callback_url = input("After login, paste the callback URL: ").strip()
        callback = urlparse(callback_url)
        query = parse_qs(callback.query)
        returned_state = query.get("state", [None])[0]
        if returned_state != state:
            raise RuntimeError("OIDC callback state did not match")
        result["error"] = query.get("error", [None])[0]
        result["error_description"] = query.get("error_description", [None])[0]
        result["code"] = query.get("code", [None])[0]
    else:
        thread = Thread(target=server.handle_request, daemon=True)
        thread.start()
        thread.join(timeout=_CALLBACK_TIMEOUT_SECONDS + 1)
        server.server_close()
        if thread.is_alive():
            raise RuntimeError("OIDC login timed out waiting for the browser callback")
    if result.get("error"):
        raise RuntimeError(
            f"OIDC login failed: {result.get('error_description') or result['error']}"
        )
    code = result.get("code")
    if not isinstance(code, str) or not code:
        raise RuntimeError("OIDC callback did not include an authorization code")

    data: dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": verifier,
    }
    client_secret = os.environ.get("SENTINEL_OIDC_CLIENT_SECRET")
    if client_secret:
        data["client_secret"] = client_secret
    with httpx.Client(timeout=30.0) as client:
        response = client.post(str(discovery["token_endpoint"]), data=data)
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("access_token"), str):
        raise RuntimeError("OIDC provider did not return an access token")
    tokens = normalize_token_payload(payload)
    tokens.update({"issuer": issuer, "client_id": client_id})
    return tokens


def login(*, store: TokenStore | None = None) -> dict[str, Any]:
    issuer = os.environ.get("SENTINEL_OIDC_ISSUER")
    client_id = os.environ.get("SENTINEL_OIDC_CLIENT_ID")
    if not issuer:
        raise RuntimeError("SENTINEL_OIDC_ISSUER is required")
    if not client_id:
        raise RuntimeError("SENTINEL_OIDC_CLIENT_ID is required")

    discovery = oidc_discovery(issuer)
    scope = os.environ.get("SENTINEL_OIDC_SCOPE", DEFAULT_SCOPE)
    tokens = _loopback_login(
        discovery=discovery,
        issuer=issuer,
        client_id=client_id,
        scope=scope,
    )
    target = store or TokenStore()
    with target.locked():
        target.save(tokens)
    return tokens


def jwt_claims(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        raise RuntimeError("stored access token is not a JWT")
    payload = parts[1]
    payload += "=" * (-len(payload) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("stored access token has invalid claims") from exc
    if not isinstance(claims, dict):
        raise RuntimeError("stored access token claims are invalid")
    return claims
