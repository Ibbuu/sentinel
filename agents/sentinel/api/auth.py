"""OIDC authentication + operator RBAC (ADR 0017 §1-2).

Operators authenticate with an OIDC Bearer token. The API validates it against
the issuer's JWKS (signature, ``iss``, ``aud``, ``exp``) and derives an
authenticated :class:`Principal` — subject, email, groups, and a :class:`Role`
mapped from the token's group claim. Under SHIC (ADR 0015) RBAC is
deployment-scoped: three roles, no resource-scoping.

The JWKS is fetched from the issuer's discovery document and cached; a decode
failure triggers at most one throttled refresh to pick up a rotated signing key.
Tests inject a ``key_set`` directly, so the whole validate/role path is offline
unit-testable without a real IdP.
"""

from __future__ import annotations

import asyncio
import time
from enum import IntEnum

import httpx
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet
from pydantic import BaseModel

from sentinel.config import Settings
from sentinel.oidc import validate_secure_url


class Role(IntEnum):
    """Operator RBAC roles (ADR 0017 §2), ordered: admin outranks operator
    outranks viewer. Comparisons use the int order for ``>=`` role checks."""

    viewer = 1
    operator = 2
    admin = 3


class TokenInvalid(Exception):
    """The bearer token failed validation (bad signature, claim, or expiry)."""


class OidcUnavailable(Exception):
    """The issuer's discovery document or signing keys are unavailable."""


class Principal(BaseModel):
    """An authenticated operator. ``role`` is ``None`` when the token is valid
    but none of the principal's groups grant any role (authenticated but
    unauthorized → 403 at the role check)."""

    sub: str
    email: str | None
    groups: list[str]
    role: Role | None

    @property
    def identity(self) -> str:
        """The value recorded as ``decided_by`` / ``reported_by`` — email when
        present (human-readable in the audit trail), else the subject."""
        return self.email or self.sub


#: Do not refresh the JWKS more than once per this many seconds — bad tokens
#: must not let an attacker hammer the issuer's JWKS endpoint.
_JWKS_REFRESH_THROTTLE_SECONDS = 60.0


class OidcValidator:
    """Validates OIDC bearer tokens and maps them to a :class:`Principal`."""

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        groups_claim: str,
        group_roles: dict[str, Role],
        key_set: KeySet | None = None,
    ) -> None:
        validate_secure_url(issuer, purpose="OIDC")
        self._issuer = issuer
        self._audience = audience
        self._groups_claim = groups_claim
        self._group_roles = group_roles
        self._key_set = key_set
        #: Injected keys (tests) are static — never HTTP-fetched or refreshed.
        self._static_keys = key_set is not None
        self._lock = asyncio.Lock()
        self._last_refresh = 0.0
        self._claims_request = jwt.JWTClaimsRegistry(
            iss={"essential": True, "value": issuer},
            aud={"essential": True, "value": audience},
            exp={"essential": True},
            sub={"essential": True},
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> OidcValidator | None:
        """Build a validator from config, or ``None`` when OIDC is not
        configured (no issuer) — the dependency then fails operator routes closed."""
        if not settings.oidc_issuer:
            return None
        audience = settings.oidc_audience or settings.oidc_client_id
        if not audience:
            raise ValueError("SENTINEL_OIDC_AUDIENCE or SENTINEL_OIDC_CLIENT_ID is required")
        # Later (higher) roles overwrite earlier ones, so a group listed in two
        # tiers gets the stronger; _role_for still takes the max across a user's
        # groups.
        group_roles: dict[str, Role] = {}
        for group in settings.oidc_viewer_groups:
            group_roles[group] = Role.viewer
        for group in settings.oidc_operator_groups:
            group_roles[group] = Role.operator
        for group in settings.oidc_admin_groups:
            group_roles[group] = Role.admin
        return cls(
            issuer=settings.oidc_issuer,
            audience=audience,
            groups_claim=settings.oidc_groups_claim,
            group_roles=group_roles,
        )

    async def _keys(self, *, force: bool = False) -> KeySet:
        # Injected keys (tests) are static: never fetch or refresh.
        if self._key_set is not None and (self._static_keys or not force):
            return self._key_set
        async with self._lock:
            now = time.monotonic()
            if self._key_set is not None and (self._static_keys or not force):
                return self._key_set
            if (
                force
                and self._key_set is not None
                and (now - self._last_refresh) < _JWKS_REFRESH_THROTTLE_SECONDS
            ):
                # Refreshed too recently — reuse what we have rather than hammer.
                return self._key_set
            try:
                jwks_uri = await self._discover_jwks_uri()
                async with httpx.AsyncClient(timeout=10.0) as client:
                    response = await client.get(jwks_uri)
                    response.raise_for_status()
                    self._key_set = KeySet.import_key_set(response.json())
            except (httpx.HTTPError, ValueError, TypeError, KeyError, JoseError) as exc:
                raise OidcUnavailable("OIDC discovery or signing keys unavailable") from exc
            self._last_refresh = now
            return self._key_set

    async def _discover_jwks_uri(self) -> str:
        url = self._issuer.rstrip("/") + "/.well-known/openid-configuration"
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(url)
            response.raise_for_status()
            metadata = response.json()
        if not isinstance(metadata, dict) or metadata.get("issuer") != self._issuer:
            raise OidcUnavailable("OIDC discovery issuer does not match configuration")
        jwks_uri = metadata.get("jwks_uri")
        if not isinstance(jwks_uri, str) or not jwks_uri:
            raise OidcUnavailable("OIDC discovery document has no valid jwks_uri")
        try:
            validate_secure_url(jwks_uri, purpose="OIDC")
        except RuntimeError as exc:
            raise OidcUnavailable(str(exc)) from exc
        return jwks_uri

    async def _decode(self, token: str, keys: KeySet) -> dict[str, object]:
        decoded = jwt.decode(token, keys)
        self._claims_request.validate(decoded.claims)
        return dict(decoded.claims)

    async def validate(self, token: str) -> dict[str, object]:
        """Verify the token and return its claims, or raise :class:`TokenInvalid`.
        On a decode failure with a cached key set, refresh the JWKS once (for key
        rotation) and retry."""
        keys = await self._keys()
        try:
            return await self._decode(token, keys)
        except JoseError as first_error:
            try:
                keys = await self._keys(force=True)
                return await self._decode(token, keys)
            except JoseError:
                raise TokenInvalid(str(first_error)) from first_error

    async def principal(self, token: str) -> Principal:
        claims = await self.validate(token)
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            raise TokenInvalid("token subject is missing or invalid")
        raw_groups = claims.get(self._groups_claim)
        if isinstance(raw_groups, str):
            groups = [raw_groups]
        elif isinstance(raw_groups, list):
            groups = [str(g) for g in raw_groups]
        else:
            groups = []
        email = claims.get("email")
        return Principal(
            sub=sub,
            email=str(email) if email is not None else None,
            groups=groups,
            role=self._role_for(groups),
        )

    def _role_for(self, groups: list[str]) -> Role | None:
        best: Role | None = None
        for group in groups:
            role = self._group_roles.get(group)
            if role is not None and (best is None or role > best):
                best = role
        return best
