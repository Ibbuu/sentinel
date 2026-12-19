"""Shared URL validation for OIDC and authenticated API connections."""

from urllib.parse import urlparse


def validate_secure_url(url: str, *, purpose: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
        return
    if (
        parsed.scheme == "http"
        and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        and not parsed.username
        and not parsed.password
    ):
        return
    raise RuntimeError(f"{purpose} URLs must use HTTPS except on loopback")
