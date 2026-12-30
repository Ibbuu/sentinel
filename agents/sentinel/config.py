"""Environment-variable configuration for Project Sentinel (Phase 1).

All runtime configuration is read from the environment via
``pydantic-settings``. Application settings use the ``SENTINEL_`` prefix
(e.g. ``SENTINEL_DATABASE_URL``); ``ANTHROPIC_API_KEY`` is read unprefixed
so it matches the convention every other tool in this repo already uses.

Production tracing uses explicit Sentinel settings and exports only bounded
run metadata to a customer-managed LangSmith endpoint.
"""

from decimal import Decimal
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from sentinel.tenancy import DEFAULT_TENANT_ID


class LLMModelPrice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_per_million: Decimal = Field(ge=0, le=10**9, allow_inf_nan=False)
    output_per_million: Decimal = Field(ge=0, le=10**9, allow_inf_nan=False)
    cache_read_per_million: Decimal | None = Field(
        default=None, ge=0, le=10**9, allow_inf_nan=False
    )
    cache_creation_per_million: Decimal | None = Field(
        default=None, ge=0, le=10**9, allow_inf_nan=False
    )

    @model_validator(mode="after")
    def validate_precision(self) -> "LLMModelPrice":
        for value in (
            self.input_per_million,
            self.output_per_million,
            self.cache_read_per_million,
            self.cache_creation_per_million,
        ):
            if value is not None:
                exponent = value.as_tuple().exponent
                if isinstance(exponent, int) and exponent < -12:
                    raise ValueError("LLM model prices allow at most 12 decimal places")
        return self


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

    # --- P2 application-runtime evidence -----------------------------------
    runtime_evidence_url: str | None = None

    @field_validator("runtime_evidence_url")
    @classmethod
    def validate_runtime_evidence_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlsplit(value)
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("invalid runtime evidence port") from exc
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or port is not None
            and not 1 <= port <= 65535
        ):
            raise ValueError("runtime evidence URL must be HTTP(S) without credentials or query")
        return value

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
    llm_node_models: dict[Literal["planner", "kubernetes", "risk", "critic", "rca"], str] = Field(
        default_factory=dict
    )
    llm_model_prices: dict[str, LLMModelPrice] = Field(default_factory=dict)
    llm_provider_prompt_caching: bool = False

    @field_validator("llm_node_models")
    @classmethod
    def validate_node_model_names(
        cls,
        models: dict[Literal["planner", "kubernetes", "risk", "critic", "rca"], str],
    ) -> dict[Literal["planner", "kubernetes", "risk", "critic", "rca"], str]:
        if any(not value or value != value.strip() for value in models.values()):
            raise ValueError("model names must be nonempty without surrounding whitespace")
        return models

    llm_rate_limit_enabled: bool = False
    llm_requests_per_minute: int | None = Field(default=None, gt=0, le=1_000_000)
    llm_max_concurrent: int | None = Field(default=None, gt=0, le=10_000)
    llm_rate_wait_seconds: float | None = Field(default=None, gt=0, le=900, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_llm_rate_limit(self) -> "Settings":
        values = (
            self.llm_requests_per_minute,
            self.llm_max_concurrent,
            self.llm_rate_wait_seconds,
        )
        if self.llm_rate_limit_enabled and any(value is None for value in values):
            raise ValueError("LLM rate limit requires all limits and a maximum wait")
        if not self.llm_rate_limit_enabled and any(value is not None for value in values):
            raise ValueError("LLM rate limit values require llm_rate_limit_enabled")
        return self

    # Opt-in, warn-only estimates. Prices are USD per million tokens.
    llm_budget_enabled: bool = False
    llm_monthly_token_limit: int | None = Field(default=None, gt=0, le=2**63 - 1)
    llm_monthly_usd_limit: Decimal | None = Field(
        default=None, gt=0, le=10**12, allow_inf_nan=False
    )
    llm_warning_fraction: Decimal | None = Field(default=None, gt=0, le=1, allow_inf_nan=False)
    llm_input_price: Decimal | None = Field(default=None, ge=0, le=10**9, allow_inf_nan=False)
    llm_output_price: Decimal | None = Field(default=None, ge=0, le=10**9, allow_inf_nan=False)
    llm_cache_read_price: Decimal | None = Field(default=None, ge=0, le=10**9, allow_inf_nan=False)
    llm_cache_creation_price: Decimal | None = Field(
        default=None, ge=0, le=10**9, allow_inf_nan=False
    )

    @model_validator(mode="after")
    def validate_llm_budget(self) -> "Settings":
        required = (
            self.llm_monthly_token_limit,
            self.llm_monthly_usd_limit,
            self.llm_warning_fraction,
            self.llm_input_price,
            self.llm_output_price,
        )
        optional = (self.llm_cache_read_price, self.llm_cache_creation_price)
        if self.llm_budget_enabled and any(value is None for value in required):
            raise ValueError("LLM budget requires limits, warning fraction, and model prices")
        if not self.llm_budget_enabled and any(
            value is not None for value in (*required, *optional)
        ):
            raise ValueError("LLM budget values require llm_budget_enabled")
        if self.llm_budget_enabled:
            default_model = (
                self.openai_model if self.llm_provider == "openai" else self.anthropic_model
            )
            if default_model in self.llm_model_prices:
                raise ValueError("use the default LLM price fields for the default model")
            missing = (
                set(self.llm_node_models.values()) - {default_model} - self.llm_model_prices.keys()
            )
            if missing:
                raise ValueError("LLM budget requires prices for every selected model")
        for value in (self.llm_input_price, self.llm_output_price, *optional):
            if value is not None:
                exponent = value.as_tuple().exponent
                if isinstance(exponent, int) and exponent < -12:
                    raise ValueError("LLM model prices allow at most 12 decimal places")
        return self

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

    # --- Audit integrity ---------------------------------------------------
    audit_enabled: bool = False
    audit_collector_url: str | None = None
    audit_collector_token: SecretStr | None = Field(default=None, min_length=32)
    audit_stream_id: UUID | None = None

    @field_validator("audit_collector_url")
    @classmethod
    def validate_audit_collector_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlsplit(value)
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("invalid audit collector port") from exc
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or port is not None
            and not 1 <= port <= 65535
        ):
            raise ValueError("audit collector URL must be HTTPS without credentials or query")
        return value

    @model_validator(mode="after")
    def validate_audit_configuration(self) -> "Settings":
        audit_values = (
            self.audit_collector_url,
            self.audit_collector_token,
            self.audit_stream_id,
        )
        if self.audit_enabled and any(value is None for value in audit_values):
            raise ValueError(
                "audit requires collector URL, collector token, and pre-enrolled stream ID"
            )
        if not self.audit_enabled and any(value is not None for value in audit_values):
            raise ValueError("audit configuration requires audit_enabled")
        return self

    # --- Logging ------------------------------------------------------------
    log_level: str = "INFO"
    metrics_bearer_token: SecretStr | None = Field(default=None, min_length=32)

    # --- Opt-in metadata-only tracing --------------------------------------
    tracing_endpoint: str | None = None
    tracing_api_key: SecretStr | None = Field(default=None, min_length=1)
    tracing_project: str | None = Field(default=None, min_length=1)
    tracing_sampling_rate: float | None = Field(default=None, gt=0, le=1)

    @field_validator("tracing_endpoint")
    @classmethod
    def validate_tracing_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlsplit(value)
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("tracing endpoint has an invalid port") from exc
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or "?" in value
            or "#" in value
            or (port is not None and port == 0)
            or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value)
            or "\\" in value
        ):
            raise ValueError("tracing endpoint must be an HTTPS URL without credentials or query")
        return value.rstrip("/")

    @model_validator(mode="after")
    def validate_tracing_settings(self) -> "Settings":
        values = (
            self.tracing_endpoint,
            self.tracing_api_key,
            self.tracing_project,
            self.tracing_sampling_rate,
        )
        if any(value is not None for value in values) and any(value is None for value in values):
            raise ValueError("all tracing settings must be configured together")
        if (
            self.tracing_project is not None
            and self.tracing_project != self.tracing_project.strip()
        ):
            raise ValueError("tracing project must not have surrounding whitespace")
        if self.tracing_api_key is not None and not self.tracing_api_key.get_secret_value().strip():
            raise ValueError("tracing API key must not be blank")
        return self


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
