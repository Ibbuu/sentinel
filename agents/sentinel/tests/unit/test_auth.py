"""Unit tests for OIDC auth + RBAC (ADR 0017 §1-2). Fully offline: a test RSA
key signs JWTs and the validator verifies them against that same key injected as
a static JWKS — no real IdP, no network."""

import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey

from sentinel.api.auth import OidcUnavailable, OidcValidator, Role, TokenInvalid
from sentinel.api.dependencies import authenticated_principal
from sentinel.config import Settings

_ISS = "https://issuer.test"
_AUD = "sentinel"


@pytest.fixture(scope="module")
def signing_key() -> RSAKey:
    return RSAKey.generate_key(2048, parameters={"kid": "test-key"})


@pytest.fixture
def validator(signing_key: RSAKey) -> OidcValidator:
    return OidcValidator(
        issuer=_ISS,
        audience=_AUD,
        groups_claim="groups",
        group_roles={"viewers": Role.viewer, "oncall": Role.operator, "admins": Role.admin},
        key_set=KeySet([signing_key]),
    )


def _token(key: RSAKey, **claims: object) -> str:
    base: dict[str, object] = {"iss": _ISS, "aud": _AUD, "sub": "u1", "exp": int(time.time()) + 300}
    base.update(claims)
    return jwt.encode({"alg": "RS256", "kid": key.kid}, base, key)


async def test_valid_token_yields_principal(validator: OidcValidator, signing_key: RSAKey) -> None:
    p = await validator.principal(_token(signing_key, email="a@b.c", groups=["oncall"]))
    assert p.sub == "u1"
    assert p.email == "a@b.c"
    assert p.role == Role.operator
    assert p.identity == "a@b.c"


async def test_highest_role_wins(validator: OidcValidator, signing_key: RSAKey) -> None:
    p = await validator.principal(_token(signing_key, groups=["viewers", "admins", "oncall"]))
    assert p.role == Role.admin


async def test_no_matching_group_has_no_role(validator: OidcValidator, signing_key: RSAKey) -> None:
    p = await validator.principal(_token(signing_key, groups=["randos"]))
    assert p.role is None


async def test_identity_falls_back_to_sub(validator: OidcValidator, signing_key: RSAKey) -> None:
    p = await validator.principal(_token(signing_key, groups=["viewers"]))  # no email claim
    assert p.identity == "u1"


async def test_expired_token_rejected(validator: OidcValidator, signing_key: RSAKey) -> None:
    with pytest.raises(TokenInvalid):
        await validator.principal(_token(signing_key, groups=["oncall"], exp=int(time.time()) - 10))


async def test_wrong_audience_rejected(validator: OidcValidator, signing_key: RSAKey) -> None:
    with pytest.raises(TokenInvalid):
        await validator.principal(_token(signing_key, aud="someone-else", groups=["oncall"]))


async def test_wrong_issuer_rejected(validator: OidcValidator, signing_key: RSAKey) -> None:
    with pytest.raises(TokenInvalid):
        await validator.principal(_token(signing_key, iss="https://evil.test", groups=["oncall"]))


async def test_bad_signature_rejected(validator: OidcValidator) -> None:
    # Same kid, different key → signature check fails against the injected JWKS.
    impostor = RSAKey.generate_key(2048, parameters={"kid": "test-key"})
    with pytest.raises(TokenInvalid):
        await validator.principal(_token(impostor, groups=["oncall"]))


@pytest.mark.parametrize("subject", ["", None, 123])
async def test_invalid_subject_rejected(
    validator: OidcValidator, signing_key: RSAKey, subject: object
) -> None:
    with pytest.raises(TokenInvalid):
        await validator.principal(_token(signing_key, sub=subject))


def test_from_settings_is_none_without_issuer() -> None:
    settings = Settings(database_url="postgresql+psycopg://u:p@h/db", s3_bucket="b")  # type: ignore[call-arg]
    assert OidcValidator.from_settings(settings) is None


def test_from_settings_builds_group_role_map_and_audience_fallback() -> None:
    settings = Settings(  # type: ignore[call-arg]
        database_url="postgresql+psycopg://u:p@h/db",
        s3_bucket="b",
        oidc_issuer=_ISS,
        oidc_client_id="client-abc",
        oidc_admin_groups=["admins"],
        oidc_operator_groups=["oncall"],
        oidc_viewer_groups=["viewers"],
    )
    validator = OidcValidator.from_settings(settings)
    assert validator is not None
    assert validator._group_roles == {
        "viewers": Role.viewer,
        "oncall": Role.operator,
        "admins": Role.admin,
    }
    assert validator._audience == "client-abc"  # falls back to client_id when audience unset


@pytest.mark.parametrize(
    "metadata",
    [
        {"issuer": "https://other.test", "jwks_uri": "https://issuer.test/keys"},
        {"issuer": _ISS, "jwks_uri": "http://attacker.test/keys"},
        {"issuer": _ISS, "jwks_uri": 42},
        [],
    ],
)
async def test_discovery_rejects_invalid_metadata(
    metadata: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = []
    real_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=metadata)

    monkeypatch.setattr(
        "sentinel.api.auth.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler)),
    )
    validator = OidcValidator(issuer=_ISS, audience=_AUD, groups_claim="groups", group_roles={})
    with pytest.raises(OidcUnavailable):
        await validator.validate("invalid")
    assert seen == [f"{_ISS}/.well-known/openid-configuration"]


def test_validator_rejects_insecure_remote_issuer() -> None:
    with pytest.raises(RuntimeError, match="HTTPS"):
        OidcValidator(
            issuer="http://issuer.test", audience=_AUD, groups_claim="groups", group_roles={}
        )


async def test_discovery_loads_and_rotates_signing_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    first = RSAKey.generate_key(2048, parameters={"kid": "first"})
    second = RSAKey.generate_key(2048, parameters={"kid": "second"})
    current = [first]
    key_requests = []
    real_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(200, json={"issuer": _ISS, "jwks_uri": f"{_ISS}/keys"})
        key_requests.append(1)
        return httpx.Response(200, json={"keys": [current[0].as_dict(is_private=False)]})

    monkeypatch.setattr(
        "sentinel.api.auth.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler)),
    )
    validator = OidcValidator(issuer=_ISS, audience=_AUD, groups_claim="groups", group_roles={})
    assert (await validator.validate(_token(first)))["sub"] == "u1"
    current[0] = second
    validator._last_refresh -= 61
    assert (await validator.validate(_token(second)))["sub"] == "u1"
    assert len(key_requests) == 2


async def test_unavailable_oidc_returns_503_without_exposing_provider_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("provider unavailable", request=request)

    monkeypatch.setattr(
        "sentinel.api.auth.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler)),
    )
    validator = OidcValidator(issuer=_ISS, audience=_AUD, groups_claim="groups", group_roles={})
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(oidc_validator=validator)))
    with pytest.raises(HTTPException) as exc:
        await authenticated_principal(request, authorization="Bearer invalid")
    assert exc.value.status_code == 503
    assert exc.value.detail == "OIDC discovery or signing keys unavailable"
