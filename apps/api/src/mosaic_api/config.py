from enum import StrEnum
from functools import lru_cache
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AnyHttpUrl, Field, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    AZURE = "azure"


class AuthMode(StrEnum):
    ENTRA = "entra"
    LOCAL = "local"


class RepositoryBackend(StrEnum):
    COSMOS = "cosmos"
    MEMORY = "memory"


class UsageSourceMode(StrEnum):
    """Where usage figures come from.

    ``auto`` reads gateway telemetry rollups in Azure and simulates usage from the caller's real
    grants in local and test environments. ``simulated`` is refused in Azure, so a deployment can
    never show invented figures as real ones.
    """

    AUTO = "auto"
    ROLLUPS = "rollups"
    SIMULATED = "simulated"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MOSAIC_",
        env_file=".env",
        extra="ignore",
        case_sensitive=False,
    )

    environment: Environment = Environment.AZURE
    auth_mode: AuthMode = AuthMode.ENTRA
    repository_backend: RepositoryBackend = RepositoryBackend.COSMOS
    tenant_id: str
    api_client_id: str | None = None
    spa_client_id: str | None = None
    model_runtime_client_id: str | None = None
    model_client_id: str | None = None
    entra_issuer: AnyHttpUrl | None = None
    entra_discovery_url: AnyHttpUrl | None = None
    required_role: str = "Admin"
    portal_role: str = "User"
    local_roles: list[str] = Field(default_factory=lambda: ["Admin", "User"])
    cosmos_endpoint: AnyHttpUrl | None = None
    cosmos_database: str = "mosaic"
    cosmos_desired_state_container: str = "desired-state"
    cosmos_sync_operations_container: str = "sync-operations"
    cosmos_audit_events_container: str = "audit-events"
    cosmos_observed_state_container: str = "observed-state"
    cosmos_usage_rollups_container: str = "usage-rollups"
    usage_source: UsageSourceMode = UsageSourceMode.AUTO
    usage_rollup_enabled: bool = Field(
        default=True,
        description="Run the background job that copies gateway telemetry into usage rollups.",
    )
    usage_rollup_interval_seconds: int = Field(default=900, ge=60, le=86_400)
    usage_rollup_retention_days: int = Field(
        default=400,
        ge=62,
        le=3650,
        description=(
            "How long daily usage facts and summaries are kept. Monthly summaries stay. At least "
            "62 days, so each month's days are still there when it is folded for the last time."
        ),
    )
    usage_rollup_backfill_max_days: int = Field(default=90, ge=1, le=730)
    budgets_enabled: bool = Field(
        default=True,
        description=(
            "Run the background check that judges budgets, emails at thresholds, and blocks cost "
            "centers whose budgets block at 100%. It runs only where usage comes from rollups."
        ),
    )
    budget_interval_seconds: int = Field(default=900, ge=60, le=86_400)
    budget_fast_interval_seconds: int = Field(
        default=300,
        ge=60,
        le=3_600,
        description=(
            "How often a budget that has spent 90% or more of its amount is checked, while a "
            "threshold or a block is still to come."
        ),
    )
    notifications_enabled: bool = Field(
        default=True,
        description=(
            "Run durable notification processing. External channels still require tenant "
            "configuration and recipient opt-in."
        ),
    )
    notification_interval_seconds: int = Field(default=30, ge=10, le=3600)
    approval_evaluator_enabled: bool = Field(
        default=True,
        description="Evaluate explicitly enabled approval policies; never applies gateway plans.",
    )
    approval_interval_seconds: int = Field(default=60, ge=10, le=3600)
    bedrock_key_worker_enabled: bool = Field(
        default=True,
        description=(
            "Run the background worker that renews the Bedrock API keys an administrator turned "
            "that on for, and follows those keys. It reads no other key."
        ),
    )
    aws_federation_audience: str = Field(
        default="",
        description=(
            "The application ID URI MOSAIC asks Microsoft Entra for a token for when it signs in "
            "to an AWS role, to renew a Bedrock API key or read AWS's model list. Checked when "
            "it's used. Empty means that it doesn't sign in to one."
        ),
    )
    model_onboarding_enabled: bool = Field(
        default=True,
        description=(
            "Run the background worker that reads model catalogs and moves onboarding plans "
            "along. Watching and automatic deployment stay off until an administrator turns "
            "them on."
        ),
    )
    billing_refresh_enabled: bool = Field(
        default=True,
        description=(
            "Run the background worker that polls in-flight billing retrievals and executes "
            "opt-in monthly draft refreshes."
        ),
    )
    billing_refresh_interval_seconds: int = Field(default=300, ge=30, le=86_400)
    billing_federation_audience: str = Field(
        default="",
        description=(
            "The application ID URI MOSAIC asks Microsoft Entra for a token for when it signs in "
            "to AWS or Google without a stored key to read billing data. Checked when it's used. "
            "Empty means that it doesn't sign in that way."
        ),
    )
    scheduled_workers_always_on: bool = Field(
        default=False,
        description=(
            "The deployment keeps at least one API instance awake for scheduled work. "
            "Readiness reports the hosting prerequisite as unverified when false."
        ),
    )
    frontend_url: AnyHttpUrl | None = None
    portal_url: AnyHttpUrl | None = None
    teams_workflow_allowed_hosts: list[str] = Field(default_factory=list)
    teams_bot_auth_mode: Literal["disabled", "managedIdentity", "clientSecret"] = "disabled"
    teams_bot_app_id: str | None = None
    teams_bot_secret_reference: AnyHttpUrl | None = None
    log_analytics_endpoint: AnyHttpUrl = Field(
        default=AnyHttpUrl("https://api.loganalytics.azure.com"),
        description=(
            "Log Analytics query endpoint: https://api.loganalytics.azure.com for Azure "
            "Commercial and https://api.loganalytics.us for Azure Government."
        ),
    )
    cors_origins: list[str] = Field(default_factory=list)
    applicationinsights_connection_string: str | None = None
    managed_identity_principal_id: str | None = None
    apim_subscription_id: str | None = None
    apim_resource_group: str | None = None
    apim_service_name: str | None = None
    key_vault_resource_id: str | None = Field(
        default=None,
        description=(
            "The resource ID of the Key Vault deployed with MOSAIC. Lets MOSAIC check which "
            "gateways can read a key stored there without searching subscriptions for the vault."
        ),
    )
    key_vault_uri: AnyHttpUrl | None = Field(
        default=None,
        description=(
            "The URI of the Key Vault deployed with MOSAIC. MOSAIC keeps an API key an "
            "administrator gives it there, as a secret, and stores only the secret's identifier. "
            "Without it MOSAIC takes only the URI of a secret someone else stored."
        ),
    )
    management_key_vault_uri: AnyHttpUrl | None = Field(
        default=None,
        description=(
            "Separate commercial Key Vault for Azure management service-principal secrets. "
            "Only the MOSAIC API identity receives data access; never use the backend vault."
        ),
    )
    mcp_discovery_timeout_seconds: float = Field(default=20.0, gt=0, le=120)
    entra_group_claims: bool = Field(
        default=True,
        description=(
            "Records whether bootstrap configured groupMembershipClaims. Required for "
            "custom-center token access and Automatic resource modes; does not enable keys."
        ),
    )
    graph_endpoint: AnyHttpUrl = Field(
        default=AnyHttpUrl("https://graph.microsoft.com"),
        description="Microsoft Graph endpoint for public or sovereign clouds.",
    )
    mcp_allow_private_endpoints: bool = Field(
        default=False,
        description=(
            "Permit registering an MCP server on a loopback, link-local, or private address. Off "
            "by default: MOSAIC has no private network path to one, and refusing keeps a "
            "managed-identity token away from the instance metadata service. Intended for local "
            "development only."
        ),
    )
    log_level: str = "INFO"

    @field_validator("frontend_url", "portal_url")
    @classmethod
    def validate_notification_origin(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if value is not None and (
            value.username
            or value.password
            or value.query
            or value.fragment
            or value.path not in {None, "/"}
        ):
            raise ValueError(
                "Notification links require an application origin without credentials, "
                "a path, query or fragment"
            )
        return value

    @field_validator("model_runtime_client_id", "model_client_id", "teams_bot_app_id")
    @classmethod
    def validate_optional_client_id(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None or not value.strip():
            return None
        try:
            return str(UUID(value.strip()))
        except ValueError as exc:
            setting = f"MOSAIC_{(info.field_name or '').upper()}"
            raise ValueError(f"{setting} must be a valid GUID") from exc

    @field_validator("teams_workflow_allowed_hosts")
    @classmethod
    def validate_teams_hosts(cls, hosts: list[str]) -> list[str]:
        normalized = []
        for host in hosts:
            candidate = host.strip().lower()
            if (
                not candidate
                or "*" in candidate
                or ":" in candidate
                or "/" in candidate
                or "\\" in candidate
                or "@" in candidate
                or candidate.endswith(".")
                or not any(
                    candidate.endswith(suffix)
                    for suffix in (
                        ".logic.azure.com",
                        ".api.powerplatform.com",
                    )
                )
            ):
                raise ValueError(
                    "MOSAIC_TEAMS_WORKFLOW_ALLOWED_HOSTS needs exact supported Microsoft "
                    "Workflows hostnames, without URLs or wildcards"
                )
            if candidate not in normalized:
                normalized.append(candidate)
        return normalized

    @field_validator("teams_bot_secret_reference", mode="before")
    @classmethod
    def empty_bot_secret_reference(cls, value: object) -> object:
        return None if value == "" else value

    @model_validator(mode="after")
    def validate_fail_closed_modes(self) -> "Settings":
        if self.teams_bot_auth_mode != "disabled" and not self.teams_bot_app_id:
            raise ValueError("MOSAIC_TEAMS_BOT_APP_ID is required for bot authentication")
        if self.teams_bot_auth_mode == "clientSecret" and not self.teams_bot_secret_reference:
            raise ValueError("MOSAIC_TEAMS_BOT_SECRET_REFERENCE is required for clientSecret")
        if self.teams_bot_secret_reference is not None:
            secret = self.teams_bot_secret_reference
            if (
                secret.scheme != "https"
                or not secret.host
                or not secret.host.endswith((".vault.azure.net", ".vault.usgovcloudapi.net"))
                or not secret.path
                or not secret.path.startswith("/secrets/")
                or secret.username
                or secret.password
                or secret.query
                or secret.fragment
            ):
                raise ValueError(
                    "MOSAIC_TEAMS_BOT_SECRET_REFERENCE must be a Key Vault HTTPS secret URI"
                )
        if self.management_key_vault_uri is not None:
            management = self.management_key_vault_uri
            if (
                management.scheme != "https"
                or not management.host
                or not management.host.endswith(".vault.azure.net")
                or management.username
                or management.password
                or management.port not in {None, 443}
                or management.path not in {None, "", "/"}
                or management.query
                or management.fragment
            ):
                raise ValueError("MOSAIC_MANAGEMENT_KEY_VAULT_URI must name a commercial Key Vault")
            if self.key_vault_uri and management.host == self.key_vault_uri.host:
                raise ValueError(
                    "The management credentials vault must differ from the backend vault"
                )
        if self.environment is Environment.AZURE:
            if self.auth_mode is not AuthMode.ENTRA:
                raise ValueError("Azure deployments must use Entra authentication")
            if self.repository_backend is not RepositoryBackend.COSMOS:
                raise ValueError("Azure deployments must use Cosmos persistence")
            if str(self.graph_endpoint).casefold().startswith("https://") is False:
                raise ValueError("MOSAIC_GRAPH_ENDPOINT must use https in Azure")
            if self.mcp_allow_private_endpoints:
                raise ValueError(
                    "Private MCP endpoints are a local development affordance and must not be "
                    "enabled in Azure"
                )
            if self.usage_source is UsageSourceMode.SIMULATED:
                raise ValueError(
                    "Simulated usage is a local development affordance and must not be enabled "
                    "in Azure"
                )
            if not str(self.log_analytics_endpoint).casefold().startswith("https://"):
                raise ValueError("MOSAIC_LOG_ANALYTICS_ENDPOINT must use https in Azure")
            for name, url in (("FRONTEND_URL", self.frontend_url), ("PORTAL_URL", self.portal_url)):
                if url is not None and url.scheme != "https":
                    raise ValueError(f"MOSAIC_{name} must use https in Azure")
        if self.auth_mode is AuthMode.LOCAL and self.environment not in {
            Environment.LOCAL,
            Environment.TEST,
        }:
            raise ValueError("Local authentication is only valid in local or test environments")
        if self.repository_backend is RepositoryBackend.MEMORY and self.environment not in {
            Environment.LOCAL,
            Environment.TEST,
        }:
            raise ValueError("In-memory persistence is only valid in local or test environments")
        if self.auth_mode is AuthMode.ENTRA and not self.api_client_id:
            raise ValueError("MOSAIC_API_CLIENT_ID is required for Entra authentication")
        control_plane_audience: str | None = None
        if self.api_client_id:
            try:
                control_plane_audience = str(UUID(self.api_client_id.strip()))
            except ValueError:
                control_plane_audience = self.api_client_id
        if self.model_runtime_client_id and self.model_runtime_client_id == control_plane_audience:
            raise ValueError(
                "MOSAIC_MODEL_RUNTIME_CLIENT_ID must be different from MOSAIC_API_CLIENT_ID"
            )
        if self.model_client_id and self.model_client_id == control_plane_audience:
            raise ValueError("MOSAIC_MODEL_CLIENT_ID must be different from MOSAIC_API_CLIENT_ID")
        if self.model_client_id and self.model_client_id == self.model_runtime_client_id:
            raise ValueError(
                "MOSAIC_MODEL_CLIENT_ID must be different from MOSAIC_MODEL_RUNTIME_CLIENT_ID"
            )
        if self.repository_backend is RepositoryBackend.COSMOS and not self.cosmos_endpoint:
            raise ValueError("MOSAIC_COSMOS_ENDPOINT is required for Cosmos persistence")
        if not self.required_role.strip() or not self.portal_role.strip():
            raise ValueError("Administrator and portal app role names cannot be empty")
        if self.required_role.strip() == self.portal_role.strip():
            # Collapsing the two names would make require_admin pass for every portal user, so
            # an entire end-user population would silently hold the administrator surface.
            raise ValueError(
                "The administrator and portal app roles must be different; "
                f"both are set to {self.required_role.strip()!r}"
            )
        return self

    @property
    def uses_usage_rollups(self) -> bool:
        if self.usage_source is UsageSourceMode.AUTO:
            return self.environment is Environment.AZURE
        return self.usage_source is UsageSourceMode.ROLLUPS

    @property
    def issuer(self) -> str:
        return str(self.entra_issuer or f"https://login.microsoftonline.com/{self.tenant_id}/v2.0")

    @property
    def discovery_url(self) -> str:
        return str(
            self.entra_discovery_url
            or f"https://login.microsoftonline.com/{self.tenant_id}/v2.0/"
            ".well-known/openid-configuration"
        )

    @property
    def apim_bootstrap_resource_id(self) -> str | None:
        """The APIM deployed alongside MOSAIC, offered as an onboarding suggestion.

        These settings are a hint for the onboarding experience, not runtime configuration. Gateways
        MOSAIC manages are registered records in Cosmos, not environment variables.
        """

        if not (self.apim_subscription_id and self.apim_resource_group and self.apim_service_name):
            return None
        return (
            f"/subscriptions/{self.apim_subscription_id}"
            f"/resourceGroups/{self.apim_resource_group}"
            f"/providers/Microsoft.ApiManagement/service/{self.apim_service_name}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


TenantId = Annotated[str, Field(min_length=1, max_length=128)]
