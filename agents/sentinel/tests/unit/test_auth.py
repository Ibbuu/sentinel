"""Unit tests for OIDC auth + RBAC (ADR 0017 §1-2). Fully offline: a test RSA
key signs JWTs and the validator verifies them against that same key injected as
a static JWKS — no real IdP, no network."""

import time

import pytest
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey

from sentinel.api.auth import OidcValidator, Role, TokenInvalid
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
