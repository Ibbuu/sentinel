"""Environment-variable configuration for Project Sentinel (Phase 1).

All runtime configuration is read from the environment via
``pydantic-settings``. Application settings use the ``SENTINEL_`` prefix
(e.g. ``SENTINEL_DATABASE_URL``); ``ANTHROPIC_API_KEY`` is read unprefixed
so it matches the convention every other tool in this repo already uses.

LangSmith tracing is configured entirely through its own environment
variables (``LANGSMITH_TRACING``, ``LANGSMITH_API_KEY``,
``LANGSMITH_PROJECT``) as of Phase 0 — it is deliberately *not* modelled
here, so there is nothing to remove or re-add.
"""

from functools import lru_cache
from typing import Literal
from uuid import UUID

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from sentinel.tenancy import DEFAULT_TENANT_ID


class Settings(BaseSettings):
    """Process configuration, populated from the environment.

    Required (no default — the process refuses to start without them):
    ``database_url``, ``s3_bucket``. The selected LLM provider's API key is
    required too, but validated at model construction (``build_chat_model``)
    rather than here, so switching providers doesn't demand the other's key.
    Everything else has a sensible default so local and test runs stay
    low-ceremony.
    """

    model_config = SettingsConfigDict(
        env_prefix="SENTINEL_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Postgres -----------------------------------------------------------
    # One URL, one driver (psycopg v3), shared by the SQLAlchemy async engine
    # and the LangGraph AsyncPostgresSaver checkpointer (chunk 4). Use the
    # psycopg dialect explicitly, e.g.
    #   postgresql+psycopg://user:pass@host:5432/sentinel
    database_url: str

    # --- Tenancy (ADR 0017 §4) ---------------------------------------------
    # Under SHIC (ADR 0015) one deployment = one tenant; Helm sets these from
    # its `tenantId` / `tenantName` values (env SENTINEL_TENANT_ID /
    # SENTINEL_TENANT_NAME). They default to the seeded single tenant so the
    # offline/dev path and existing tests work unchanged.
    tenant_id: UUID = DEFAULT_TENANT_ID
    tenant_name: str = "default"

    # --- AWS / storage ------------------------------------------------------
    s3_bucket: str
    aws_region: str = "us-east-1"

    # --- Ingestion (ADR 0007) ----------------------------------------------
    # Labels whose values form the Alertmanager dedup fingerprint, alongside
    # the always-included alertname + namespace. Set via
    # SENTINEL_ALERT_IDENTITY_LABELS as a JSON array, e.g.
    #   '["alertname", "namespace", "pod"]'
    alert_identity_labels: list[str] = Field(
        default_factory=lambda: ["alertname", "namespace", "pod"]
    )

    # --- Ingress auth (ADR 0008) -------------------------------------------
    # Shared bearer token the Alertmanager webhook must present on
    # /v1/alerts/* — a machine route can't send the operator header. Unset =
    # the alerts ingress is closed (503), so alerts never arrive unauthorated.
    alert_webhook_token: str | None = None

    # --- Egress -------------------------------------------------------------
    # Notification-only Slack incoming webhook (ADR 0005 / 0007). In a real
    # deployment this is sourced from AWS Secrets Manager into the process
    # environment, never committed to .env. None disables Slack (tests + local
    # runs without a webhook).
    slack_webhook_url: str | None = None

    # --- Kubernetes MCP servers (ADR 0003) ----------------------------------
    # In-cluster HTTP Services; defaults point at the sentinel-system
    # namespace. The read-only client never gets a handle to the write URL —
    # that separation is enforced in mcp/kubernetes.py (chunk 3), not here.
    k8s_mcp_readonly_url: str = "http://k8s-mcp-readonly.sentinel-system.svc.cluster.local:8080"
    k8s_mcp_write_url: str = "http://k8s-mcp-write.sentinel-system.svc.cluster.local:8080"

    # --- Model (ADR 0001, ADR 0010) -----------------------------------------
    # The graph nodes are provider-agnostic (they take a BaseChatModel);
    # ``build_chat_model`` constructs the concrete model for ``llm_provider``.
    # Only the selected provider's API key is needed — it's validated there.
    llm_provider: Literal["anthropic", "openai"] = "anthropic"

    anthropic_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ANTHROPIC_API_KEY", "SENTINEL_ANTHROPIC_API_KEY"),
    )
    anthropic_model: str = "claude-sonnet-4-5"

    openai_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENAI_API_KEY", "SENTINEL_OPENAI_API_KEY"),
    )
    openai_model: str = "gpt-4o"

    # --- Auth: OIDC + operator RBAC (ADR 0017 §1-2) ------------------------
    # Operators authenticate with an OIDC Bearer token (Google / Okta / Azure AD
    # / generic). The API validates it against the issuer's JWKS (aud + iss +
    # exp). Group claims map to the three roles; a user gets the HIGHEST role any
    # of their groups grants. Helm sets these; an unset issuer means OIDC is not
    # configured and operator routes fail closed. Group lists are JSON arrays in
    # the env, e.g. SENTINEL_OIDC_OPERATOR_GROUPS='["platform-oncall"]'.
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_audience: str | None = None  # the aud claim to require; falls back to client_id
    oidc_groups_claim: str = "groups"
    oidc_admin_groups: list[str] = Field(default_factory=list)
    oidc_operator_groups: list[str] = Field(default_factory=list)
    oidc_viewer_groups: list[str] = Field(default_factory=list)

    # --- Logging ------------------------------------------------------------
    log_level: str = "INFO"
    metrics_bearer_token: SecretStr | None = Field(default=None, min_length=32)


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings, constructed once and cached.

    Cached so the environment is read a single time. Tests that need a
    different environment should construct :class:`Settings` directly rather
    than relying on this accessor.
    """

    # Required fields are populated from the environment by pydantic-settings,
    # not passed positionally — mypy can't see that, hence the ignore.
    return Settings()  # type: ignore[call-arg]
