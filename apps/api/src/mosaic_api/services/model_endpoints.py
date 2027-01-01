"""Model endpoint registration, access verification, and model discovery.

Read-only against Azure AI and API Management by construction, exactly like
:mod:`mosaic_api.services.gateways`. This service registers an endpoint, verifies MOSAIC's own
control-plane access, reports whether each registered gateway's managed identity can call it at
runtime, and mirrors the models it observes into Cosmos. Its one write to Azure is to MOSAIC's own
Key Vault, where it keeps an API key an administrator gave it (ADR 0021).
"""

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AsyncExitStack, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import count
from typing import Any
from urllib.parse import urlparse

import structlog
from pydantic import AnyHttpUrl, SecretStr

from mosaic_api.bedrock_key_lifecycle import RenewalInUse
from mosaic_api.clouds import (
    AzureCloud,
    AzureResourceContext,
    ConnectionValidator,
    azure_ai_cloud,
    cloud_profile,
    cloud_qualified_key,
    validate_resource_connection,
)
from mosaic_api.domain import (
    API_KEY_MAX_LENGTH,
    KEY_VAULT_GET_SECRET_DATA_ACTION,
    MAX_DECLARED_DEPLOYMENTS,
    READER_ROLE_ID,
    READER_ROLE_NAME,
    AccessEvaluation,
    AccessRemediation,
    AnthropicFederation,
    AuditEvent,
    AzureAiEndpointUrl,
    BedrockEndpointUrl,
    CognitiveServicesResourceId,
    CoveredGateway,
    CredentialReference,
    DeclaredDeployment,
    DeclaredDeploymentCreate,
    EndpointAccess,
    EndpointAuthMode,
    EndpointDetailEvidence,
    Gateway,
    GatewayRuntimeAccess,
    GatewaySyncStatus,
    KeyVaultSecretId,
    ManagementMode,
    ModelEndpoint,
    ModelEndpointCapabilities,
    ModelEndpointCreate,
    ModelEndpointStatus,
    ModelEndpointSuggestion,
    ModelEndpointSuggestionView,
    ModelEndpointSyncRun,
    ModelEndpointUpdate,
    ModelInventorySummary,
    ModelListSettings,
    ModelProvider,
    OpenAiSettings,
    PrivateHostApproval,
    Publication,
    RuntimeAccessEvaluation,
    SelfHostedModelCreate,
    SelfHostedModelSettings,
    SubscriptionScanIssue,
    SubscriptionScanStatus,
    SuggestionSource,
    account_kind_provider,
    api_key_rule,
    azure_ai_account_subdomain,
    deterministic_id,
    new_id,
    utc_now,
    validate_declarations,
)
from mosaic_api.endpoint_readiness import ENDPOINT_READINESS_RULES_REVISION
from mosaic_api.environments import EnvironmentCatalog, azure_environment_tag, suggest_environment
from mosaic_api.errors import (
    ChangeNotRecordedError,
    ConflictError,
    DomainError,
    NotFoundError,
    UpstreamAuthorizationError,
    UpstreamError,
    ValidationError,
)
from mosaic_api.integrations import anthropic_federation, openai_api, openai_federation
from mosaic_api.integrations.anthropic import (
    ADMIN_KEY_MESSAGE,
    ANTHROPIC_ENDPOINT_NOTES,
    ANTHROPIC_HOST,
    ANTHROPIC_LABEL,
    ANTHROPIC_ORIGIN,
    NO_DISCOVERY_MESSAGE,
    is_admin_key,
    stored_settings,
    updated_settings,
)
from mosaic_api.integrations.anthropic_key_check import ANTHROPIC_KEY_CHECK
from mosaic_api.integrations.aoai import (
    CognitiveServicesClient,
    ModelInventoryCollector,
    RuntimeAccessCheck,
    SubscriptionScanner,
    run_endpoint_preflight,
    verify_gateway_runtime_access,
)
from mosaic_api.integrations.aoai.backend_key_access import (
    KeyVaultLocator,
    VaultFacts,
    secret_reader_remediation,
    verify_gateway_key_access,
)
from mosaic_api.integrations.aoai.deployment_access import deployment_access
from mosaic_api.integrations.aoai.key_check import KeyCheckOutcome, KeyCheckResult
from mosaic_api.integrations.apim import classify_url
from mosaic_api.integrations.bedrock_govcloud import (
    KEY_CHECK_REASON,
    REPLACE_KEY_REASON,
    SecretPresence,
    checks_vault_cloud,
    government_endpoint_notes,
    government_key_access,
    government_provider_notes,
    key_holder,
    outside_azure,
    require_government_registration,
    require_vault_cloud,
)
from mosaic_api.integrations.covered_gateways import (
    SignInWords,
    no_key_to_replace,
    no_model_list,
    require_seen_identity,
)
from mosaic_api.integrations.generative_protocols import (
    admit_custom_chat_url,
    custom_base_url,
    publication_blockers,
    runtime_proofs,
)
from mosaic_api.integrations.key_vault import (
    MANAGED_BY,
    MANAGED_BY_TAG,
    MODEL_ENDPOINT_TAG,
    KeyStore,
    stored_key_name,
)
from mosaic_api.integrations.openai_key_check import OPENAI_KEY_CHECK
from mosaic_api.integrations.private_hosts import PrivateAddress, admit_private_chat_url
from mosaic_api.integrations.provider_key_check import ProviderKeyCheck, key_check_verdict
from mosaic_api.integrations.provider_list_source import GOVERNMENT_KEY_MESSAGE, ProviderKey
from mosaic_api.integrations.rbac import permits
from mosaic_api.model_deployments import deployment_lock_scope
from mosaic_api.model_pools import ModelPool
from mosaic_api.observed import (
    AiBackendKind,
    ObservedApi,
    ObservedAvailableModel,
    ObservedBackend,
    ObservedModelDeployment,
)
from mosaic_api.repositories import (
    EnvironmentRepository,
    GatewayRepository,
    ModelEndpointRepository,
)
from mosaic_api.services.anthropic_rules import (
    FREE_THE_RULE,
    NEEDS_A_RULE,
    BillingRuleUsers,
    Saving,
    refuse_billing_rule,
    rule_lease,
)
from mosaic_api.services.directory import Actor
from mosaic_api.services.environments import load_environment_catalog
from mosaic_api.services.model_access import (
    ENVIRONMENTS_SCOPE,
    LEASED_WRITE_SECONDS,
    endpoint_mutation_scope,
    environment_guard,
    keep_lease,
    model_list_scope,
    publication_lock,
    scope_lease,
)
from mosaic_api.services.self_hosted import refuse_gateway_address, refuse_while_a_record_waits

logger = structlog.get_logger()

EndpointClientFactory = Callable[[CognitiveServicesResourceId], CognitiveServicesClient]
ScannerFactory = Callable[[AzureResourceContext], SubscriptionScanner]
VaultLocatorFactory = Callable[[AzureResourceContext], KeyVaultLocator]
IdentityResolver = Callable[[], Awaitable[str | None]]
# Reads a Key Vault secret's value, for one request, with MOSAIC's identity.
SecretResolver = Callable[[str], Awaitable[str]]
# Checks an Azure AI resource accepts a key, with an unbilled read: (origin, key) -> result.
KeyProbe = Callable[[str, str], Awaitable[KeyCheckResult]]
SendProviderKey = Callable[[ProviderKeyCheck, str, str], Awaitable[KeyCheckResult]]
# Providers whose key is checked only when an administrator chooses Check key.
PROVIDER_KEY_CHECKS: dict[str, ProviderKeyCheck] = {
    ModelProvider.ANTHROPIC: ANTHROPIC_KEY_CHECK,
    ModelProvider.OPENAI: OPENAI_KEY_CHECK,
}

STALE_RUN_MESSAGE = "The API restarted while this sync was running; its result is unknown."

IDENTITY_PLACEHOLDER = "<mosaic-managed-identity-object-id>"
SUBSCRIPTION_PLACEHOLDER = "<subscription-id>"
UNEXPECTED_LIST_FAILURE = "The request failed unexpectedly; the API log has the details."
PARTIAL_SCAN_MESSAGE = (
    "MOSAIC can read only some resources in this subscription, so any Azure AI resources it "
    "cannot read are not suggested here. Endpoints can still be registered by resource ID."
)
# Another endpoint is no way out: it doesn't change this one, or move what's published from it.
_FREE_TO_CHANGE = (
    f"To change this endpoint's Anthropic settings, {FREE_THE_RULE}, then try again. If a model "
    "from this endpoint is published, unpublish it to cut all access to it at once."
)
_HOST_CONTEXT = AzureResourceContext()


def _validate_environment_key(catalog_keys: set[str], value: str) -> None:
    if value not in catalog_keys:
        raise ValidationError(
            f"Environment {value!r} is not defined in Settings → Environments.",
            details={"reason": "unknownEnvironment", "environment": value},
        )

# A subscription-wide account list returns only the accounts this action allows the caller to read,
# so holding it at the subscription itself is what makes that list complete.
_ACCOUNT_READ_ACTION = "Microsoft.CognitiveServices/accounts/read"

# The same shape the resource ID parsers accept. A candidate scope is interpolated into a command an
# operator will run, so anything else is left out rather than quoted into it.
_SUBSCRIPTION_ID_PATTERN = re.compile(r"[0-9a-fA-F-]{36}")

_PROVIDER_BY_HOST_SUFFIX: tuple[tuple[str, ModelProvider], ...] = (
    (".openai.azure.com", ModelProvider.AZURE_OPENAI),
    (".openai.azure.us", ModelProvider.AZURE_OPENAI),
    (".api.cognitive.microsoft.com", ModelProvider.AZURE_OPENAI),
    (".services.ai.azure.com", ModelProvider.AZURE_AI_FOUNDRY),
    (".cognitiveservices.azure.com", ModelProvider.AZURE_AI_FOUNDRY),
    (".cognitiveservices.azure.us", ModelProvider.AZURE_AI_FOUNDRY),
    (ANTHROPIC_HOST, ModelProvider.ANTHROPIC),
)


def provider_for(kind: str | None, endpoint: str | None) -> ModelProvider:
    """Classify an Azure AI resource, preferring its ARM ``kind`` over its hostname."""

    observed_provider = account_kind_provider(kind)
    if observed_provider is not None:
        return observed_provider
    host = (urlparse(endpoint or "").hostname or "").casefold()
    for suffix, provider in _PROVIDER_BY_HOST_SUFFIX:
        if host.endswith(suffix):
            return provider
    return ModelProvider.AZURE_AI_FOUNDRY


def _reader_at_subscription(
    subscription_id: str, principal_id: str | None, *, azure_cloud: AzureCloud = "commercial"
) -> AccessRemediation:
    """Reader for MOSAIC's identity at one subscription's scope, which is what the scan needs."""

    scope = f"/subscriptions/{subscription_id}"
    assignee = principal_id or IDENTITY_PLACEHOLDER
    command = (
        "az role assignment create"
        f' --assignee-object-id "{assignee}"'
        " --assignee-principal-type ServicePrincipal"
        f' --role "{READER_ROLE_NAME}"'
        f' --scope "{scope}"'
    )
    if azure_cloud == "government":
        command = f"az cloud set --name AzureUSGovernment && {command}"
    return AccessRemediation(
        role_name=READER_ROLE_NAME,
        role_definition_id=READER_ROLE_ID,
        scope=scope,
        principal_id=principal_id,
        command=command,
    )


def _list_failure_message(reason: str) -> str:
    """A :class:`DomainError` summary as a sentence. MOSAIC wrote it, so it is safe to return.

    Callers pass the error's ``summary`` rather than its message, because an upstream error's
    message can also say what Azure said, and a scan never returns Azure's text.
    """

    reason = reason.strip().rstrip(".")
    return f"{reason}." if reason else UNEXPECTED_LIST_FAILURE


def _registered_resource(endpoint: ModelEndpoint) -> CognitiveServicesResourceId | None:
    if not endpoint.azure_resource_id:
        return None
    try:
        return endpoint.arm_resource()
    except ValueError:
        return None


def _account_subdomains(endpoint: ModelEndpoint) -> set[str]:
    """The subdomains an endpoint's Azure AI resource answers on, as far as its record says.

    One resource answers on ``<subdomain>.openai.azure.com``, ``.cognitiveservices.azure.com``
    and ``.services.ai.azure.com``, so registrations are compared by subdomain, not by URL.
    """

    names = {azure_ai_account_subdomain(str(endpoint.endpoint))}
    if endpoint.provider != ModelProvider.OPENAI_COMPATIBLE and endpoint.account_name:
        names.add(endpoint.account_name.casefold())
    return {name for name in names if name}


def _subdomain_key(subdomain: str) -> str:
    """How a resource registered by URL is keyed beside resources registered by ID."""

    return f"subdomain:{subdomain}"


KEYED_ENDPOINT_NOTES: tuple[str, ...] = (
    "MOSAIC reaches this resource with an API key from Key Vault rather than its managed "
    "identity. It stores only the secret's identifier, reads the key only to check it, and never "
    "keeps it. API Management reads the key from Key Vault itself.",
    "An API key can't list a resource's deployments, so the ones to publish are declared.",
)

BEDROCK_ENDPOINT_NOTES: tuple[str, ...] = (
    "MOSAIC reaches AWS Bedrock with a Bedrock API key from Key Vault. It stores only the "
    "secret's identifier, and reads the key only to confirm it's there. API Management reads the "
    "key from Key Vault itself.",
    "MOSAIC sends the key to AWS only when an administrator chooses Check key, and to check each "
    "key it makes when automatic renewal is on. That counts tokens and runs no model.",
    "A Bedrock API key can't list models, so model IDs are declared. Model pools remain supported; "
    "standalone governed publication is limited to Sonnet 5 on Mantle in us-east-1.",
)


COMPATIBLE_ENDPOINT_NOTES: tuple[str, ...] = (
    "MOSAIC stores only the identifier of the Key Vault secret that holds this endpoint's key, and "
    "reads the key only to confirm it's there. API Management reads it from Key Vault itself.",
    "MOSAIC doesn't send the key to the provider to check it, so an authorized gateway request is "
    "what tells whether the provider accepts it.",
    "Models are declared by their exact ID. Declaring one doesn't prove it's available.",
)


def _admin_key_message(endpoint: ModelEndpoint, key: str) -> str | None:
    """Why a key can't be used at all, when it's one that manages the provider's organization."""

    if endpoint.is_anthropic_api() and is_admin_key(key):
        return ADMIN_KEY_MESSAGE
    if endpoint.is_openai_api() and openai_api.is_admin_key(key):
        return openai_api.ADMIN_KEY_MESSAGE
    return None


def _openai_region(endpoint: ModelEndpoint) -> str | None:
    """The region an OpenAI address is for, which prices can depend on. None anywhere else."""

    region = (
        openai_api.OPENAI_HOSTS.get(endpoint.endpoint.host or "")
        if endpoint.is_openai_api()
        else None
    )
    return region.name if region is not None else None


def _bedrock_notes(azure_cloud: AzureCloud, region: str | None) -> tuple[str, ...]:
    if azure_cloud == "government":
        return government_endpoint_notes(region)
    return BEDROCK_ENDPOINT_NOTES


PRIVATE_ENDPOINT_NOTES: tuple[str, ...] = (
    "MOSAIC can't reach this server, because it's on your network. A proof run on the self-hosted "
    "gateway is what shows it works.",
    "Models are declared by their exact ID. Declaring one doesn't prove it's available.",
)


@dataclass(frozen=True)
class _KeyedTarget:
    """Where an endpoint registered with an API key points, whichever provider serves it."""

    host: str
    origin: str
    default_name: str
    # The stem of the secret name MOSAIC keeps a pasted key under.
    key_name: str
    account_name: str | None = None
    project_name: str | None = None
    location: str | None = None
    notes: tuple[str, ...] = KEYED_ENDPOINT_NOTES
    # Seeds the credential reference's ID beside the origin. A Bedrock host can also be registered
    # as an OpenAI-compatible endpoint, whose credential is seeded by its URL alone.
    credential_seed: tuple[str, ...] = ()


def _approval_details(private: SelfHostedModelSettings | None) -> dict[str, Any] | None:
    """What the audit log says about an approved private address, and how it's protected."""

    if private is None:
        return None
    return {
        "approvedAddress": private.approval.address,
        "gatewayId": private.gateway_id,
        "selfHostedGateway": private.runtime_name,
        "protection": private.protection,
        "clientCertificateId": private.client_certificate_id,
    }


def _external_url(endpoint: ModelEndpoint) -> str:
    """An endpoint's address in the form :meth:`_register_external` compares and stores."""

    url = str(endpoint.endpoint).rstrip("/")
    if endpoint.provider != ModelProvider.OPENAI_COMPATIBLE or endpoint.self_hosted is not None:
        return url
    try:
        return custom_base_url(url)
    except ValueError:
        # A record from before the address rules, which no admitted address can match.
        return url


def _overlap_message(
    requested: CognitiveServicesResourceId, existing: CognitiveServicesResourceId, name: str
) -> str:
    """Why a resource on an account another registration already covers is refused."""

    twice = "so registering both would list every deployment twice."
    if requested.project_name is None:
        return (
            f"MOSAIC already lists this resource's models through {name}, a Foundry project on "
            f"it. A Foundry project's models are deployed on its parent resource, {twice}"
        )
    if existing.project_name is None:
        return (
            f"MOSAIC already lists this project's models through {name}, its parent resource. "
            f"A Foundry project's models are deployed on its parent resource, {twice}"
        )
    return (
        f"MOSAIC already lists this project's models through {name}, another project on the "
        f"same resource. Foundry projects share their parent resource's deployments, {twice}"
    )


@dataclass(frozen=True)
class _SubscriptionScan:
    status: SubscriptionScanStatus
    scanned: int = 0
    issues: list[SubscriptionScanIssue] = field(default_factory=list)
    partial: list[SubscriptionScanIssue] = field(default_factory=list)
    message: str | None = None
    remediation: list[AccessRemediation] = field(default_factory=list)


class ModelEndpointService:
    def __init__(
        self,
        repository: ModelEndpointRepository,
        *,
        gateway_repository: GatewayRepository,
        client_factory: EndpointClientFactory,
        scanner: SubscriptionScanner | None = None,
        principal_id: str | None = None,
        identity_resolver: IdentityResolver | None = None,
        bootstrap_subscription_id: str | None = None,
        environment_repository: EnvironmentRepository | None = None,
        secret_resolver: SecretResolver | None = None,
        key_probe: KeyProbe | None = None,
        provider_key_probe: SendProviderKey | None = None,
        vault_locator: KeyVaultLocator | None = None,
        vault_locator_factory: VaultLocatorFactory | None = None,
        key_store: KeyStore | None = None,
        connection_validator: ConnectionValidator | None = None,
        scanner_factory: ScannerFactory | None = None,
        billing_rule_users: BillingRuleUsers | None = None,
    ) -> None:
        self._repository = repository
        self._gateways = gateway_repository
        self._client_factory = client_factory
        self._connection_validator = connection_validator
        self._scanner = scanner
        self._scanner_factory = scanner_factory
        self._principal_id = principal_id
        self._identity_resolver = identity_resolver
        self._identity_resolved = principal_id is not None
        self._bootstrap_subscription_id = bootstrap_subscription_id
        # None only in tests that don't exercise environments; the built-in seeds apply then.
        self._environments = environment_repository
        # None only where key-authenticated endpoints aren't exercised; their checks then say
        # MOSAIC couldn't evaluate them rather than guessing.
        self._secret_resolver = secret_resolver
        self._key_probe = key_probe
        self._provider_key_probe = provider_key_probe
        self._vault_locator = vault_locator
        # Finds a vault through an endpoint's own Azure connection, as Azure Government needs.
        self._vault_locator_factory = vault_locator_factory
        # Names the billing connection that signs in to Anthropic with a rule, if one does.
        self._billing_rule_users = billing_rule_users
        # None where this deployment has no Key Vault of its own: an administrator then gives the
        # URI of a secret they stored, and MOSAIC refuses to take a key.
        self._key_store = key_store
        self._active: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    async def aclose(self) -> None:
        """Cancel and drain background work before the clients it uses are closed."""

        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._active.clear()

    async def _resolve_principal_id(self) -> str | None:
        if self._identity_resolved or self._identity_resolver is None:
            return self._principal_id
        self._identity_resolved = True
        try:
            self._principal_id = await self._identity_resolver()
        except Exception:
            logger.warning("endpoint_identity_lookup_failed")
            self._principal_id = None
        return self._principal_id

    @staticmethod
    def _audit(
        actor: Actor, action: str, resource_id: str, details: dict[str, Any] | None = None
    ) -> AuditEvent:
        return AuditEvent(
            id=new_id("audit"),
            tenant_id=actor.tenant_id,
            action=action,
            resource_type="modelEndpoint",
            resource_id=resource_id,
            actor_object_id=actor.object_id,
            details=details or {},
        )

    async def list_endpoints(self, actor: Actor) -> list[ModelEndpoint]:
        return [
            self._current(endpoint)
            for endpoint in await self._repository.list_endpoints(actor.tenant_id)
        ]

    async def get_endpoint(self, actor: Actor, endpoint_id: str) -> ModelEndpoint:
        endpoint = await self._repository.get_endpoint(actor.tenant_id, endpoint_id)
        if not endpoint:
            raise NotFoundError("Model endpoint was not found", details={"id": endpoint_id})
        return self._current(endpoint)

    async def register(self, actor: Actor, request: ModelEndpointCreate) -> ModelEndpoint:
        if request.azure_connection_id is not None or request.azure_cloud != "commercial":
            async with scope_lease(self._gateways, actor.tenant_id, "azure-connections"):
                return await self._register(actor, request)
        return await self._register(actor, request)

    async def _register(self, actor: Actor, request: ModelEndpointCreate) -> ModelEndpoint:
        if request.self_hosted is not None:
            return await self._register_self_hosted(actor, request, request.self_hosted)
        external = request.provider == ModelProvider.GOOGLE_VERTEX or request.compatible_chat
        if external and request.azure_cloud == "commercial":
            return await self._register_external(actor, request)
        # Nothing of an endpoint reached without a key is in Azure, so there's no Azure connection
        # to check, in Azure Government either.
        if request.anthropic is not None and request.anthropic.federation is not None:
            return await self._register_keyless_anthropic(
                actor, request, request.anthropic.federation
            )
        if request.open_ai is not None:
            return await self._register_keyless_openai(actor, request, request.open_ai)
        await validate_resource_connection(
            self._connection_validator, actor.tenant_id,
            request.azure_connection_id, request.azure_cloud,
        )
        if request.endpoint is not None:
            detected_cloud = azure_ai_cloud(str(request.endpoint))
            if detected_cloud is not None and detected_cloud != request.azure_cloud:
                raise ValidationError("The endpoint hostname belongs to a different Azure cloud.")
        if request.azure_cloud == "government" and not request.azure_resource_id:
            require_government_registration(request)
        if external:
            return await self._register_external(actor, request)
        if request.azure_resource_id:
            return await self._register_azure(actor, request)
        if request.provider == ModelProvider.AWS_BEDROCK:
            return await self._register_bedrock(actor, request)
        if request.provider == ModelProvider.ANTHROPIC:
            return await self._register_anthropic(actor, request)
        if request.provider == ModelProvider.OPENAI:
            return await self._register_openai(actor, request)
        if request.provider != ModelProvider.OPENAI_COMPATIBLE:
            return await self._register_keyed(actor, request)
        return await self._register_compatible(actor, request)

    async def _register_self_hosted(
        self, actor: Actor, request: ModelEndpointCreate, requested: SelfHostedModelCreate
    ) -> ModelEndpoint:
        """Record an administrator's approval of one private address for one self-hosted gateway.

        The approval is part of registering, so there is never an endpoint nobody approved. It's
        saved under the gateway's lock, which forgetting the gateway takes too.
        """

        runtime = await self._gateways.get_self_hosted_gateway(
            actor.tenant_id, requested.runtime_id
        )
        if runtime is None:
            raise NotFoundError(
                "The self-hosted gateway was not found", details={"id": requested.runtime_id}
            )
        return await self._register_external(
            actor, request, requested, gateway_id=runtime.parent_gateway_id
        )

    async def _approve_private_host(
        self,
        actor: Actor,
        request: ModelEndpointCreate,
        requested: SelfHostedModelCreate,
        address: PrivateAddress,
    ) -> SelfHostedModelSettings:
        runtime = await self._gateways.get_self_hosted_gateway(
            actor.tenant_id, requested.runtime_id
        )
        gateway = (
            await self._gateways.get_gateway(actor.tenant_id, runtime.parent_gateway_id)
            if runtime is not None else None
        )
        if runtime is None or gateway is None:
            raise NotFoundError(
                "The self-hosted gateway was not found", details={"id": requested.runtime_id}
            )
        if gateway.environment != request.environment:
            raise ValidationError(
                f"{runtime.gateway_name} isn't in that environment. A model server is registered "
                "in the same environment as the gateway that calls it.",
                details={"reason": "externalEnvironmentMismatch"},
            )
        if azure_ai_cloud(address.base_url) is not None:
            raise ValidationError(
                "This is an Azure AI address, not a server you run. Register it as an Azure "
                "endpoint."
            )
        await refuse_gateway_address(self._gateways, actor.tenant_id, address)
        return SelfHostedModelSettings(
            gateway_id=gateway.id,
            runtime_id=runtime.id,
            runtime_name=runtime.gateway_name,
            server=requested.server,
            protection=requested.protection,
            client_certificate_id=requested.client_certificate_id,
            approval=PrivateHostApproval(
                runtime_id=runtime.id,
                address=address.authority,
                approved_by=actor.object_id,
            ),
        )

    async def _register_external(
        self,
        actor: Actor,
        request: ModelEndpointCreate,
        requested: SelfHostedModelCreate | None = None,
        *,
        gateway_id: str | None = None,
    ) -> ModelEndpoint:
        """Store declarations and references only; no key reads, probes or gateway changes.

        ``requested`` and ``gateway_id`` are for a self-hosted server: what it was registered with,
        and the gateway service whose lock its approval needs.
        """
        assert request.endpoint is not None
        assert request.provider is not None
        assert request.environment is not None
        address = (
            admit_private_chat_url(str(request.endpoint)) if requested is not None else None
        )
        url = (
            address.base_url
            if address is not None
            else custom_base_url(str(request.endpoint))
            if request.compatible_chat else str(request.endpoint).rstrip("/")
        )
        project = request.vertex.project_id if request.vertex else ""
        # Each Azure cloud's gateways need the key in a vault of their own, so each registers it.
        identity = cloud_qualified_key(
            f"{request.provider}:{url}:{project}:{request.environment}", request.azure_cloud
        )
        if requested is not None:
            # One server can be approved for several gateways, each on its own.
            identity = f"selfHosted:{requested.runtime_id}:{identity}"
        endpoint_id = deterministic_id("endpoint", actor.tenant_id, identity)
        credential_id = deterministic_id("credential", actor.tenant_id, identity)
        if requested is not None:
            # A reference outlives its endpoint. Changing an approved address or gateway means
            # registering the server again, which mustn't find the last registration's in its way.
            credential_id = new_id("credential")
        async with environment_guard(
            self._gateways, actor.tenant_id, gateway_ids=[gateway_id] if gateway_id else []
        ):
            private = (
                await self._approve_private_host(actor, request, requested, address)
                if requested is not None and address is not None else None
            )
            catalog = await load_environment_catalog(self._environments, actor.tenant_id)
            _validate_environment_key(
                {environment.key for environment in catalog.environments}, request.environment
            )
            for existing in await self._repository.list_endpoints(actor.tenant_id):
                if (
                    _external_url(existing) == url
                    and existing.azure_cloud == request.azure_cloud
                    and existing.environment == request.environment
                    and (
                        existing.vertex.project_id if existing.vertex else ""
                    ) == project
                    and (
                        existing.self_hosted.runtime_id if existing.self_hosted else None
                    ) == (private.runtime_id if private else None)
                ):
                    raise ConflictError(
                        "This endpoint URL is already registered in this exact environment",
                        details={"id": existing.id, "name": existing.name},
                    )
            existing_identity = await self._repository.get_endpoint(actor.tenant_id, endpoint_id)
            if existing_identity is not None:
                raise ConflictError(
                    "This registration identity is already in use. Update the existing endpoint "
                    "rather than replacing its environment-scoped identity.",
                    details={"id": existing_identity.id, "name": existing_identity.name},
                )
            if await self._repository.get_credential(actor.tenant_id, credential_id) is not None:
                raise ConflictError(
                    "This registration's credential identity already exists. Reconcile the "
                    "existing reference before registering this route again.",
                    details={"id": credential_id},
                )
            credential = (
                CredentialReference(
                    id=credential_id,
                    tenant_id=actor.tenant_id,
                    name=f"{request.name or request.provider} credential reference",
                    secret_uri=request.credential_secret_uri,
                )
                if request.credential_secret_uri is not None else None
            )
            endpoint = ModelEndpoint(
                id=endpoint_id,
                tenant_id=actor.tenant_id,
                name=(request.name or urlparse(url).hostname or url).strip(),
                provider=request.provider,
                endpoint=AnyHttpUrl(url),
                vertex=request.vertex,
                compatible_chat=request.compatible_chat,
                self_hosted=private,
                azure_cloud=request.azure_cloud,
                azure_connection_id=request.azure_connection_id,
                environment=request.environment,
                auth_mode=(
                    EndpointAuthMode.API_KEY if credential
                    else EndpointAuthMode.NONE if private is not None
                    else EndpointAuthMode.MANAGED_IDENTITY
                ),
                credential_reference_id=credential.id if credential else None,
                declared_deployments=[
                    DeclaredDeployment(
                        **item.model_dump(by_alias=False), declared_by=actor.object_id
                    ) for item in request.deployments or []
                ],
            )
            endpoint = self._external_registered(endpoint)
            return await self._save_keyed(
                actor, endpoint, credential, details=_approval_details(private)
            )

    @staticmethod
    def _external_blockers(endpoint: ModelEndpoint) -> tuple[str, ...]:
        if not endpoint.needs_gateway_proof():
            return ()
        return publication_blockers(
            endpoint.provider, endpoint.sign_in(), endpoint.backend_protection()
        )

    @classmethod
    def _unchecked_while_blocked(cls, endpoint: ModelEndpoint) -> bool:
        """Whether nothing is read or checked for this endpoint until its format is proven.

        A provider with a Check key of its own isn't held back: whether its key works is worth
        knowing before a gateway may use it. A self-hosted server with no key has nothing to read.
        """

        if endpoint.auth_mode == EndpointAuthMode.NONE:
            return True
        checks_key = endpoint.uses_backend_key() and endpoint.provider in PROVIDER_KEY_CHECKS
        return not checks_key and bool(cls._external_blockers(endpoint))

    @staticmethod
    def _unproven(endpoint: ModelEndpoint) -> list[str]:
        return [
            proof.label
            for proof in runtime_proofs(
                endpoint.provider, endpoint.backend_protection(), endpoint.sign_in()
            )
            if not proof.confirmed
        ]

    @classmethod
    def _external_registered(cls, endpoint: ModelEndpoint) -> ModelEndpoint:
        """An external endpoint nobody has checked: just registered, changed, or still blocked."""

        blockers = cls._external_blockers(endpoint)
        return endpoint.model_copy(update={
            "status": ModelEndpointStatus.PENDING,
            "access": EndpointAccess(
                # With nothing blocking it, an unchecked endpoint has no result to report.
                message=" ".join(blockers) or None,
                unproven_checks=cls._unproven(endpoint),
            ),
            "runtime_access": [],
            "capabilities": ModelEndpointCapabilities(location=_openai_region(endpoint), notes=[
                *(
                    government_provider_notes(endpoint)
                    if endpoint.azure_cloud == "government" and endpoint.uses_backend_key()
                    else PRIVATE_ENDPOINT_NOTES if endpoint.self_hosted is not None
                    else (
                        "MOSAIC saved these settings without reading a key or contacting the "
                        "provider.",
                    )
                ),
                *blockers,
            ]),
        })

    @staticmethod
    def _federated_readiness(endpoint: ModelEndpoint) -> ModelEndpoint:
        """What a check of a keyless endpoint can say: its settings are complete.

        Only the gateway's identity can sign in, so MOSAIC has nothing to try on its behalf.
        """

        message, notes = (
            (
                anthropic_federation.SETTINGS_COMPLETE_MESSAGE,
                anthropic_federation.KEYLESS_ENDPOINT_NOTES,
            )
            if endpoint.is_anthropic_api()
            else (
                openai_federation.SETTINGS_COMPLETE_MESSAGE,
                openai_federation.KEYLESS_ENDPOINT_NOTES,
            )
            if endpoint.is_openai_api()
            else (
                "The sign-in settings are complete. Only the gateway can sign in to Google, so an "
                "authorized call is what tells whether Google accepts it.",
                (
                    "The gateway signs in to Google with its own Azure identity. No Google key is "
                    "stored, and MOSAIC never calls Google.",
                ),
            )
        )
        return endpoint.model_copy(update={
            "status": ModelEndpointStatus.PENDING,
            "access": EndpointAccess(
                checked_at=utc_now(),
                rules_revision=ENDPOINT_READINESS_RULES_REVISION,
                message=message,
            ),
            "runtime_access": [],
            "capabilities": ModelEndpointCapabilities(
                location=_openai_region(endpoint), notes=list(notes)
            ),
            "updated_at": utc_now(),
        })

    def _current(self, endpoint: ModelEndpoint) -> ModelEndpoint:
        """The endpoint, with a saved readiness message this version no longer agrees with replaced.

        Whether an external format is proven ships with MOSAIC, so an upgrade changes it while the
        saved record still says what the earlier version did.
        """

        if endpoint.is_openai_api() and not endpoint.is_keyless_openai():
            return endpoint.model_copy(update={
                "access": endpoint.access.model_copy(
                    update={"unproven_checks": self._unproven(endpoint)}
                )
            })
        if not endpoint.needs_gateway_proof() or endpoint.access.checked_at is not None:
            return endpoint
        return self._external_registered(endpoint)

    async def _register_azure(
        self, actor: Actor, request: ModelEndpointCreate
    ) -> ModelEndpoint:
        assert request.azure_resource_id is not None
        resource = CognitiveServicesResourceId.parse(
            request.azure_resource_id, azure_cloud=request.azure_cloud,
            azure_connection_id=request.azure_connection_id,
        )
        existing = await self._repository.find_endpoint_by_resource_id(
            actor.tenant_id, resource.canonical, azure_cloud=resource.azure_cloud
        )
        if existing:
            raise ConflictError(
                "This Azure AI resource is already registered with MOSAIC",
                details={"id": existing.id, "name": existing.name},
            )
        covering = await self._covering_endpoint(actor.tenant_id, resource)
        if covering is not None:
            covering_resource, endpoint_covering = covering
            raise ConflictError(
                _overlap_message(resource, covering_resource, endpoint_covering.name),
                details={"id": endpoint_covering.id, "name": endpoint_covering.name},
            )

        endpoint = ModelEndpoint(
            id=deterministic_id("endpoint", actor.tenant_id, resource.dedupe_key),
            tenant_id=actor.tenant_id,
            name=(request.name or resource.project_name or resource.account_name).strip(),
            provider=request.provider or ModelProvider.AZURE_AI_FOUNDRY,
            # Replaced by the account's real endpoint during preflight. A resource-derived
            # placeholder keeps the record valid if preflight cannot read the account.
            endpoint=(
                f"https://{resource.account_name}."
                f"{cloud_profile(resource.azure_cloud).cognitive_audience.removeprefix('https://')}"
            ),
            detail_evidence=EndpointDetailEvidence(
                endpoint_source="resourceIdPlaceholder",
                provider_source="registrationHint" if request.provider else "default",
            ),
            azure_resource_id=resource.canonical,
            azure_cloud=resource.azure_cloud,
            azure_connection_id=resource.azure_connection_id,
            subscription_id=resource.subscription_id,
            resource_group=resource.resource_group,
            account_name=resource.account_name,
            project_name=resource.project_name,
            environment_label=request.environment_label,
            auth_mode=EndpointAuthMode.MANAGED_IDENTITY,
        )
        endpoint = await self._apply_preflight(endpoint)
        keyed = await self._keyed_registration_of(actor.tenant_id, endpoint)
        if keyed is not None:
            raise ConflictError(
                f"MOSAIC already reaches this resource with an API key, through {keyed.name}. "
                "If MOSAIC can now read the resource with its managed identity, unpublish and "
                "remove that registration first, then register the resource by its ID.",
                details={"id": keyed.id, "name": keyed.name},
            )
        if request.environment is not None:
            async with scope_lease(self._gateways, actor.tenant_id, ENVIRONMENTS_SCOPE):
                catalog = await load_environment_catalog(self._environments, actor.tenant_id)
                _validate_environment_key(
                    {environment.key for environment in catalog.environments},
                    request.environment,
                )
                endpoint = endpoint.model_copy(update={"environment": request.environment})
                return await self._repository.create_endpoint(
                    endpoint, self._audit(actor, "modelEndpoint.registered", endpoint.id)
                )
        return await self._repository.create_endpoint(
            endpoint, self._audit(actor, "modelEndpoint.registered", endpoint.id)
        )

    async def _covering_endpoint(
        self, tenant_id: str, resource: CognitiveServicesResourceId
    ) -> tuple[CognitiveServicesResourceId, ModelEndpoint] | None:
        """The registration that already lists this resource's deployments, if any.

        Deployments live on the account, so an account and every project on it all list the same
        models. Any registration therefore covers its whole account.
        """

        account = resource.account_scope.casefold()
        for endpoint in await self._repository.list_endpoints(tenant_id):
            if endpoint.azure_cloud != resource.azure_cloud:
                continue
            registered = _registered_resource(endpoint)
            if registered is not None and registered.account_scope.casefold() == account:
                return registered, endpoint
        return None

    async def _keyed_registration_of(
        self, tenant_id: str, endpoint: ModelEndpoint
    ) -> ModelEndpoint | None:
        """The API-key registration of the resource a resource-ID registration names, if any.

        A key registration knows its resource only by hostname, so the two are matched on the
        account's subdomain: the one in the endpoint ARM reported, and the account name, which is
        what that subdomain is unless someone chose another.
        """

        wanted = {
            name
            for name in (
                azure_ai_account_subdomain(str(endpoint.endpoint)),
                (endpoint.account_name or "").casefold(),
            )
            if name
        }
        for existing in await self._repository.list_endpoints(tenant_id):
            if (
                existing.azure_cloud == endpoint.azure_cloud
                and existing.uses_backend_key() and _account_subdomains(existing) & wanted
            ):
                return existing
        return None

    async def _refuse_registered_account(
        self, tenant_id: str, subdomain: str, *, azure_cloud: AzureCloud = "commercial"
    ) -> None:
        """Refuse a key registration of a resource another registration already reaches."""

        for existing in await self._repository.list_endpoints(tenant_id):
            if existing.azure_cloud != azure_cloud:
                continue
            if subdomain not in _account_subdomains(existing):
                continue
            if existing.uses_backend_key():
                message = (
                    f"This resource is already registered with an API key, as {existing.name}."
                )
            elif existing.provider == ModelProvider.OPENAI_COMPATIBLE:
                message = (
                    f"This resource's host is already registered as the OpenAI-compatible endpoint "
                    f"{existing.name}. Remove that registration first."
                )
            else:
                message = (
                    f"MOSAIC already reaches this resource with its managed identity, through "
                    f"{existing.name}, so it doesn't need an API key. Publish its deployments from "
                    "there."
                )
            raise ConflictError(message, details={"id": existing.id, "name": existing.name})

    async def _register_keyed(
        self, actor: Actor, request: ModelEndpointCreate
    ) -> ModelEndpoint:
        """Register an Azure resource MOSAIC reaches by URL and an API key held in Key Vault.

        Only the secret's versionless identifier is stored, so a rotated key is picked up by MOSAIC
        and by API Management alike. The key is read once, to check it, and never kept. A key the
        administrator gave MOSAIC itself is first written to MOSAIC's own Key Vault (ADR 0021),
        after every check that could refuse the registration, and deleted again if it fails.
        """

        assert request.endpoint is not None
        assert request.provider is not None
        url = AzureAiEndpointUrl.parse(str(request.endpoint))
        await self._refuse_registered_account(
            actor.tenant_id, url.subdomain, azure_cloud=request.azure_cloud
        )
        target = _KeyedTarget(
            host=url.host,
            origin=url.origin,
            default_name=url.project_name or url.subdomain,
            key_name=url.subdomain,
            account_name=url.subdomain,
            project_name=url.project_name,
        )
        endpoint_id = deterministic_id("endpoint", actor.tenant_id, "apikey", url.subdomain)
        return await self._register_with_key(actor, request, target, endpoint_id)

    async def _register_bedrock(
        self, actor: Actor, request: ModelEndpointCreate
    ) -> ModelEndpoint:
        """Register an AWS Bedrock host, reached with a Bedrock API key held in Key Vault.

        Every AWS account in a region shares the region's hosts, so a host is registered once for
        each Azure cloud, whose gateways need the key in a vault of their own (ADR 0041). MOSAIC
        doesn't send the key to AWS here: it confirms the key is in Key Vault, and the first request
        through a pool is what tells whether AWS accepts it (ADR 0024).
        """

        assert request.endpoint is not None
        url = BedrockEndpointUrl.parse(str(request.endpoint))
        cloud = request.azure_cloud
        if request.credential_secret_uri is not None:
            require_vault_cloud(
                KeyVaultSecretId.parse(str(request.credential_secret_uri)), cloud
            )
        for existing in await self._repository.list_endpoints(actor.tenant_id):
            if (
                existing.is_bedrock()
                and existing.azure_cloud == cloud
                and urlparse(str(existing.endpoint)).hostname == url.host
            ):
                raise ConflictError(
                    f"{url.host} is already registered, as {existing.name}. To use another "
                    "Bedrock API key, "
                    + (
                        "store it as a new version of that endpoint's Key Vault secret."
                        if cloud == "government"
                        else "replace that endpoint's key."
                    ),
                    details={"id": existing.id, "name": existing.name},
                )
        same_url = await self._repository.find_endpoint_by_url(
            actor.tenant_id, url.origin, azure_cloud=cloud
        )
        if same_url:
            raise ConflictError(
                "This endpoint URL is already registered with MOSAIC",
                details={"id": same_url.id, "name": same_url.name},
            )
        target = _KeyedTarget(
            host=url.host,
            origin=url.origin,
            default_name=url.host,
            key_name=url.slug,
            location=url.region,
            notes=_bedrock_notes(cloud, url.region),
            credential_seed=(cloud_qualified_key("bedrock", cloud),),
        )
        endpoint_id = deterministic_id(
            "endpoint", actor.tenant_id, "bedrock", cloud_qualified_key(url.host, cloud)
        )
        return await self._register_with_key(actor, request, target, endpoint_id)

    async def _register_anthropic(
        self, actor: Actor, request: ModelEndpointCreate
    ) -> ModelEndpoint:
        """Register the Anthropic API, reached with an Anthropic API key held in Key Vault.

        Every customer shares its one host, and a key belongs to one Anthropic workspace, so a
        workspace each for production and development is two endpoints, told apart by name.
        Registering never sends the key to Anthropic. Check key does, when an administrator
        chooses it.
        """

        endpoint_id = await self._id_for_name(
            actor, ModelProvider.ANTHROPIC, ANTHROPIC_LABEL, request.name or ANTHROPIC_LABEL
        )
        target = _KeyedTarget(
            host=ANTHROPIC_HOST,
            origin=ANTHROPIC_ORIGIN,
            default_name=ANTHROPIC_LABEL,
            key_name="anthropic",
            notes=ANTHROPIC_ENDPOINT_NOTES,
            credential_seed=("anthropic", endpoint_id),
        )
        return await self._register_with_key(actor, request, target, endpoint_id)

    async def _register_keyless_anthropic(
        self, actor: Actor, request: ModelEndpointCreate, federation: AnthropicFederation
    ) -> ModelEndpoint:
        """Register the Anthropic API with the settings a gateway signs in with instead of a key."""

        name = (request.name or "").strip() or ANTHROPIC_LABEL
        async with rule_lease(self._gateways, actor.tenant_id) as saving:
            await self._refuse_billing_rule(actor.tenant_id, federation, NEEDS_A_RULE)
            return await self._register_keyless(
                actor,
                request,
                ModelEndpoint(
                    id=await self._id_for_name(
                        actor, ModelProvider.ANTHROPIC, ANTHROPIC_LABEL, name
                    ),
                    tenant_id=actor.tenant_id,
                    name=name,
                    provider=ModelProvider.ANTHROPIC,
                    endpoint=AnyHttpUrl(ANTHROPIC_ORIGIN),
                    anthropic=stored_settings(request.anthropic),
                ),
                federation.gateways,
                saving,
            )

    async def _refuse_billing_rule(
        self, tenant_id: str, federation: AnthropicFederation, instead: str
    ) -> None:
        await refuse_billing_rule(
            self._billing_rule_users,
            tenant_id,
            federation.rule_id,
            instead=instead,
            field="anthropic.federation.ruleId",
        )

    async def _register_keyless_openai(
        self, actor: Actor, request: ModelEndpointCreate, settings: OpenAiSettings
    ) -> ModelEndpoint:
        """Register the OpenAI API with the settings a gateway signs in with instead of a key.

        As with a key, projects share the hosts, so endpoints are told apart by name.
        """

        url = openai_api.OpenAiEndpointUrl.parse(str(request.endpoint))
        name = request.name or url.label
        return await self._register_keyless(
            actor,
            request,
            ModelEndpoint(
                id=await self._id_for_name(
                    actor, ModelProvider.OPENAI, openai_api.OPENAI_LABEL, name
                ),
                tenant_id=actor.tenant_id,
                name=name.strip(),
                provider=ModelProvider.OPENAI,
                endpoint=AnyHttpUrl(url.origin),
                open_ai=settings,
            ),
            settings.federation.gateways,
        )

    async def _register_keyless(
        self,
        actor: Actor,
        request: ModelEndpointCreate,
        named: ModelEndpoint,
        gateways: Sequence[CoveredGateway],
        saving: Saving = nullcontext,
    ) -> ModelEndpoint:
        """Save an endpoint only its ticked gateways can sign in to, with what was asked for it.

        There is no secret to store or read, and nothing to check until a gateway makes a call.
        ``saving`` goes around the save, for a caller whose lease has to hold until it's done.
        """

        try:
            declarations = validate_declarations(list(request.deployments or []), named.provider)
        except ValueError as error:
            raise ValidationError(str(error)) from None
        endpoint = named.model_copy(update={
            "azure_cloud": request.azure_cloud,
            "environment_label": request.environment_label,
            "environment": request.environment,
            "auth_mode": EndpointAuthMode.MANAGED_IDENTITY,
            "declared_deployments": [
                DeclaredDeployment(
                    **declaration.model_dump(by_alias=False), declared_by=actor.object_id
                )
                for declaration in declarations
            ],
        })
        await self._require_seen_identities(endpoint, gateways)
        endpoint = await self._apply_preflight(endpoint)
        if request.environment is None:
            async with saving():
                return await self._save_keyed(actor, endpoint, None)
        async with scope_lease(self._gateways, actor.tenant_id, ENVIRONMENTS_SCOPE):
            catalog = await load_environment_catalog(self._environments, actor.tenant_id)
            _validate_environment_key(
                {environment.key for environment in catalog.environments}, request.environment
            )
            async with saving():
                return await self._save_keyed(actor, endpoint, None)

    @staticmethod
    def _sign_in_words(endpoint: ModelEndpoint) -> SignInWords:
        """How to name the provider that only this endpoint's ticked gateways can sign in to."""

        return (
            openai_federation.SIGN_IN_WORDS
            if endpoint.is_openai_api()
            else anthropic_federation.SIGN_IN_WORDS
        )

    async def _require_seen_identities(
        self, endpoint: ModelEndpoint, ticked: Sequence[CoveredGateway]
    ) -> None:
        """Refuse a gateway ticked for this endpoint with an identity MOSAIC hasn't read."""

        words = self._sign_in_words(endpoint)
        for item in ticked:
            gateway = await self._gateways.get_gateway(endpoint.tenant_id, item.gateway_id)
            if gateway is None:
                raise NotFoundError("Gateway was not found", details={"id": item.gateway_id})
            if gateway.azure_cloud != endpoint.azure_cloud:
                raise ValidationError(
                    f"{gateway.name} is in another Azure cloud than this endpoint, so it can't "
                    "use it.",
                    details={"gatewayId": gateway.id},
                )
            require_seen_identity(gateway, item, words)

    async def _register_openai(
        self, actor: Actor, request: ModelEndpointCreate
    ) -> ModelEndpoint:
        """Register the OpenAI API at one of its hosts, reached with a project key in Key Vault.

        As with Anthropic, every customer shares the hosts and a key belongs to one project, so
        projects are separate endpoints told apart by name, and registering never sends the key.
        """

        url = openai_api.OpenAiEndpointUrl.parse(str(request.endpoint))
        endpoint_id = await self._id_for_name(
            actor, ModelProvider.OPENAI, openai_api.OPENAI_LABEL, request.name or url.label
        )
        target = _KeyedTarget(
            host=url.host,
            origin=url.origin,
            default_name=url.label,
            key_name="openai",
            location=url.region.name if url.region else None,
            notes=openai_api.OPENAI_ENDPOINT_NOTES,
            credential_seed=("openai", endpoint_id),
        )
        return await self._register_with_key(actor, request, target, endpoint_id)

    async def _id_for_name(
        self, actor: Actor, provider: ModelProvider, label: str, name: str
    ) -> str:
        """An ID for an endpoint on a host every customer shares, unless its name is taken."""

        name = name.strip().casefold()
        existing = await self._repository.list_endpoints(actor.tenant_id)
        for endpoint in existing:
            if endpoint.provider == provider and endpoint.name.casefold() == name:
                raise ConflictError(
                    f"An {label} endpoint named {endpoint.name} is already registered. Give this "
                    "one another name, or replace that endpoint's key.",
                    details={"id": endpoint.id, "name": endpoint.name},
                )
        # Seeded by the name, so sending one registration twice can't create two endpoints. An
        # endpoint renamed since keeps the ID its first name gave it, so a later one skips it.
        taken = {endpoint.id for endpoint in existing}
        return next(
            candidate
            for number in count()
            if (
                candidate := deterministic_id(
                    "endpoint", actor.tenant_id, str(provider), name, str(number)
                )
            )
            not in taken
        )

    async def _register_with_key(
        self,
        actor: Actor,
        request: ModelEndpointCreate,
        target: _KeyedTarget,
        endpoint_id: str,
    ) -> ModelEndpoint:
        assert request.provider is not None
        try:
            declarations = validate_declarations(list(request.deployments or []), request.provider)
        except ValueError as error:
            raise ValidationError(str(error)) from None
        if request.environment is not None and request.api_key is not None:
            # Checked again under the environments lease when the endpoint is saved.
            catalog = await load_environment_catalog(self._environments, actor.tenant_id)
            _validate_environment_key(
                {environment.key for environment in catalog.environments}, request.environment
            )
        if request.api_key is None:
            assert request.credential_secret_uri is not None
            secret = KeyVaultSecretId.parse(str(request.credential_secret_uri))
            return await self._create_keyed(
                actor, request, target, endpoint_id, secret, declarations, stored=False
            )
        secret = self._new_stored_secret(target.key_name)
        assert self._key_store is not None
        try:
            await self._key_store.put(
                secret, request.api_key, tags=self._stored_key_tags(endpoint_id)
            )
            return await self._create_keyed(
                actor, request, target, endpoint_id, secret, declarations, stored=True
            )
        except BaseException:
            # The write may have reached Key Vault even if the call failed, timed out or was
            # cancelled. Delete the secret whatever happened, and shield cleanup so a cancelled
            # request still finishes it.
            await asyncio.shield(self._discard_stored_key(secret, endpoint_id))
            raise

    async def _create_keyed(
        self,
        actor: Actor,
        request: ModelEndpointCreate,
        target: _KeyedTarget,
        endpoint_id: str,
        secret: KeyVaultSecretId,
        declarations: list[DeclaredDeploymentCreate],
        *,
        stored: bool,
    ) -> ModelEndpoint:
        assert request.provider is not None
        credential = CredentialReference(
            id=deterministic_id(
                "credential", actor.tenant_id, *target.credential_seed, target.origin
            ),
            tenant_id=actor.tenant_id,
            name=f"{target.host} API key",
            secret_uri=AnyHttpUrl(secret.versionless),
        )
        endpoint = ModelEndpoint(
            id=endpoint_id,
            tenant_id=actor.tenant_id,
            name=(request.name or target.default_name).strip(),
            provider=request.provider,
            endpoint=target.origin,
            anthropic=stored_settings(request.anthropic),
            detail_evidence=EndpointDetailEvidence(
                endpoint_source="registeredUrl",
                provider_source=(
                    "registrationHint" if "provider" in request.model_fields_set else "urlInference"
                ),
            ),
            azure_cloud=request.azure_cloud,
            azure_connection_id=request.azure_connection_id,
            account_name=target.account_name,
            project_name=target.project_name,
            environment_label=request.environment_label,
            auth_mode=EndpointAuthMode.API_KEY,
            credential_reference_id=credential.id,
            key_stored_by_mosaic=stored,
            declared_deployments=[
                DeclaredDeployment(
                    **declaration.model_dump(by_alias=False), declared_by=actor.object_id
                )
                for declaration in declarations
            ],
            status=ModelEndpointStatus.PENDING,
            capabilities=ModelEndpointCapabilities(
                location=target.location, notes=list(target.notes)
            ),
        )
        endpoint = await self._apply_key_preflight(endpoint, secret)
        if request.environment is not None:
            async with scope_lease(self._gateways, actor.tenant_id, ENVIRONMENTS_SCOPE):
                catalog = await load_environment_catalog(self._environments, actor.tenant_id)
                _validate_environment_key(
                    {environment.key for environment in catalog.environments},
                    request.environment,
                )
                endpoint = endpoint.model_copy(update={"environment": request.environment})
                return await self._save_keyed(actor, endpoint, credential)
        return await self._save_keyed(actor, endpoint, credential)

    @staticmethod
    def _stored_key_tags(endpoint_id: str) -> dict[str, str]:
        # Lets an operator looking at the vault see which secrets MOSAIC keeps, and for what.
        return {MANAGED_BY_TAG: MANAGED_BY, MODEL_ENDPOINT_TAG: endpoint_id}

    def _new_stored_secret(self, subdomain: str) -> KeyVaultSecretId:
        """Allocate a new secret identifier in MOSAIC's Key Vault."""

        if self._key_store is None:
            raise ConflictError(
                "This MOSAIC deployment has no Key Vault to keep an API key in. Store the key in "
                "Key Vault yourself, and give MOSAIC the secret's URI instead.",
                details={"reason": "keyStoreUnavailable"},
            )
        return self._key_store.new_secret(stored_key_name(subdomain))

    async def _discard_stored_key(self, secret: KeyVaultSecretId, endpoint_id: str) -> None:
        """Delete a key MOSAIC stored for a registration that didn't finish. Never raises."""

        if self._key_store is None:
            return
        try:
            await self._key_store.delete(secret)
        except Exception:
            # The secret is tagged with the endpoint it was for, so an operator can find it. Logged
            # without a traceback, whose frames could hold the key.
            logger.warning(
                "stored_key_not_discarded", endpoint_id=endpoint_id, vault=secret.vault_name
            )

    async def _save_keyed(
        self,
        actor: Actor,
        endpoint: ModelEndpoint,
        credential: CredentialReference | None,
        *,
        details: dict[str, Any] | None = None,
    ) -> ModelEndpoint:
        """Record a registration, unless another one took its place since it was checked.

        Both would share one credential reference. The later one would point it at its own secret
        before it was refused, and leave the earlier endpoint using a key it wasn't given, or none
        once MOSAIC deleted a key it had stored for the refused one.
        """

        async with scope_lease(
            self._gateways, actor.tenant_id, endpoint_mutation_scope(endpoint.id)
        ):
            existing = await self._repository.get_endpoint(actor.tenant_id, endpoint.id)
            if existing is not None:
                raise ConflictError(
                    f"This model endpoint is already registered, as {existing.name}.",
                    details={"id": existing.id, "name": existing.name},
                )
            if credential is not None:
                await self._repository.save_credential(
                    credential, self._audit(actor, "credentialReference.recorded", credential.id)
                )
            return await self._repository.create_endpoint(
                endpoint, self._audit(actor, "modelEndpoint.registered", endpoint.id, details)
            )

    async def _register_compatible(
        self, actor: Actor, request: ModelEndpointCreate
    ) -> ModelEndpoint:
        assert request.endpoint is not None
        assert request.credential_secret_uri is not None
        url = str(request.endpoint).rstrip("/")
        existing = await self._repository.find_endpoint_by_url(actor.tenant_id, url)
        if existing:
            raise ConflictError(
                "This endpoint URL is already registered with MOSAIC",
                details={"id": existing.id, "name": existing.name},
            )
        host = urlparse(url).hostname or url
        credential = CredentialReference(
            id=deterministic_id("credential", actor.tenant_id, url),
            tenant_id=actor.tenant_id,
            name=f"{host} API key",
            secret_uri=request.credential_secret_uri,
        )
        endpoint = ModelEndpoint(
            id=deterministic_id("endpoint", actor.tenant_id, url.casefold()),
            tenant_id=actor.tenant_id,
            name=(request.name or host).strip(),
            provider=ModelProvider.OPENAI_COMPATIBLE,
            endpoint=request.endpoint,
            detail_evidence=EndpointDetailEvidence(
                endpoint_source="registeredUrl",
                provider_source=(
                    "registrationHint" if "provider" in request.model_fields_set else "urlInference"
                ),
            ),
            azure_cloud=request.azure_cloud,
            azure_connection_id=request.azure_connection_id,
            environment_label=request.environment_label,
            auth_mode=EndpointAuthMode.API_KEY,
            credential_reference_id=credential.id,
            status=ModelEndpointStatus.PENDING,
            capabilities=ModelEndpointCapabilities(
                notes=[
                    "MOSAIC stores only the Key Vault secret URI for this endpoint. The key "
                    "itself is read at discovery time and never persisted.",
                ]
            ),
        )
        if request.environment is not None:
            async with scope_lease(self._gateways, actor.tenant_id, ENVIRONMENTS_SCOPE):
                catalog = await load_environment_catalog(self._environments, actor.tenant_id)
                _validate_environment_key(
                    {environment.key for environment in catalog.environments},
                    request.environment,
                )
                endpoint = endpoint.model_copy(update={"environment": request.environment})
                return await self._save_keyed(actor, endpoint, credential)
        return await self._save_keyed(actor, endpoint, credential)

    async def update(
        self, actor: Actor, endpoint_id: str, request: ModelEndpointUpdate
    ) -> ModelEndpoint:
        if "compatible_chat" in request.model_fields_set:
            if request.api_key is not None:
                raise ValidationError("Custom chat accepts only a credential secret reference")
            async with scope_lease(self._gateways, actor.tenant_id, ENVIRONMENTS_SCOPE):
                async with scope_lease(
                    self._gateways, actor.tenant_id, endpoint_mutation_scope(endpoint_id)
                ):
                    endpoint = await self.get_endpoint(actor, endpoint_id)
                    return await self._update(actor, endpoint, request)
        if request.api_key is not None:
            # Under the endpoint's lease, so a key can't be written into a secret that removing
            # the endpoint is deleting at the same moment.
            async with scope_lease(
                self._gateways, actor.tenant_id, endpoint_mutation_scope(endpoint_id)
            ):
                endpoint = await self.get_endpoint(actor, endpoint_id)
                await self._replace_stored_key(endpoint, request.api_key)
                return await self._record_stored_key_replacement(actor, endpoint)
        endpoint = await self.get_endpoint(actor, endpoint_id)
        if request.management_mode == ManagementMode.MANAGE:
            if (
                not endpoint.azure_resource_id
                or endpoint.auth_mode != EndpointAuthMode.MANAGED_IDENTITY
            ):
                raise ValidationError(
                    "Only an Azure endpoint registered by resource ID supports "
                    "deployment management."
                )
            access = await deployment_access(self._client_factory(endpoint.arm_resource()))
            if not access.can_deploy:
                raise ConflictError(
                    access.message, details={"deploymentAccess": access.model_dump(mode="json")}
                )
        if not endpoint.azure_resource_id:
            return await self._update(actor, endpoint, request)
        async with scope_lease(
            self._gateways, actor.tenant_id, deployment_lock_scope(endpoint)
        ):
            endpoint = await self.get_endpoint(actor, endpoint_id)
            if await self._gateways.get_publication_lock(
                actor.tenant_id, deployment_lock_scope(endpoint)
            ):
                raise ConflictError(
                    "An Azure model deployment is active or unconfirmed. Finish or reconcile it "
                    "in deployment history before changing this endpoint."
                )
            return await self._update(actor, endpoint, request)

    async def _update(
        self,
        actor: Actor,
        endpoint: ModelEndpoint,
        request: ModelEndpointUpdate,
    ) -> ModelEndpoint:
        if (
            "compatible_chat" in request.model_fields_set
            and request.compatible_chat is not True
        ):
            raise ValidationError("compatibleChat is an explicit opt-in, not a downgrade")
        if request.read_model_list is not None:
            return await self._set_model_list_reading(
                actor, endpoint, request.read_model_list, request.model_list_role
            )
        changes = request.model_dump(exclude_unset=True, by_alias=False)
        details: dict[str, Any] | None = None
        if "self_hosted" in request.model_fields_set:
            protected = self._protection_change(endpoint, request)
            changes["self_hosted"] = protected.model_dump(by_alias=False)
            details = _approval_details(protected)
        if "anthropic" in request.model_fields_set:
            if not endpoint.is_anthropic_api():
                raise ValidationError(
                    "Only an endpoint on the Anthropic API can require US processing.",
                    details={"id": endpoint.id, "provider": str(endpoint.provider)},
                )
            settings = updated_settings(endpoint.anthropic, request.anthropic)
            if settings is not None and settings.federation is not None:
                await self._refuse_billing_rule(
                    endpoint.tenant_id, settings.federation, _FREE_TO_CHANGE
                )
            changes["anthropic"] = settings
            if request.anthropic is not None and request.anthropic.gateways is not None:
                await self._require_seen_identities(endpoint, request.anthropic.gateways)
        if "open_ai" in request.model_fields_set:
            if not endpoint.is_openai_api():
                raise ValidationError(
                    "Only an endpoint on the OpenAI API has gateways that sign in to OpenAI.",
                    details={"id": endpoint.id, "provider": str(endpoint.provider)},
                )
            changes["open_ai"] = openai_federation.updated_settings(
                endpoint.open_ai, request.open_ai
            )
            if request.open_ai is not None and request.open_ai.gateways is not None:
                await self._require_seen_identities(endpoint, request.open_ai.gateways)
        if "compatible_chat" in changes:
            if endpoint.self_hosted is not None:
                raise ValidationError("A self-hosted model server already uses this format")
            if endpoint.provider != ModelProvider.OPENAI_COMPATIBLE:
                raise ValidationError("compatibleChat applies only to OpenAI-compatible endpoints")
            if endpoint.auth_mode != EndpointAuthMode.API_KEY:
                raise ValidationError("Custom chat requires an existing API-key secret reference")
            if not endpoint.environment:
                raise ValidationError("Assign an exact environment before opting into custom chat")
            if openai_api.is_openai_domain(urlparse(str(endpoint.endpoint)).hostname):
                raise ValidationError(openai_api.REGISTER_AS_OPENAI_MESSAGE)
            try:
                admit_custom_chat_url(str(endpoint.endpoint))
            except ValueError as error:
                raise ValidationError(str(error)) from None
            effective_route = custom_base_url(str(endpoint.endpoint))
            for other in await self._repository.list_endpoints(actor.tenant_id):
                if (
                    other.id != endpoint.id and other.compatible_chat
                    and other.azure_cloud == endpoint.azure_cloud
                    and other.environment == endpoint.environment
                    and other.self_hosted is None
                    and _external_url(other) == effective_route
                ):
                    raise ConflictError(
                        "This effective chat route is already registered in the exact environment",
                        details={"id": other.id},
                    )
            credential = (
                await self._repository.get_credential(
                    actor.tenant_id, endpoint.credential_reference_id
                ) if endpoint.credential_reference_id else None
            )
            if credential is None:
                raise ValidationError("Custom chat requires a Key Vault credential reference")
            try:
                KeyVaultSecretId.parse(str(credential.secret_uri))
            except ValueError as error:
                raise ValidationError(str(error)) from None
        if request.management_mode is not None:
            if (
                not endpoint.azure_resource_id
                or endpoint.auth_mode != EndpointAuthMode.MANAGED_IDENTITY
            ):
                raise ValidationError(
                    "Only an Azure endpoint registered by resource ID supports "
                    "deployment management."
                )
        secret_uri = changes.pop("credential_secret_uri", None)
        if "name" in changes and changes["name"] is not None:
            changes["name"] = str(changes["name"]).strip()
        if secret_uri is not None:
            if endpoint.auth_mode != EndpointAuthMode.API_KEY:
                raise ValidationError(
                    "This model server takes no key. To give it one, remove this endpoint and "
                    "register the server again."
                    if endpoint.auth_mode == EndpointAuthMode.NONE
                    else "This endpoint authenticates with managed identity, so it has no API key.",
                    details={"authMode": str(endpoint.auth_mode)},
                )
            if endpoint.key_stored_by_mosaic:
                raise ConflictError(
                    "MOSAIC keeps this endpoint's key in its own Key Vault, so replace the key "
                    "instead. To use a secret you manage, remove the endpoint and register it "
                    "again with that secret's URI.",
                    details={"id": endpoint.id, "reason": "keyStoredByMosaic"},
                )
            if endpoint.uses_backend_key():
                try:
                    secret = KeyVaultSecretId.parse(str(secret_uri))
                except ValueError as error:
                    raise ValidationError(str(error)) from None
                if checks_vault_cloud(endpoint):
                    require_vault_cloud(secret, endpoint.azure_cloud)
                secret_uri = AnyHttpUrl(secret.versionless)
            credential_id = endpoint.credential_reference_id or deterministic_id(
                "credential", actor.tenant_id, str(endpoint.endpoint).rstrip("/")
            )
            host = urlparse(str(endpoint.endpoint)).hostname or str(endpoint.endpoint)
            credential = CredentialReference(
                id=credential_id,
                tenant_id=actor.tenant_id,
                name=f"{host} API key",
                secret_uri=secret_uri,
            )
            await self._apart_from_list_saves(
                endpoint,
                lambda: self._repository.save_credential(
                    credential, self._audit(actor, "credentialReference.recorded", credential_id)
                ),
            )
            changes["credential_reference_id"] = credential_id
        updated = ModelEndpoint.model_validate(
            {
                **endpoint.model_dump(by_alias=False),
                **changes,
                "etag": endpoint.etag,
                "updated_at": utc_now(),
            }
        )
        if updated.is_governed_external() and not updated.is_openai_api():
            updated = self._external_registered(updated)
        elif updated.ticks_gateways():
            updated = await self._apply_preflight(updated)
        saved = await self._repository.save_endpoint(
            updated, self._audit(actor, "modelEndpoint.updated", updated.id, details)
        )
        if (
            secret_uri is not None
            and saved.uses_backend_key()
            and not self._unchecked_while_blocked(saved)
        ):
            # A new secret makes every earlier check stale, MOSAIC's and the gateways' alike.
            recorded = await self._repository.record_endpoint_state(
                await self._apply_preflight(saved)
            )
            return recorded or saved
        return saved

    async def _set_model_list_reading(
        self, actor: Actor, endpoint: ModelEndpoint, enabled: bool, shown_role: str | None
    ) -> ModelEndpoint:
        """Let administrators have a provider's model list read, or stop it. Reads nothing.

        ``shown_role`` is the AWS role the administrator agreed to for a Bedrock endpoint. All of it
        is decided under the lease, from the endpoint as it is then. So a later decision never finds
        an earlier one half made.
        """

        async def decide() -> ModelEndpoint:
            current = await self.get_endpoint(actor, endpoint.id)
            if current.created_at != endpoint.created_at:
                raise ConflictError("This endpoint was registered again. Reload the page.")
            return await self._decide_model_list_reading(actor, current, enabled, shown_role)

        return await self._under_list_lease(endpoint, decide)

    async def _decide_model_list_reading(
        self, actor: Actor, endpoint: ModelEndpoint, enabled: bool, shown_role: str | None
    ) -> ModelEndpoint:
        keyed = endpoint.provider in PROVIDER_KEY_CHECKS and endpoint.uses_backend_key()
        if not keyed and not endpoint.can_have_aws_role():
            raise ValidationError(
                "Only an Anthropic API or OpenAI API endpoint with a key, or an AWS Bedrock "
                "endpoint whose key MOSAIC can renew, has a model list MOSAIC can read.",
                details={"id": endpoint.id, "provider": str(endpoint.provider)},
            )
        if enabled and keyed and endpoint.azure_cloud == "government":
            raise ValidationError(GOVERNMENT_KEY_MESSAGE, details={"id": endpoint.id})
        if keyed and shown_role is not None:
            raise ValidationError("This provider's list is read with the API key, not an AWS role.")
        before = endpoint.model_list
        # Kept when it's turned off, to say what it had been on for.
        role, renewal_id = (before.role_arn, before.renewal_id) if before else (None, None)
        if enabled and not keyed:
            renewal = await self.renewal_in_use(endpoint)
            if renewal is None:
                raise ConflictError(
                    "MOSAIC reads AWS's model list with the AWS role that renews this endpoint's "
                    "key, and it has none. Turn on Renew automatically first.",
                    details={"id": endpoint.id, "reason": "awsRoleMissing"},
                )
            if shown_role != renewal.role_arn:
                raise ConflictError(
                    "Another AWS role renews this endpoint's key now. Reload the page, and turn "
                    "this on for the role it shows."
                    if shown_role
                    else "Name the AWS role to read the list with, in modelListRole.",
                    details={"id": endpoint.id, "reason": "awsRoleChanged"},
                )
            role, renewal_id = renewal
        if endpoint.reads_model_list() == enabled and (
            before is None or (before.role_arn, before.renewal_id) == (role, renewal_id)
        ):
            return endpoint
        now = utc_now()
        # Each decision is later than the last, even within one tick of the clock. A read tells by
        # it that the switch was touched, though it's back where it was.
        decided = max(now, before.changed_at + timedelta(microseconds=1)) if before else now
        settings = ModelListSettings(
            enabled=enabled, changed_by=actor.object_id, changed_at=decided,
            role_arn=role, renewal_id=renewal_id,
        )
        action = f"modelEndpoint.modelListReadingTurned{'On' if enabled else 'Off'}"
        details = {"roleArn": role} if role is not None else None
        return await self._repository.save_endpoint(
            endpoint.model_copy(update={"model_list": settings, "updated_at": now}),
            self._audit(actor, action, endpoint.id, details),
        )

    async def renewal_in_use(self, endpoint: ModelEndpoint) -> RenewalInUse | None:
        """The AWS role that renews a Bedrock endpoint's key now, or None if none does."""

        return RenewalInUse.of(
            await self._repository.get_bedrock_key(endpoint.tenant_id, endpoint.id)
        )

    async def _apart_from_list_saves[T](
        self, endpoint: ModelEndpoint, write: Callable[[], Awaitable[T]]
    ) -> T:
        """Change the secret or the key of an endpoint whose model list is read with it."""

        if endpoint.provider not in PROVIDER_KEY_CHECKS:
            return await write()
        return await self._under_list_lease(endpoint, write)

    async def _under_list_lease[T](
        self, endpoint: ModelEndpoint, write: Callable[[], Awaitable[T]]
    ) -> T:
        """Change something a read of the model list checks: its switch, its secret or its key.

        A read holds the same lease while it checks them and saves. So once this returns, a list
        read before the change can't be put in place.
        """

        scope = model_list_scope(endpoint.id)
        async with scope_lease(
            self._gateways,
            endpoint.tenant_id,
            scope,
            busy_message="A model list is being saved for this endpoint. Try again.",
        ) as owner:
            await keep_lease(self._gateways, endpoint.tenant_id, scope, owner)
            try:
                async with asyncio.timeout(LEASED_WRITE_SECONDS):
                    return await write()
            except TimeoutError:
                raise UpstreamError(
                    "MOSAIC couldn't tell whether this change was saved in time. Reload the page, "
                    "and make it again if it wasn't."
                ) from None

    async def provider_secret(self, endpoint: ModelEndpoint) -> str | None:
        """Which Key Vault secret holds an endpoint's key now, without reading it."""

        secret = await self._key_secret(endpoint)
        return secret.versionless if secret is not None else None

    async def provider_key(self, endpoint: ModelEndpoint) -> ProviderKey:
        """A named provider's stored key, for a request to that provider. No error quotes it."""

        if endpoint.azure_cloud == "government":
            raise ValidationError(GOVERNMENT_KEY_MESSAGE)
        secret = await self._key_secret(endpoint)
        if (
            endpoint.provider not in PROVIDER_KEY_CHECKS
            or self._secret_resolver is None
            or secret is None
        ):
            raise ValidationError("MOSAIC can't read this endpoint's API key from Key Vault.")
        try:
            key = await self._secret_resolver(secret.versionless)
        except DomainError as error:
            raise type(error)(
                f"MOSAIC couldn't read the API key from Key Vault {secret.vault_name}. Check key "
                "says why."
            ) from None
        if (refused := _admin_key_message(endpoint, key)) is not None:
            raise ValidationError(refused)
        return ProviderKey(secret.versionless, key)

    @staticmethod
    def _protection_change(
        endpoint: ModelEndpoint, request: ModelEndpointUpdate
    ) -> SelfHostedModelSettings:
        """New protection for a server without a key. The approved address never changes here."""

        settings = endpoint.self_hosted
        if settings is None or request.self_hosted is None or settings.protection == "apiKey":
            raise ValidationError(
                "Only a self-hosted model server without a key can change how it's protected. To "
                "change its address or gateway, remove the endpoint and register the server again.",
                details={"id": endpoint.id},
            )
        return settings.model_copy(update={
            "protection": request.self_hosted.protection,
            "client_certificate_id": request.self_hosted.client_certificate_id,
        })

    async def _record_stored_key_replacement(
        self, actor: Actor, endpoint: ModelEndpoint
    ) -> ModelEndpoint:
        """Record a key replacement that Key Vault has already accepted.

        Neither write depends on the endpoint record's version: the audit event rides on an upsert
        of the unchanged credential reference, and the fresh check is merged as observed state. So
        a concurrent change to the endpoint can't make them conflict. If recording fails anyway,
        the error says the new key is in use, because it is, rather than reporting no change.
        """

        try:
            if endpoint.credential_reference_id is None:
                raise ConflictError("This endpoint has no credential reference.")
            credential = await self._repository.get_credential(
                actor.tenant_id, endpoint.credential_reference_id
            )
            if credential is None:
                raise ConflictError("This endpoint has no credential reference.")
            await self._repository.save_credential(
                credential,
                self._audit(
                    actor,
                    "credentialReference.keyReplaced",
                    credential.id,
                    {"modelEndpointId": endpoint.id},
                ),
            )
            recorded = await self._repository.record_endpoint_state(
                await self._apply_preflight(endpoint)
            )
            return recorded or endpoint
        except Exception as error:
            logger.warning(
                "api_key_replacement_not_recorded",
                endpoint_id=endpoint.id,
                error_type=type(error).__name__,
            )
            raise ChangeNotRecordedError(
                "MOSAIC stored the new key in Key Vault, and MOSAIC and API Management use it "
                "from now on, but MOSAIC couldn't record the change. Check access to refresh "
                "this endpoint's status.",
                details={"id": endpoint.id, "reason": "keyReplacedNotRecorded"},
            ) from None

    async def _replace_stored_key(self, endpoint: ModelEndpoint, key: SecretStr) -> None:
        """Write a new key as the next version of the secret MOSAIC keeps an endpoint's key in.

        The secret's identifier doesn't change, so no publication needs a new plan: MOSAIC reads
        the new version at once, and API Management within four hours.
        """

        if endpoint.ticks_gateways():
            raise ValidationError(
                no_key_to_replace(self._sign_in_words(endpoint)),
                details={"id": endpoint.id, "authMode": str(endpoint.auth_mode)},
            )
        # Only an endpoint with a key has one in an Azure Government vault.
        if endpoint.azure_cloud == "government" and endpoint.auth_mode == EndpointAuthMode.API_KEY:
            raise ValidationError(REPLACE_KEY_REASON)
        if not endpoint.uses_backend_key():
            raise ValidationError(
                "Only an endpoint MOSAIC reaches with an API key from Key Vault takes a new key: "
                "an Azure OpenAI or Foundry resource, AWS Bedrock, the Anthropic API, or the "
                "OpenAI API.",
                details={"id": endpoint.id, "authMode": str(endpoint.auth_mode)},
            )
        if not endpoint.key_stored_by_mosaic:
            raise ConflictError(
                "MOSAIC doesn't keep this endpoint's key: it's in a Key Vault secret you manage. "
                "Store the new key there, and MOSAIC and API Management read it from there.",
                details={"id": endpoint.id, "reason": "keyNotStoredByMosaic"},
            )
        if (refused := _admin_key_message(endpoint, key.get_secret_value())) is not None:
            raise ValidationError(refused, details={"id": endpoint.id})
        if len(key.get_secret_value()) > API_KEY_MAX_LENGTH and not endpoint.is_bedrock():
            raise ValidationError(api_key_rule(API_KEY_MAX_LENGTH), details={"id": endpoint.id})
        secret = await self._key_secret(endpoint)
        if secret is None or self._key_store is None:
            raise ConflictError(
                "MOSAIC can't reach the Key Vault secret it keeps this endpoint's key in, so it "
                "didn't replace the key.",
                details={"id": endpoint.id, "reason": "keyStoreUnavailable"},
            )
        store, tags = self._key_store, self._stored_key_tags(endpoint.id)
        await self._apart_from_list_saves(endpoint, lambda: store.put(secret, key, tags=tags))

    async def _delete_stored_key(
        self, endpoint: ModelEndpoint, secret: KeyVaultSecretId | None
    ) -> None:
        """Delete the secret MOSAIC keeps an endpoint's key in, as the endpoint is removed.

        ``secret`` is the one the endpoint had when its removal began. An endpoint registered again
        gets the same IDs and another secret, so looking it up here could find the new one.

        The vault keeps a deleted secret for its retention period, recoverable but unused. A secret
        that's already gone is fine; any other failure refuses the removal, so MOSAIC never forgets
        an endpoint while the key it stored for it is still live.
        """

        if secret is None:
            return
        if self._key_store is None:
            raise ConflictError(
                f"MOSAIC keeps this endpoint's key in Key Vault {secret.vault_name}, and this "
                "deployment can't reach Key Vault to delete it. Nothing was removed.",
                details={"id": endpoint.id, "reason": "keyStoreUnavailable"},
            )
        await self._key_store.delete(secret)

    async def delete(self, actor: Actor, endpoint_id: str) -> None:
        """Forget an endpoint, refusing while a publication from it may own anything in APIM.

        A publication that may own gateway state blocks removal: once the endpoint is gone it can
        no longer be planned, applied or unpublished, while the API it created keeps serving. One
        that owns nothing (a never-applied draft, or one already unpublished or rolled back) could
        never be planned again either, so it is deleted with the endpoint rather than left behind.
        Each publication is locked while it is checked and removed, so an apply cannot start
        between the check and the delete.
        """

        async with AsyncExitStack() as stack:
            await stack.enter_async_context(
                scope_lease(self._gateways, actor.tenant_id, endpoint_mutation_scope(endpoint_id))
            )
            endpoint = await self.get_endpoint(actor, endpoint_id)
            stored_secret = (
                await self._key_secret(endpoint) if endpoint.key_stored_by_mosaic else None
            )
            if endpoint.azure_resource_id:
                await stack.enter_async_context(
                    scope_lease(self._gateways, actor.tenant_id, deployment_lock_scope(endpoint))
                )
                if await self._gateways.get_publication_lock(
                    actor.tenant_id, deployment_lock_scope(endpoint)
                ):
                    raise ConflictError(
                        "An Azure model deployment is active or unconfirmed. Finish or reconcile "
                        "it in deployment history before removing this endpoint."
                    )
            publications = [
                publication
                for publication in await self._gateways.list_publications(actor.tenant_id)
                if publication.model_endpoint_id == endpoint.id
            ]
            self._refuse_while_published(
                endpoint, [item for item in publications if item.may_own_gateway_state()]
            )
            forgettable: list[Publication] = []
            blocking: list[Publication] = []
            for publication in publications:
                try:
                    await stack.enter_async_context(
                        publication_lock(self._gateways, actor.tenant_id, publication.id)
                    )
                except ConflictError:
                    # Another run or mutation holds it, so it may be about to own something.
                    blocking.append(publication)
                    continue
                current = await self._gateways.get_publication(actor.tenant_id, publication.id)
                if current is None:
                    continue
                if current.may_own_gateway_state():
                    blocking.append(current)
                else:
                    forgettable.append(current)
            self._refuse_while_published(endpoint, blocking)
            refuse_while_a_record_waits(forgettable)
            pools, pool_blocking = await self._lock_pools(stack, actor, endpoint)
            self._refuse_while_pooled(endpoint, pool_blocking)
            if endpoint.key_stored_by_mosaic:
                # Before anything else is removed, so a vault that refuses changes nothing.
                await self._require_same_registration(endpoint)
                await self._delete_stored_key(endpoint, stored_secret)
            await self._forget_pool_members(actor, endpoint, pools, reason="modelEndpoint.removed")
            for publication in forgettable:
                await self._gateways.delete_publication(
                    publication,
                    AuditEvent(
                        id=new_id("audit"),
                        tenant_id=actor.tenant_id,
                        action="publication.removed",
                        resource_type="publication",
                        resource_id=publication.id,
                        actor_object_id=actor.object_id,
                        details={"reason": "modelEndpoint.removed", "modelEndpointId": endpoint.id},
                    ),
                )
            if not endpoint.uses_backend_key():
                await self._repository.delete_endpoint(
                    endpoint, self._audit(actor, "modelEndpoint.removed", endpoint.id)
                )
            else:
                # Before the endpoint, so once it's gone nothing read with its key is left. If this
                # fails, the endpoint stays and removing it can be tried again. Most of it goes
                # first, however long that takes. The rest goes while nothing can be saved, from
                # here until the endpoint is gone.
                async def same_registration() -> None:
                    await self._require_same_registration(endpoint)

                first = await self._repository.delete_lifecycle(
                    actor.tenant_id, endpoint.id, same_registration
                )
                scope = model_list_scope(endpoint.id)
                owner = await stack.enter_async_context(
                    scope_lease(self._gateways, actor.tenant_id, scope)
                )
                try:
                    async with asyncio.timeout(LEASED_WRITE_SECONDS):
                        # The first delete can outlast the endpoint's own lease. This one is needed
                        # to remove an endpoint, so what is found now holds until it's gone.
                        rest = await self._repository.delete_lifecycle(
                            actor.tenant_id, endpoint.id, same_registration
                        )
                    await keep_lease(self._gateways, actor.tenant_id, scope, owner)
                    async with asyncio.timeout(LEASED_WRITE_SECONDS):
                        await self._repository.delete_endpoint(
                            endpoint,
                            self._audit(
                                actor,
                                "modelEndpoint.removed",
                                endpoint.id,
                                {
                                    "modelListReadsDeleted": first.reads + rest.reads,
                                    "onboardingDraftsDeleted": first.drafts + rest.drafts,
                                },
                            ),
                        )
                except TimeoutError:
                    raise UpstreamError(
                        f"MOSAIC couldn't finish removing {endpoint.name} in time. Reload the "
                        "page, and remove it again if it's still there."
                    ) from None

    async def _require_same_registration(self, endpoint: ModelEndpoint) -> None:
        """Refuse to delete by ID once another registration may have it.

        An endpoint registered again gets the same ID, so its lists and drafts look like the old
        ones.
        """

        current = await self._repository.get_endpoint(endpoint.tenant_id, endpoint.id)
        if current is None or current.created_at != endpoint.created_at:
            raise ConflictError(
                f"{endpoint.name} was already removed, and may have been registered again. Reload "
                "the page to see it as it is now."
            )

    @staticmethod
    def _refuse_while_published(endpoint: ModelEndpoint, blocking: list[Publication]) -> None:
        if not blocking:
            return
        one = len(blocking) == 1
        raise ConflictError(
            f"Unpublish the {'model' if one else 'models'} published from {endpoint.name} before "
            f"removing it. {'Its API' if one else 'Their APIs'} would keep serving traffic in API "
            "Management with nothing in MOSAIC to change or remove "
            f"{'it' if one else 'them'}.",
            details={
                "id": endpoint.id,
                "name": endpoint.name,
                "publications": [
                    {
                        "id": publication.id,
                        "displayName": publication.display_name,
                        "status": str(publication.status),
                        "gatewayId": publication.gateway_id,
                    }
                    for publication in blocking
                ],
            },
        )

    async def _lock_pools(
        self,
        stack: AsyncExitStack,
        actor: Actor,
        endpoint: ModelEndpoint,
        deployment_name: str | None = None,
    ) -> tuple[list[ModelPool], list[ModelPool]]:
        """Lock every pool with a member on the endpoint (or deployment), split as removal would.

        Returns the pools that can forget the members, and those that block removal because the
        gateway may still hold a backend one of the members wrote, or because another run holds
        the pool.
        """

        forgettable: list[ModelPool] = []
        blocking: list[ModelPool] = []
        for pool in await self._gateways.list_model_pools(actor.tenant_id):
            if not pool.uses(endpoint.id, deployment_name):
                continue
            try:
                await stack.enter_async_context(
                    publication_lock(self._gateways, actor.tenant_id, pool.id)
                )
            except ConflictError:
                blocking.append(pool)
                continue
            current = await self._gateways.get_model_pool(actor.tenant_id, pool.id)
            if current is None:
                continue
            if current.blocks_endpoint_removal(endpoint.id, deployment_name):
                blocking.append(current)
            else:
                forgettable.append(current)
        return forgettable, blocking

    async def _forget_pool_members(
        self,
        actor: Actor,
        endpoint: ModelEndpoint,
        pools: list[ModelPool],
        *,
        reason: str,
        deployment_name: str | None = None,
    ) -> None:
        """Remove the members no gateway holds, so no pool refers to what is being removed."""

        for pool in pools:
            details: dict[str, Any] = {"reason": reason, "modelEndpointId": endpoint.id}
            if deployment_name is not None:
                details["deploymentName"] = deployment_name
            await self._gateways.save_model_pool(
                pool.without_endpoint(endpoint.id, deployment_name).model_copy(
                    update={"updated_at": utc_now()}
                ),
                AuditEvent(
                    id=new_id("audit"),
                    tenant_id=actor.tenant_id,
                    action="modelPool.membersRemoved",
                    resource_type="modelPool",
                    resource_id=pool.id,
                    actor_object_id=actor.object_id,
                    details=details,
                ),
            )

    @staticmethod
    def _refuse_while_pooled(
        endpoint: ModelEndpoint, blocking: list[ModelPool], deployment_name: str | None = None
    ) -> None:
        if not blocking:
            return
        one = len(blocking) == 1
        subject = deployment_name or endpoint.name
        raise ConflictError(
            f"Remove {subject} from the model {'pool' if one else 'pools'} that "
            f"{'uses' if one else 'use'} it, and publish {'it' if one else 'them'} again, before "
            "removing it. API Management would keep routing traffic to it with nothing in MOSAIC "
            "to change or remove the route.",
            details={
                "id": endpoint.id,
                "name": endpoint.name,
                **({"deploymentName": deployment_name} if deployment_name else {}),
                "modelPools": [
                    {
                        "id": pool.id,
                        "displayName": pool.display_name,
                        "status": str(pool.status),
                        "gatewayId": pool.gateway_id,
                    }
                    for pool in blocking
                ],
            },
        )

    async def preflight(
        self, actor: Actor, endpoint_id: str, *, check_provider_key: bool = False
    ) -> ModelEndpoint:
        """Check an endpoint's access again.

        ``check_provider_key`` is set only when an administrator asked for this check. A provider
        in ``PROVIDER_KEY_CHECKS`` is sent its key then, and at no other time.
        """

        endpoint = await self.get_endpoint(actor, endpoint_id)
        if self._unchecked_while_blocked(endpoint):
            recorded = await self._repository.record_endpoint_state(
                self._external_registered(endpoint)
            )
            if recorded is None:
                raise NotFoundError("Model endpoint was not found", details={"id": endpoint_id})
            return recorded
        if endpoint.sign_in() is None and not endpoint.uses_backend_key() and (
            endpoint.auth_mode == EndpointAuthMode.API_KEY or not endpoint.azure_resource_id
        ):
            raise ConflictError(
                "MOSAIC cannot check access to this OpenAI-compatible endpoint. Access "
                "verification is not implemented for endpoints registered this way.",
                details={"id": endpoint.id, "reason": "accessCheckUnsupported"},
            )
        checked = await self._apply_preflight(endpoint, check_provider_key=check_provider_key)
        recorded = await self._repository.record_endpoint_state(checked)
        if recorded is None:
            raise NotFoundError("Model endpoint was not found", details={"id": endpoint_id})
        return recorded

    @staticmethod
    def _require_declarable(endpoint: ModelEndpoint) -> None:
        if not endpoint.declares_deployments():
            raise ConflictError(
                "MOSAIC reads this endpoint's deployments from Azure, so none can be declared.",
                details={"id": endpoint.id, "authMode": str(endpoint.auth_mode)},
            )

    async def declare_deployment(
        self, actor: Actor, endpoint_id: str, request: DeclaredDeploymentCreate
    ) -> ModelEndpoint:
        """Record a deployment on a key-authenticated endpoint, as its administrator describes it.

        Declarations are immutable: changing a model's name or API means removing it and declaring
        it again, which unpublishing guards, so nothing published changes shape underneath.
        """

        async with scope_lease(
            self._gateways, actor.tenant_id, endpoint_mutation_scope(endpoint_id)
        ):
            endpoint = await self.get_endpoint(actor, endpoint_id)
            self._require_declarable(endpoint)
            if any(
                item.deployment_name.casefold() == request.deployment_name.casefold()
                for item in endpoint.declared_deployments
            ):
                raise ConflictError(
                    f"Deployment {request.deployment_name} is already declared on {endpoint.name}; "
                    "case-only siblings cannot be accounted for separately.",
                    details={"id": endpoint.id, "deploymentName": request.deployment_name},
                )
            if len(endpoint.declared_deployments) >= MAX_DECLARED_DEPLOYMENTS:
                raise ValidationError(
                    f"Declare at most {MAX_DECLARED_DEPLOYMENTS} deployments per endpoint.",
                    details={"id": endpoint.id},
                )
            try:
                validate_declarations([request], endpoint.provider)
            except ValueError as error:
                raise ValidationError(str(error)) from None
            declared = DeclaredDeployment(
                **request.model_dump(by_alias=False), declared_by=actor.object_id
            )
            updated = endpoint.model_copy(
                update={
                    "declared_deployments": [*endpoint.declared_deployments, declared],
                    "updated_at": utc_now(),
                }
            )
            return await self._repository.save_endpoint(
                updated,
                AuditEvent(
                    id=new_id("audit"),
                    tenant_id=actor.tenant_id,
                    action="modelEndpoint.deploymentDeclared",
                    resource_type="modelEndpoint",
                    resource_id=endpoint.id,
                    actor_object_id=actor.object_id,
                    details={"deploymentName": declared.deployment_name},
                ),
            )

    async def remove_declared_deployment(
        self, actor: Actor, endpoint_id: str, deployment_name: str
    ) -> ModelEndpoint:
        """Forget a declared deployment, exactly as removing an endpoint forgets one.

        A publication of it that may own API Management resources blocks the removal, and one that
        owns nothing is removed with it, under the same locks.
        """

        async with AsyncExitStack() as stack:
            await stack.enter_async_context(
                scope_lease(self._gateways, actor.tenant_id, endpoint_mutation_scope(endpoint_id))
            )
            endpoint = await self.get_endpoint(actor, endpoint_id)
            self._require_declarable(endpoint)
            if endpoint.declared(deployment_name) is None:
                raise NotFoundError(
                    f"Deployment {deployment_name} isn't declared on {endpoint.name}.",
                    details={"id": endpoint.id, "deploymentName": deployment_name},
                )
            publications = [
                publication
                for publication in await self._gateways.list_publications(actor.tenant_id)
                if publication.model_endpoint_id == endpoint.id
                and publication.deployment_name == deployment_name
            ]
            forgettable: list[Publication] = []
            blocking: list[Publication] = []
            for publication in publications:
                try:
                    await stack.enter_async_context(
                        publication_lock(self._gateways, actor.tenant_id, publication.id)
                    )
                except ConflictError:
                    blocking.append(publication)
                    continue
                current = await self._gateways.get_publication(actor.tenant_id, publication.id)
                if current is None:
                    continue
                if current.may_own_gateway_state():
                    blocking.append(current)
                else:
                    forgettable.append(current)
            if blocking:
                raise ConflictError(
                    f"Unpublish {deployment_name} before removing it. Its API would keep serving "
                    "traffic in API Management with nothing in MOSAIC to change or remove it.",
                    details={
                        "id": endpoint.id,
                        "deploymentName": deployment_name,
                        "publications": [
                            {
                                "id": publication.id,
                                "displayName": publication.display_name,
                                "status": str(publication.status),
                                "gatewayId": publication.gateway_id,
                            }
                            for publication in blocking
                        ],
                    },
                )
            refuse_while_a_record_waits(forgettable)
            pools, pool_blocking = await self._lock_pools(stack, actor, endpoint, deployment_name)
            self._refuse_while_pooled(endpoint, pool_blocking, deployment_name)
            await self._forget_pool_members(
                actor,
                endpoint,
                pools,
                reason="modelEndpoint.deploymentRemoved",
                deployment_name=deployment_name,
            )
            for publication in forgettable:
                await self._gateways.delete_publication(
                    publication,
                    AuditEvent(
                        id=new_id("audit"),
                        tenant_id=actor.tenant_id,
                        action="publication.removed",
                        resource_type="publication",
                        resource_id=publication.id,
                        actor_object_id=actor.object_id,
                        details={
                            "reason": "modelEndpoint.deploymentRemoved",
                            "modelEndpointId": endpoint.id,
                        },
                    ),
                )
            updated = endpoint.model_copy(
                update={
                    "declared_deployments": [
                        item
                        for item in endpoint.declared_deployments
                        if item.deployment_name != deployment_name
                    ],
                    "updated_at": utc_now(),
                }
            )
            return await self._repository.save_endpoint(
                updated,
                AuditEvent(
                    id=new_id("audit"),
                    tenant_id=actor.tenant_id,
                    action="modelEndpoint.deploymentRemoved",
                    resource_type="modelEndpoint",
                    resource_id=endpoint.id,
                    actor_object_id=actor.object_id,
                    details={"deploymentName": deployment_name},
                ),
            )

    async def _apply_preflight(
        self, endpoint: ModelEndpoint, *, check_provider_key: bool = False
    ) -> ModelEndpoint:
        """Verify control-plane access, or keep an unproven external endpoint's blockers."""
        if self._unchecked_while_blocked(endpoint):
            return self._external_registered(endpoint)

        if endpoint.sign_in() is not None:
            return self._federated_readiness(endpoint)
        if endpoint.uses_backend_key():
            return await self._apply_key_preflight(
                endpoint, check_provider_key=check_provider_key
            )
        if endpoint.auth_mode == EndpointAuthMode.API_KEY or not endpoint.azure_resource_id:
            # A key-based endpoint has no ARM surface to preflight. Its access is proven or
            # disproven by discovery itself, so it is left pending rather than claimed connected.
            return endpoint
        resource = endpoint.arm_resource()
        client = self._client_factory(resource)
        principal_id = (
            await client._arm.caller_object_id()
            if resource.azure_connection_id is not None or resource.azure_cloud != "commercial"
            else await self._resolve_principal_id()
        )
        result = await run_endpoint_preflight(client, principal_id=principal_id)
        if result.endpoint_url:
            detected_cloud = azure_ai_cloud(result.endpoint_url)
            if detected_cloud != endpoint.azure_cloud:
                raise ValidationError(
                    "Azure returned an endpoint outside the selected cloud's verified hosts."
                )
        provider = provider_for(result.capabilities.kind, result.endpoint_url)
        runtime = await self._runtime_access(
            client, endpoint.tenant_id, result.capabilities
        )
        update: dict[str, object] = {
            "access": result.access,
            "runtime_access": runtime,
            "status": result.status,
            "updated_at": utc_now(),
        }
        if result.account_read_at is not None:
            evidence = endpoint.detail_evidence or EndpointDetailEvidence()
            facts: dict[str, object] = {"account_read_at": result.account_read_at}
            update["capabilities"] = result.capabilities
            update["azure_environment_tag"] = azure_environment_tag(result.tags or {})
            if account_kind_provider(result.capabilities.kind) is not None:
                update["provider"] = provider
                facts.update(
                    provider_source="accountKind",
                    provider_confirmed_at=result.account_read_at,
                )
            elif result.endpoint_url and evidence.provider_confirmed_at is None:
                update["provider"] = provider
                facts["provider_source"] = "urlInference"
            if result.endpoint_url:
                update["endpoint"] = AnyHttpUrl(result.endpoint_url)
                facts.update(
                    endpoint_source="account",
                    endpoint_confirmed_at=result.account_read_at,
                )
            update["detail_evidence"] = evidence.model_copy(update=facts)
        return endpoint.model_copy(update=update)

    async def _key_secret(
        self, endpoint: ModelEndpoint, secret: KeyVaultSecretId | None = None
    ) -> KeyVaultSecretId | None:
        """The Key Vault secret a key-authenticated endpoint's key is in, or None if unknown."""

        if secret is not None:
            return secret
        if not endpoint.credential_reference_id:
            return None
        credential = await self._repository.get_credential(
            endpoint.tenant_id, endpoint.credential_reference_id
        )
        if credential is None:
            return None
        try:
            return KeyVaultSecretId.parse(str(credential.secret_uri))
        except ValueError:
            return None

    async def _apply_key_preflight(
        self,
        endpoint: ModelEndpoint,
        secret: KeyVaultSecretId | None = None,
        *,
        check_provider_key: bool = False,
    ) -> ModelEndpoint:
        """Check a key-authenticated endpoint the only ways it can be checked (ADR 0018).

        MOSAIC reads the key from Key Vault with its own identity and asks the resource, in one
        unbilled read, whether it accepts it; then it reports whether each gateway's identity can
        read the key too. The key lives in a local for the length of that one call. Every failure
        is recorded rather than raised, so a registration survives a vault that was briefly
        unreachable. A Bedrock key is read here but never sent: ``services.bedrock_keys`` follows it
        and asks AWS about it. An Anthropic or OpenAI key is sent only when an administrator
        chooses Check key (ADR 0039, and the OpenAI API decision record).
        """

        if endpoint.azure_cloud == "government":
            return await self._apply_government_key_preflight(endpoint, secret)
        secret = await self._key_secret(endpoint, secret)
        checked_at = utc_now()
        principal_id = await self._resolve_principal_id()
        vault_id = (
            await self._vault_locator.locate(secret.vault_name)
            if secret is not None and self._vault_locator is not None
            else None
        )
        access, status = await self._key_access(
            endpoint, secret, principal_id, vault_id, check_provider_key=check_provider_key
        )
        runtime = await self._key_runtime_access(endpoint.tenant_id, secret, vault_id)
        if endpoint.self_hosted is not None:
            # No other gateway may call this server, whatever it can read from Key Vault.
            runtime = [
                item for item in runtime if item.gateway_id == endpoint.self_hosted.gateway_id
            ]
        notes = (
            BEDROCK_ENDPOINT_NOTES if endpoint.is_bedrock()
            else ANTHROPIC_ENDPOINT_NOTES if endpoint.is_anthropic_api()
            else openai_api.OPENAI_ENDPOINT_NOTES if endpoint.is_openai_api()
            else (COMPATIBLE_ENDPOINT_NOTES[0], *PRIVATE_ENDPOINT_NOTES)
            if endpoint.self_hosted is not None
            else COMPATIBLE_ENDPOINT_NOTES if endpoint.is_governed_external()
            else KEYED_ENDPOINT_NOTES
        )
        return self._with_key_checks(endpoint, access, status, runtime, notes, checked_at)

    async def _apply_government_key_preflight(
        self, endpoint: ModelEndpoint, secret: KeyVaultSecretId | None = None
    ) -> ModelEndpoint:
        """Check the key of a provider outside Azure without reading it (ADR 0041).

        Azure Resource Manager, through the endpoint's Azure Government connection, says whether
        the vault and the secret exist and who can read them, and never the secret's value. MOSAIC
        needs no data-plane role on the vault, and holds no Government key at any point.
        """

        if not outside_azure(endpoint):
            raise ValidationError(KEY_CHECK_REASON)
        secret = await self._key_secret(endpoint, secret)
        checked_at = utc_now()
        locator = (
            self._vault_locator_factory(
                AzureResourceContext(endpoint.azure_cloud, endpoint.azure_connection_id)
            )
            if self._vault_locator_factory is not None
            else None
        )
        vault_id = (
            await locator.locate(secret.vault_name)
            if secret is not None and locator is not None
            else None
        )
        presence = SecretPresence.UNKNOWN
        if secret is not None and locator is not None and vault_id is not None:
            presence = await locator.client(vault_id).secret_presence(secret.secret_name)
        access, status = government_key_access(
            secret,
            vault_found=vault_id is not None,
            presence=presence,
            provider=key_holder(endpoint),
        )
        runtime = await self._key_runtime_access(
            endpoint.tenant_id, secret, vault_id, locator=locator, azure_cloud="government"
        )
        notes = government_provider_notes(endpoint)
        return self._with_key_checks(endpoint, access, status, runtime, notes, checked_at)

    @classmethod
    def _with_key_checks(
        cls,
        endpoint: ModelEndpoint,
        access: EndpointAccess,
        status: ModelEndpointStatus,
        runtime: list[GatewayRuntimeAccess],
        notes: tuple[str, ...],
        checked_at: datetime,
    ) -> ModelEndpoint:
        return endpoint.model_copy(
            update={
                "access": access.model_copy(update={
                    "checked_at": checked_at,
                    "rules_revision": ENDPOINT_READINESS_RULES_REVISION,
                    "unproven_checks": cls._unproven(endpoint),
                }),
                "status": status,
                "runtime_access": runtime,
                "capabilities": endpoint.capabilities.model_copy(update={"notes": list(notes)}),
                "updated_at": utc_now(),
            }
        )

    async def _key_access(
        self,
        endpoint: ModelEndpoint,
        secret: KeyVaultSecretId | None,
        principal_id: str | None,
        vault_id: str | None,
        *,
        check_provider_key: bool,
    ) -> tuple[EndpointAccess, ModelEndpointStatus]:
        """Whether MOSAIC can read the key, and whether the resource accepts it."""

        if secret is None:
            return (
                EndpointAccess(
                    can_read=False,
                    evaluation=AccessEvaluation.NOT_EVALUATED,
                    message=(
                        "MOSAIC doesn't know which Key Vault secret holds this endpoint's API "
                        "key. Set its Key Vault secret URI."
                    ),
                ),
                ModelEndpointStatus.DEGRADED,
            )
        remediation = secret_reader_remediation(
            secret.vault_name, vault_id, principal_id=principal_id, mosaic=True
        )
        unverified = endpoint.key_is_unverified()
        provider_check = PROVIDER_KEY_CHECKS.get(endpoint.provider)
        if self._secret_resolver is None or (
            self._key_probe is None and not unverified and provider_check is None
        ):
            return (
                EndpointAccess(
                    can_read=False,
                    evaluation=AccessEvaluation.NOT_EVALUATED,
                    message="This MOSAIC deployment can't read Key Vault secrets.",
                ),
                ModelEndpointStatus.PENDING,
            )
        try:
            key = await self._secret_resolver(secret.versionless)
        except UpstreamAuthorizationError:
            return (
                EndpointAccess(
                    can_read=False,
                    evaluation=AccessEvaluation.PROBE,
                    missing_actions=[KEY_VAULT_GET_SECRET_DATA_ACTION],
                    remediation=remediation,
                    message=(
                        f"MOSAIC isn't allowed to read the API key from Key Vault "
                        f"{secret.vault_name}. Grant its identity Key Vault Secrets User on "
                        "the vault."
                    ),
                ),
                ModelEndpointStatus.UNAUTHORIZED,
            )
        except ValidationError:
            return (
                EndpointAccess(
                    can_read=False,
                    evaluation=AccessEvaluation.PROBE,
                    message=(
                        f"The secret MOSAIC keeps this endpoint's API key in, in Key Vault "
                        f"{secret.vault_name}, is missing or empty. Replace the API key."
                        if endpoint.key_stored_by_mosaic
                        else f"Key Vault {secret.vault_name} has no such secret, or the secret "
                        "has no value. Store the key there, or set the endpoint's secret URI."
                    ),
                ),
                ModelEndpointStatus.DEGRADED,
            )
        except DomainError:
            return (
                EndpointAccess(
                    can_read=False,
                    evaluation=AccessEvaluation.NOT_EVALUATED,
                    message=(
                        f"MOSAIC couldn't reach Key Vault {secret.vault_name} to read the API "
                        "key. Check again shortly."
                    ),
                ),
                ModelEndpointStatus.UNREACHABLE,
            )
        try:
            if key != key.strip():
                # A key stored from a file often keeps the file's final line break. No API key has
                # one, and the gateway would send it as it is, so it's caught here.
                return (
                    EndpointAccess(
                        can_read=False,
                        evaluation=AccessEvaluation.PROBE,
                        message=(
                            f"The API key in Key Vault {secret.vault_name} starts or ends with a "
                            "space or a line break, which no API key has. Store the key alone, "
                            "and if you store it from a file, without a line break at its end."
                        ),
                    ),
                    ModelEndpointStatus.DEGRADED,
                )
            if unverified:
                return (
                    EndpointAccess(
                        can_read=False,
                        evaluation=AccessEvaluation.NOT_EVALUATED,
                        message=(
                            "MOSAIC read the Bedrock API key from Key Vault. What AWS and each "
                            "gateway did with it is under API key."
                            if endpoint.is_bedrock()
                            else "MOSAIC read the API key from Key Vault. It doesn't send the key "
                            "to the provider to check it, so an authorized gateway request is "
                            "what tells whether the provider accepts it."
                        ),
                    ),
                    ModelEndpointStatus.PENDING,
                )
            if (refused := _admin_key_message(endpoint, key)) is not None:
                return (
                    EndpointAccess(
                        can_read=False,
                        evaluation=AccessEvaluation.PROBE,
                        message=refused,
                    ),
                    ModelEndpointStatus.DEGRADED,
                )
            if provider_check is not None:
                if self._provider_key_probe is None or not check_provider_key:
                    return (
                        EndpointAccess(
                            can_read=False,
                            evaluation=AccessEvaluation.NOT_EVALUATED,
                            message=provider_check.not_checked_message,
                        ),
                        ModelEndpointStatus.PENDING,
                    )
                return key_check_verdict(
                    provider_check,
                    await self._provider_key_probe(provider_check, str(endpoint.endpoint), key),
                )
            assert self._key_probe is not None
            result = await self._key_probe(str(endpoint.endpoint).rstrip("/"), key)
        finally:
            del key
        return self._key_verdict(result)

    @staticmethod
    def _key_verdict(result: KeyCheckResult) -> tuple[EndpointAccess, ModelEndpointStatus]:
        if result.outcome == KeyCheckOutcome.ACCEPTED:
            return (
                EndpointAccess(
                    can_read=True,
                    evaluation=AccessEvaluation.PROBE,
                    message=(
                        "MOSAIC read the API key from Key Vault and checked it with a request "
                        "that runs no model."
                    ),
                ),
                ModelEndpointStatus.CONNECTED,
            )
        if result.outcome == KeyCheckOutcome.REFUSED:
            return (
                EndpointAccess(
                    can_read=False,
                    evaluation=AccessEvaluation.PROBE,
                    message=(
                        f"The endpoint refused the API key in Key Vault (HTTP "
                        f"{result.status_code}). Store the resource's current key in the "
                        "secret, and check the resource still allows key authentication."
                    ),
                ),
                ModelEndpointStatus.UNAUTHORIZED,
            )
        if result.outcome == KeyCheckOutcome.UNREACHABLE:
            return (
                EndpointAccess(
                    can_read=False,
                    evaluation=AccessEvaluation.NOT_EVALUATED,
                    message=(
                        "MOSAIC read the API key from Key Vault but couldn't reach the endpoint "
                        "to check it. This isn't a denial. Check again shortly."
                    ),
                ),
                ModelEndpointStatus.UNREACHABLE,
            )
        detail = f" (HTTP {result.status_code})" if result.status_code else ""
        return (
            EndpointAccess(
                can_read=False,
                evaluation=AccessEvaluation.NOT_EVALUATED,
                message=(
                    "MOSAIC read the API key from Key Vault, but the endpoint's answer"
                    f"{detail} didn't say whether it accepts it. This isn't a denial."
                ),
            ),
            ModelEndpointStatus.DEGRADED,
        )

    async def _key_runtime_access(
        self,
        tenant_id: str,
        secret: KeyVaultSecretId | None,
        vault_id: str | None,
        *,
        locator: KeyVaultLocator | None = None,
        azure_cloud: AzureCloud = "commercial",
    ) -> list[GatewayRuntimeAccess]:
        """Report, for every registered gateway in the vault's cloud, whether it can read the key.

        ``locator`` reads the vault through another Azure connection than MOSAIC's own.
        """

        if secret is None:
            return []
        gateways: list[Gateway] = await self._gateways.list_gateways(tenant_id)
        locator = locator or self._vault_locator
        client = (
            locator.client(vault_id) if vault_id is not None and locator is not None else None
        )
        vault = await client.get_vault() if client is not None else None
        properties = vault.get("properties") if isinstance(vault, dict) else None
        facts = VaultFacts(
            vault_name=secret.vault_name,
            resource_id=vault_id,
            properties=properties if isinstance(properties, dict) else None,
        )
        check = RuntimeAccessCheck(client) if client is not None else None
        results: list[GatewayRuntimeAccess] = []
        for gateway in gateways:
            if gateway.azure_cloud != azure_cloud:
                continue
            try:
                results.append(
                    await verify_gateway_key_access(
                        gateway,
                        facts,
                        client=client,
                        check=check,
                        secret_name=secret.secret_name,
                    )
                )
            except Exception:
                logger.warning("endpoint_key_access_failed", gateway_id=gateway.id)
                results.append(self._unavailable_runtime_access(gateway))
        return results

    async def _runtime_access(
        self,
        client: CognitiveServicesClient,
        tenant_id: str,
        capabilities: ModelEndpointCapabilities,
    ) -> list[GatewayRuntimeAccess]:
        """Report, for every registered gateway, whether it could call this endpoint.

        A failure here degrades one gateway's row rather than the whole preflight: not knowing
        whether a gateway can call an endpoint is a much smaller problem than losing the endpoint's
        access result entirely. Gateways share one check, so each role definition is read once.
        """

        gateways: list[Gateway] = await self._gateways.list_gateways(tenant_id)
        observed_provider = account_kind_provider(capabilities.kind)
        check = RuntimeAccessCheck(client)
        results: list[GatewayRuntimeAccess] = []
        for gateway in gateways:
            if gateway.azure_cloud != client.resource.azure_cloud:
                continue
            try:
                results.append(
                    await verify_gateway_runtime_access(
                        client,
                        gateway,
                        kind=capabilities.kind,
                        provider=observed_provider,
                        capabilities=capabilities,
                        check=check,
                    )
                )
            except Exception:
                logger.warning(
                    "endpoint_runtime_access_failed", gateway_id=gateway.id
                )
                results.append(self._unavailable_runtime_access(gateway))
        return results

    @staticmethod
    def _unavailable_runtime_access(gateway: Gateway) -> GatewayRuntimeAccess:
        return GatewayRuntimeAccess(
            gateway_id=gateway.id,
            gateway_name=gateway.name,
            evaluation=RuntimeAccessEvaluation.NOT_EVALUATED,
            checked_at=utc_now(),
            rules_revision=ENDPOINT_READINESS_RULES_REVISION,
            message=(
                "MOSAIC could not finish this gateway's access check. This is not a denial. "
                "Run Check access again."
            ),
        )

    async def start_sync(self, actor: Actor, endpoint_id: str) -> ModelEndpointSyncRun:
        run, _task = await self._start_sync(actor, endpoint_id)
        return run

    async def _start_sync(
        self, actor: Actor, endpoint_id: str
    ) -> tuple[ModelEndpointSyncRun, asyncio.Task[None]]:
        endpoint = await self.get_endpoint(actor, endpoint_id)
        if endpoint.ticks_gateways():
            raise ConflictError(
                no_model_list(self._sign_in_words(endpoint)),
                details={"authMode": str(endpoint.auth_mode)},
            )
        if endpoint.is_openai_api():
            raise ConflictError(
                openai_api.NO_DISCOVERY_MESSAGE, details={"authMode": str(endpoint.auth_mode)}
            )
        if endpoint.is_governed_external():
            raise ConflictError(
                "Discovery is not supported. Declare exact model IDs; configuration checks "
                "remain offline and do not prove gateway readiness.",
                details={"reason": "exactDeclarationsRequired"},
            )
        if endpoint.is_bedrock():
            raise ConflictError(
                "MOSAIC can't list AWS Bedrock's models with a Bedrock API key. Declare the model "
                "IDs to serve instead, and check access again to re-read the key.",
                details={"authMode": str(endpoint.auth_mode)},
            )
        if endpoint.is_anthropic_api():
            raise ConflictError(
                NO_DISCOVERY_MESSAGE, details={"authMode": str(endpoint.auth_mode)}
            )
        if endpoint.uses_backend_key():
            raise ConflictError(
                "MOSAIC can't list a resource's deployments with an API key: Foundry lists them "
                "only to a Microsoft Entra token. Declare the deployments to publish instead, and "
                "check access again to re-check the key.",
                details={"authMode": str(endpoint.auth_mode)},
            )
        if (
            endpoint.auth_mode == EndpointAuthMode.MANAGED_IDENTITY
            and not endpoint.access.can_read
        ):
            raise ConflictError(
                "MOSAIC cannot read this endpoint yet. Grant it access and re-run the check.",
                details={"status": str(endpoint.status)},
            )
        # Claim synchronously, for the same reason gateway sync does: the run must be persisted
        # before the task starts, and that await would let a second request slip past a lock.
        if endpoint_id in self._active:
            raise ConflictError(
                "A sync is already running for this endpoint",
                details={"endpointId": endpoint_id},
            )
        self._active.add(endpoint_id)
        run = ModelEndpointSyncRun(
            id=new_id("syncrun"),
            tenant_id=actor.tenant_id,
            endpoint_id=endpoint_id,
            actor_object_id=actor.object_id,
        )
        try:
            await self._repository.save_endpoint_sync_run(run)
        except Exception:
            self._active.discard(endpoint_id)
            raise
        task = asyncio.create_task(self._run_sync(endpoint, run))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return run, task

    async def sync_now(self, actor: Actor, endpoint_id: str) -> ModelEndpointSyncRun:
        """Run a sync to completion, for dependent control-plane workflows and tests."""

        run, task = await self._start_sync(actor, endpoint_id)
        await asyncio.gather(task, return_exceptions=True)
        completed = await self._repository.get_endpoint_sync_run(actor.tenant_id, run.id)
        return completed or run

    async def _run_sync(self, endpoint: ModelEndpoint, run: ModelEndpointSyncRun) -> None:
        started = utc_now()
        try:
            await self._collect_and_persist(endpoint, run, started)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.exception("endpoint_sync_failed", endpoint_id=endpoint.id)
            await self._record_failure(endpoint, run, started, str(error))
        finally:
            self._active.discard(endpoint.id)

    async def _collect_and_persist(
        self, endpoint: ModelEndpoint, run: ModelEndpointSyncRun, started: datetime
    ) -> None:
        if not endpoint.azure_resource_id:
            raise ValidationError(
                "MOSAIC can only discover models on Azure AI endpoints in this release.",
                details={"endpointId": endpoint.id},
            )
        resource = endpoint.arm_resource()
        client = self._client_factory(resource)
        collector = ModelInventoryCollector(
            client, tenant_id=endpoint.tenant_id, endpoint_id=endpoint.id
        )
        snapshot = await collector.collect()

        # Re-read rather than writing back the copy captured when the sync started: an
        # administrator may have removed or renamed the endpoint while ARM was being read.
        current = await self._repository.get_endpoint(endpoint.tenant_id, endpoint.id)
        if current is None:
            logger.info("endpoint_sync_discarded", endpoint_id=endpoint.id, reason="removed")
            return

        removed = await self._repository.replace_observed_for_endpoint(
            endpoint.tenant_id,
            endpoint.id,
            snapshot.entities(),
            snapshot.snapshot_id,
            snapshot.incomplete_types,
        )
        summary = snapshot.summary()
        status = GatewaySyncStatus.PARTIAL if snapshot.errors else GatewaySyncStatus.SUCCEEDED
        await self._finish_run(
            run, status, started, errors=snapshot.errors, counts=summary, removed=removed
        )
        await self._repository.record_endpoint_state(
            current.model_copy(
                update={
                    "inventory": summary,
                    "last_synced_at": utc_now(),
                    "last_sync_error": "; ".join(snapshot.errors) or None,
                    "status": (
                        ModelEndpointStatus.DEGRADED
                        if snapshot.errors
                        else ModelEndpointStatus.CONNECTED
                    ),
                    "updated_at": utc_now(),
                }
            )
        )

    async def _record_failure(
        self,
        endpoint: ModelEndpoint,
        run: ModelEndpointSyncRun,
        started: datetime,
        reason: str,
    ) -> None:
        """Best-effort bookkeeping for a failed sync; must never raise back into the task."""

        try:
            await self._finish_run(run, GatewaySyncStatus.FAILED, started, errors=[reason])
            current = await self._repository.get_endpoint(endpoint.tenant_id, endpoint.id)
            if current is None:
                return
            await self._repository.record_endpoint_state(
                current.model_copy(
                    update={
                        "status": ModelEndpointStatus.DEGRADED,
                        "last_sync_error": reason,
                        "updated_at": utc_now(),
                    }
                )
            )
        except Exception:
            logger.exception("endpoint_sync_failure_not_recorded", endpoint_id=endpoint.id)

    async def _finish_run(
        self,
        run: ModelEndpointSyncRun,
        status: GatewaySyncStatus,
        started: datetime,
        *,
        errors: list[str],
        counts: ModelInventorySummary | None = None,
        removed: int = 0,
    ) -> None:
        completed = utc_now()
        await self._repository.save_endpoint_sync_run(
            run.model_copy(
                update={
                    "status": status,
                    "completed_at": completed,
                    "duration_ms": int((completed - started).total_seconds() * 1000),
                    "counts": counts or ModelInventorySummary(),
                    "removed": removed,
                    "errors": errors,
                    "updated_at": completed,
                }
            )
        )

    async def get_sync_run(self, actor: Actor, run_id: str) -> ModelEndpointSyncRun:
        run = await self._repository.get_endpoint_sync_run(actor.tenant_id, run_id)
        if not run:
            raise NotFoundError("Sync run was not found", details={"id": run_id})
        return run

    async def list_sync_runs(self, actor: Actor, endpoint_id: str) -> list[ModelEndpointSyncRun]:
        await self.get_endpoint(actor, endpoint_id)
        return await self._repository.list_endpoint_sync_runs(actor.tenant_id, endpoint_id)

    async def reap_stale_sync_runs(self, tenant_id: str) -> int:
        """Mark runs orphaned by a restart as failed instead of leaving them pending forever."""

        stale = await self._repository.list_unfinished_endpoint_sync_runs(tenant_id)
        active = set(self._active)
        reaped = 0
        for run in stale:
            if run.endpoint_id in active:
                continue
            completed = utc_now()
            await self._repository.save_endpoint_sync_run(
                run.model_copy(
                    update={
                        "status": GatewaySyncStatus.FAILED,
                        "completed_at": completed,
                        "errors": [*run.errors, STALE_RUN_MESSAGE],
                        "updated_at": completed,
                    }
                )
            )
            reaped += 1
        return reaped

    async def list_deployments(
        self, actor: Actor, endpoint_id: str
    ) -> list[ObservedModelDeployment]:
        await self.get_endpoint(actor, endpoint_id)
        items = await self._repository.list_observed_for_endpoint(
            ObservedModelDeployment, actor.tenant_id, endpoint_id, "observedModelDeployment"
        )
        return sorted(items, key=lambda item: item.deployment_name.casefold())

    async def list_available_models(
        self, actor: Actor, endpoint_id: str
    ) -> list[ObservedAvailableModel]:
        await self.get_endpoint(actor, endpoint_id)
        items = await self._repository.list_observed_for_endpoint(
            ObservedAvailableModel, actor.tenant_id, endpoint_id, "observedAvailableModel"
        )
        return sorted(
            items, key=lambda item: (item.model_name.casefold(), item.model_version or "")
        )

    async def runtime_access(
        self, actor: Actor, endpoint_id: str
    ) -> list[GatewayRuntimeAccess]:
        """Read saved evidence. Only explicit preflight re-evaluates an existing endpoint."""

        endpoint = await self.get_endpoint(actor, endpoint_id)
        return list(endpoint.runtime_access)

    async def suggestions(
        self, actor: Actor, *, azure_cloud: AzureCloud = "commercial",
        azure_connection_id: str | None = None,
    ) -> ModelEndpointSuggestionView:
        """Endpoints worth registering, from every source MOSAIC can reach.

        The three sources cost very different amounts of privilege. Backends already observed in a
        registered gateway need none at all, so they are gathered first and are always available.
        The subscription scan needs Reader at subscription scope and degrades per subscription,
        including a subscription it could list but can read only in part.
        """

        await validate_resource_connection(
            self._connection_validator, actor.tenant_id, azure_connection_id, azure_cloud
        )
        context = AzureResourceContext(azure_cloud, azure_connection_id)
        scanner = (
            self._scanner_factory(context) if self._scanner_factory is not None
            else self._scanner if azure_cloud == "commercial" and azure_connection_id is None
            else None
        )
        registered = [
            endpoint for endpoint in await self._repository.list_endpoints(actor.tenant_id)
            if endpoint.azure_cloud == azure_cloud
        ]
        catalog = await load_environment_catalog(self._environments, actor.tenant_id)
        # Keyed on the account, because every registration covers its whole account: a Foundry
        # project's deployments live on its parent resource, so suggesting that resource once the
        # project is registered would offer the same models a second time.
        by_account: dict[str, ModelEndpoint] = {}
        for endpoint in registered:
            resource = _registered_resource(endpoint)
            if resource is not None:
                by_account.setdefault(resource.account_scope.casefold(), endpoint)
        by_host = {
            (urlparse(str(endpoint.endpoint)).hostname or "").casefold(): endpoint
            for endpoint in registered
        }
        # A resource registered with a key is known only by the subdomain all its hosts share, so
        # it is registered whichever host a gateway or a scan names it by.
        for endpoint in registered:
            if not endpoint.uses_backend_key():
                continue
            for name in _account_subdomains(endpoint):
                by_account.setdefault(_subdomain_key(name), endpoint)
                for suffix in cloud_profile(endpoint.azure_cloud).azure_ai_suffixes:
                    by_host.setdefault(f"{name}{suffix}", endpoint)

        suggestions: list[ModelEndpointSuggestion] = []
        seen: set[str] = set()

        def add(suggestion: ModelEndpointSuggestion) -> None:
            key = cloud_qualified_key((
                suggestion.azure_resource_id.casefold()
                if suggestion.azure_resource_id
                else f"host:{(urlparse(str(suggestion.endpoint)).hostname or '').casefold()}"
            ), suggestion.azure_cloud)
            if not key or key in seen:
                return
            seen.add(key)
            suggestions.append(suggestion)

        # Read once: gateways are both a source of suggestions and, when the scan can see nothing,
        # the subscriptions worth naming in its remediation.
        gateways = [
            gateway for gateway in await self._gateways.list_gateways(actor.tenant_id)
            if gateway.azure_cloud == azure_cloud
            and gateway.azure_connection_id == azure_connection_id
        ]
        for suggestion in await self._gateway_backend_suggestions(actor, gateways, by_host):
            add(suggestion)

        if scanner is None:
            return ModelEndpointSuggestionView(
                suggestions=suggestions, scan_status=SubscriptionScanStatus.NOT_CONFIGURED
            )

        scan = await self._scan_subscriptions(
            catalog, by_account, add, gateways, scanner=scanner, context=context
        )
        return ModelEndpointSuggestionView(
            suggestions=suggestions,
            scan_issues=scan.issues,
            partial_scans=scan.partial,
            subscriptions_scanned=scan.scanned,
            scan_status=scan.status,
            scan_message=scan.message,
            scan_remediation=scan.remediation,
        )

    async def _gateway_backend_suggestions(
        self,
        actor: Actor,
        gateways: list[Gateway],
        by_host: dict[str, ModelEndpoint],
    ) -> list[ModelEndpointSuggestion]:
        """Offer the AI hosts MOSAIC already saw a registered gateway routing to.

        This reuses inventory that is already in Cosmos, so it needs no Azure permission beyond
        what gateway onboarding already required. A hostname cannot be reversed into a resource ID,
        so the suggestion carries the URL and an administrator completes the identification.
        """

        found: list[ModelEndpointSuggestion] = []
        for gateway in gateways:
            try:
                backends = await self._gateways.list_observed(
                    ObservedBackend, actor.tenant_id, gateway.id, "observedBackend"
                )
                apis = await self._gateways.list_observed(
                    ObservedApi, actor.tenant_id, gateway.id, "observedApi"
                )
            except Exception:
                logger.warning("endpoint_suggestion_inventory_failed", gateway_id=gateway.id)
                continue

            urls = [backend.url for backend in backends if backend.url]
            urls.extend(api.service_url for api in apis if api.service_url)
            for url in urls:
                detected_cloud = azure_ai_cloud(url)
                if detected_cloud is not None and detected_cloud != gateway.azure_cloud:
                    continue
                if gateway.azure_cloud == "government" and detected_cloud is None:
                    continue
                if classify_url(url) == AiBackendKind.NONE:
                    continue
                host = (urlparse(url).hostname or "").casefold()
                if not host:
                    continue
                existing = by_host.get(host)
                found.append(
                    ModelEndpointSuggestion(
                        source=SuggestionSource.GATEWAY_BACKEND,
                        azure_cloud=gateway.azure_cloud,
                        azure_connection_id=gateway.azure_connection_id,
                        endpoint=f"https://{host}",
                        provider=provider_for(None, url),
                        already_registered=existing is not None,
                        model_endpoint_id=existing.id if existing else None,
                        reason=(
                            f"The gateway {gateway.name} routes traffic to this host, so it is "
                            "already serving models MOSAIC does not govern."
                        ),
                    )
                )
        return found

    async def _scan_subscriptions(
        self,
        catalog: EnvironmentCatalog,
        by_account: dict[str, ModelEndpoint],
        add: Callable[[ModelEndpointSuggestion], None],
        gateways: list[Gateway],
        *,
        scanner: SubscriptionScanner | None = None,
        context: AzureResourceContext = _HOST_CONTEXT,
    ) -> _SubscriptionScan:
        """Enumerate Azure AI accounts across visible subscriptions.

        Each subscription is independent: one that MOSAIC cannot read records what to grant and is
        skipped, so a single missing role assignment never blanks the whole suggestion list. A scan
        with no subscription to read at all says so, rather than returning an empty list that is
        indistinguishable from a clean result.

        A subscription that lists successfully is not necessarily read in full: ARM leaves out
        what MOSAIC cannot read and still answers 200. Such a subscription still counts as scanned
        and still yields suggestions, but it is recorded as partial with the same Reader remediation
        so the result is never presented as complete.
        """

        scanner = scanner or self._scanner
        assert scanner is not None
        try:
            listed = await scanner.list_subscriptions()
        except DomainError as error:
            logger.warning("endpoint_subscription_list_failed", reason=error.message)
            return await self._unscanned(
                SubscriptionScanStatus.LIST_FAILED,
                gateways,
                message=_list_failure_message(error.summary),
                scanner=scanner, context=context,
            )
        except Exception:
            # Unlike a DomainError's summary, arbitrary exception text can carry upstream or
            # credential detail, so it is logged and never returned.
            logger.exception("endpoint_subscription_list_failed")
            return await self._unscanned(
                SubscriptionScanStatus.LIST_FAILED, gateways, message=UNEXPECTED_LIST_FAILURE,
                scanner=scanner, context=context,
            )

        subscriptions: list[tuple[str, str | None]] = []
        for subscription in listed:
            subscription_id = subscription.get("subscriptionId")
            if not isinstance(subscription_id, str) or not subscription_id:
                continue
            display_name = subscription.get("displayName")
            subscriptions.append(
                (subscription_id, display_name if isinstance(display_name, str) else None)
            )
        if not subscriptions:
            return await self._unscanned(
                SubscriptionScanStatus.NO_VISIBLE_SUBSCRIPTIONS, gateways,
                scanner=scanner, context=context,
            )

        scanned = 0
        issues: list[SubscriptionScanIssue] = []
        partial: list[SubscriptionScanIssue] = []
        principal_id = (
            await scanner._arm.caller_object_id()
            if context.azure_connection_id is not None or context.azure_cloud != "commercial"
            else await self._resolve_principal_id()
        )
        for subscription_id, display_name in subscriptions:
            try:
                accounts = await scanner.list_accounts(subscription_id)
            except DomainError as error:
                issues.append(
                    SubscriptionScanIssue(
                        subscription_id=subscription_id,
                        display_name=display_name,
                        message=(
                            "MOSAIC could not list Azure AI resources in this subscription, so "
                            "any endpoints it holds are not suggested here. Endpoints can still "
                            f"be registered by resource ID. ({error.summary})"
                        ),
                        remediation=_reader_at_subscription(
                            subscription_id, principal_id, azure_cloud=context.azure_cloud
                        ),
                    )
                )
                continue

            scanned += 1
            for account in accounts:
                suggestion = self._account_suggestion(
                    catalog, account, by_account, context=context
                )
                if suggestion is not None:
                    add(suggestion)
            if await self._reads_only_part_of(subscription_id, scanner=scanner):
                partial.append(
                    SubscriptionScanIssue(
                        subscription_id=subscription_id,
                        display_name=display_name,
                        message=PARTIAL_SCAN_MESSAGE,
                        remediation=_reader_at_subscription(
                            subscription_id, principal_id, azure_cloud=context.azure_cloud
                        ),
                    )
                )
        return _SubscriptionScan(
            status=SubscriptionScanStatus.SCANNED, scanned=scanned, issues=issues, partial=partial
        )

    async def _reads_only_part_of(
        self, subscription_id: str, *, scanner: SubscriptionScanner | None = None
    ) -> bool:
        """Does MOSAIC know that it cannot read every Azure AI account in this subscription?

        Only the permissions MOSAIC holds at the subscription itself can answer that, since the
        account list looks the same whether or not ARM filtered it. When they cannot be read, the
        answer is no: MOSAIC reports a partial scan only when it knows the scan was partial.
        """

        scanner = scanner or self._scanner
        assert scanner is not None
        try:
            permissions = await scanner.subscription_permissions(subscription_id)
        except Exception:
            logger.exception(
                "endpoint_subscription_permissions_failed", subscription_id=subscription_id
            )
            return False
        if permissions is None:
            return False
        return not permits(permissions, _ACCOUNT_READ_ACTION)

    async def _unscanned(
        self,
        status: SubscriptionScanStatus,
        gateways: list[Gateway],
        *,
        message: str | None = None,
        scanner: SubscriptionScanner | None = None,
        context: AzureResourceContext = _HOST_CONTEXT,
    ) -> _SubscriptionScan:
        """A scan with nothing to read, and the Reader assignments that would give it something.

        No single subscription is at fault, so Reader is offered on every subscription MOSAIC has a
        reason to look in: the one it was deployed into, then each registered gateway's. With none
        known, a placeholder scope keeps the command's shape for an operator to complete.
        """

        principal_id = (
            await scanner._arm.caller_object_id()
            if scanner is not None and (
                context.azure_connection_id is not None or context.azure_cloud != "commercial"
            )
            else await self._resolve_principal_id()
        )
        candidates = [
            self._bootstrap_subscription_id if context == AzureResourceContext() else None,
            *(gateway.subscription_id for gateway in gateways),
        ]
        remediation: list[AccessRemediation] = []
        seen: set[str] = set()
        for candidate in candidates:
            subscription_id = (candidate or "").strip()
            if not _SUBSCRIPTION_ID_PATTERN.fullmatch(subscription_id):
                continue
            key = subscription_id.casefold()
            if key in seen:
                continue
            seen.add(key)
            remediation.append(_reader_at_subscription(
                subscription_id, principal_id, azure_cloud=context.azure_cloud
            ))
        if not remediation:
            remediation.append(_reader_at_subscription(
                SUBSCRIPTION_PLACEHOLDER, principal_id, azure_cloud=context.azure_cloud
            ))
        return _SubscriptionScan(status=status, message=message, remediation=remediation)

    @staticmethod
    def _account_suggestion(
        catalog: EnvironmentCatalog,
        account: dict[str, object],
        by_account: dict[str, ModelEndpoint],
        *, context: AzureResourceContext = _HOST_CONTEXT,
    ) -> ModelEndpointSuggestion | None:
        resource_id = account.get("id")
        if not isinstance(resource_id, str) or not resource_id:
            return None
        try:
            resource = CognitiveServicesResourceId.parse(
                resource_id, azure_cloud=context.azure_cloud,
                azure_connection_id=context.azure_connection_id,
            )
        except ValueError:
            return None
        kind = account.get("kind")
        kind = kind if isinstance(kind, str) else None
        if (kind or "").casefold() not in {"openai", "aiservices"}:
            # Speech, Vision, and the other Cognitive Services kinds host no model deployments.
            return None
        properties = account.get("properties")
        endpoint = None
        if isinstance(properties, dict):
            candidate = properties.get("endpoint")
            endpoint = candidate if isinstance(candidate, str) and candidate else None
        location = account.get("location")
        existing = by_account.get(resource.account_scope.casefold()) or by_account.get(
            _subdomain_key(azure_ai_account_subdomain(endpoint) or resource.account_name.casefold())
        )
        tags = account.get("tags")
        tag = azure_environment_tag(tags if isinstance(tags, dict) else None)
        suggested = suggest_environment(catalog, tag)
        return ModelEndpointSuggestion(
            source=SuggestionSource.SUBSCRIPTION_SCAN,
            azure_cloud=context.azure_cloud,
            azure_connection_id=context.azure_connection_id,
            endpoint=endpoint,
            azure_resource_id=resource.canonical,
            account_name=resource.account_name,
            resource_group=resource.resource_group,
            subscription_id=resource.subscription_id,
            kind=kind,
            location=location if isinstance(location, str) else None,
            provider=provider_for(kind, endpoint),
            azure_environment_tag=tag,
            suggested_environment=suggested.key if suggested is not None else None,
            already_registered=existing is not None,
            model_endpoint_id=existing.id if existing else None,
            reason=f"Found in subscription {resource.subscription_id}.",
        )
