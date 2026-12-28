"""AWS Bedrock and other providers outside Azure, behind an Azure Government gateway (ADR 0041).

A Government gateway reaches an Azure backend with its own managed identity, never with a key.
Providers outside Azure are the exception: Bedrock, the Anthropic API, the OpenAI API and
OpenAI-compatible hosts. They aren't Azure resources, so there's no identity to use and no Azure
cloud to compare, except the one the key is kept in. That key's vault decides which cloud's
gateways may call the endpoint, so the rule that a gateway and its backend share a cloud stays as
it is for every provider.

Everything that differs for them on Government is here: which keys are allowed, which vault they
may be in, which Bedrock models can be published on their own, how a key is checked without being
read, and what an administrator is told about where requests go. Requests leaving Azure Government
is something MOSAIC says plainly in the review, and not something it refuses.
"""

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

from mosaic_api.clouds import AzureCloud, azure_ai_cloud, cloud_profile
from mosaic_api.domain import (
    AccessEvaluation,
    ApiShape,
    EndpointAccess,
    Gateway,
    GatewayTier,
    KeyVaultSecretId,
    ModelEndpoint,
    ModelEndpointCreate,
    ModelEndpointStatus,
    ModelProvider,
    Publication,
    bedrock_region,
    gateway_tier,
)
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.anthropic import ANTHROPIC_LABEL, is_anthropic_host
from mosaic_api.integrations.openai_api import OPENAI_LABEL, is_openai_host

GOVCLOUD_REGION_PREFIX = "us-gov-"
# What AWS documents as the most output tokens for each standalone model. It's the provider's
# bound, not a MOSAIC default.
_MAX_OUTPUT_TOKENS = 128_000


# -- the models that can be published on their own ------------------------------------------------


@dataclass(frozen=True)
class StandaloneContract:
    """One model on one bedrock-mantle host that MOSAIC publishes without a pool."""

    region: str
    model: str
    display_name: str
    # The ``thinking.type`` values the model takes. AWS replaced "disabled" in Sonnet 5.5.
    thinking: tuple[str, str]
    max_output_tokens: int = _MAX_OUTPUT_TOKENS

    @property
    def origin(self) -> str:
        return f"https://bedrock-mantle.{self.region}.api.aws"


SONNET_5 = StandaloneContract(
    region="us-east-1",
    model="anthropic.claude-sonnet-5",
    display_name="Claude Sonnet 5",
    thinking=("adaptive", "disabled"),
)
# The ID, region and thinking types come from AWS's model card, read on 22 December 2026. AWS lists
# us-gov-west-1 on bedrock-mantle as in-region, so requests stay in that one GovCloud region.
GOVCLOUD_SONNET_5_5 = StandaloneContract(
    region="us-gov-west-1",
    model="anthropic.claude-sonnet-5-5",
    display_name="Claude Sonnet 5.5",
    thinking=("adaptive", "between_tools"),
)
STANDALONE_CONTRACTS: tuple[StandaloneContract, ...] = (SONNET_5, GOVCLOUD_SONNET_5_5)


def standalone_contract(model: str) -> StandaloneContract:
    """The contract a standalone publication of a model was reviewed under."""

    for contract in STANDALONE_CONTRACTS:
        if contract.model == model:
            return contract
    raise ValidationError("MOSAIC has no standalone Bedrock contract for this model.")


def government_standalone_reason(
    endpoint: ModelEndpoint, model: str, gateway: Gateway
) -> str | None:
    """Why a Government gateway can't publish a Bedrock model on its own, or None when it can.

    There's no v2 tier to require: Azure Government has none. A classic gateway gets call limits
    and no token limits for Claude, which policy capabilities already decide.
    """

    origin = str(endpoint.endpoint).rstrip("/")
    if not any(item.origin == origin and item.model == model for item in STANDALONE_CONTRACTS):
        supported = " and ".join(
            f"{item.model} on {item.origin}" for item in reversed(STANDALONE_CONTRACTS)
        )
        return (
            f"On an Azure Government gateway, standalone Bedrock publication supports only "
            f"{supported}. Other declared Bedrock models can still be used through a model pool."
        )
    if gateway_tier(gateway.capabilities.sku_name) not in {GatewayTier.CLASSIC, GatewayTier.V2}:
        return (
            "Standalone governed Bedrock Messages needs a Developer, Basic, Standard or Premium "
            "gateway. If this one is, re-run its access check so MOSAIC can read its tier."
        )
    return None


# -- the key: who may use one, and where it has to be ---------------------------------------------


# The providers outside Azure that a Government gateway may send a key, each with the one API it's
# called with. Any other provider is refused, so a new one isn't let through by being added.
_KEYED_OUTSIDE_AZURE: dict[str, ApiShape] = {
    ModelProvider.AWS_BEDROCK: ApiShape.ANTHROPIC_MESSAGES,
    ModelProvider.ANTHROPIC: ApiShape.ANTHROPIC_MESSAGES,
    ModelProvider.OPENAI: ApiShape.OPENAI_CHAT,
    ModelProvider.OPENAI_COMPATIBLE: ApiShape.OPENAI_CHAT,
}


def key_allowed_on_government(publication: Publication) -> bool:
    """Whether a Government gateway may send this publication's backend a key from Key Vault."""

    return (
        publication.private_backend is None
        and not publication.is_self_hosted()
        and publication.api_shape is not None
        and _KEYED_OUTSIDE_AZURE.get(publication.provider) == publication.api_shape
    )


def outside_azure(endpoint: ModelEndpoint) -> bool:
    """Whether an endpoint is one of the providers outside Azure, at an address of its own.

    The address has to match what the provider says it is, so an Azure resource can't be reached
    with a key by being recorded as something else. An older OpenAI-compatible record that never
    opted into chat isn't one, and neither is a self-hosted server.
    """

    host = urlsplit(str(endpoint.endpoint)).hostname
    if endpoint.is_bedrock():
        return endpoint_region(endpoint) is not None
    if endpoint.is_anthropic_api():
        return is_anthropic_host(host)
    if endpoint.is_openai_api():
        return is_openai_host(host)
    return (
        endpoint.provider == ModelProvider.OPENAI_COMPATIBLE
        and endpoint.compatible_chat
        and endpoint.self_hosted is None
        and azure_ai_cloud(str(endpoint.endpoint)) is None
    )


def government_key_refused(gateway: Gateway, endpoint: ModelEndpoint) -> bool:
    """Whether a Government gateway must refuse an endpoint because of how it's reached.

    True for every endpoint reached with a key except a recognized provider outside Azure, and for
    a record of one of those providers that has no key. False for an endpoint reached with the
    gateway's identity, the Anthropic API and the OpenAI API signed in to without a key included,
    and for every Commercial gateway.
    """

    if gateway.azure_cloud != "government":
        return False
    if endpoint.ticks_gateways() and endpoint.sign_in() != "incompleteFederation":
        return False
    if not (endpoint.uses_backend_key() or endpoint.provider in _KEYED_OUTSIDE_AZURE):
        return False
    return not (endpoint.uses_backend_key() and outside_azure(endpoint))


def government_key_backends(backends: Iterable[tuple[str, str]]) -> frozenset[str]:
    """Of a pool's backends, each a name and a URL, those a Government policy may send a key.

    A pool can hold Bedrock and the Anthropic API. It can't use OpenAI-compatible endpoints yet, on
    any gateway, so their hosts aren't here.
    """

    return frozenset(
        name
        for name, url in backends
        if bedrock_region(urlsplit(url).hostname) or is_anthropic_host(urlsplit(url).hostname)
    )


def pool_keys_refused(shape: str, keyed: Collection[str], allowed: Collection[str]) -> bool:
    """Whether a Government pool policy would send a key it mustn't."""

    return bool(keyed) and (
        shape != ApiShape.ANTHROPIC_MESSAGES or any(name not in allowed for name in keyed)
    )


def vault_cloud_reason(secret: KeyVaultSecretId, azure_cloud: AzureCloud) -> str | None:
    """Why a secret's vault can't hold a provider's key for this cloud's gateways, or None.

    A gateway's identity exists in one Azure cloud, and so does a vault. This is what makes an
    endpoint's Azure cloud mean something for a backend that isn't in Azure.
    """

    suffix = cloud_profile(azure_cloud).key_vault_suffix
    if secret.vault_host.endswith(suffix):
        return None
    where = "an Azure Government" if azure_cloud == "government" else "a commercial Azure"
    return (
        f"Key Vault {secret.vault_name} is in another Azure cloud, where this endpoint's gateways "
        f"can't read it. Keep the provider's API key in {where} Key Vault, whose address ends in "
        f"{suffix}."
    )


def require_vault_cloud(secret: KeyVaultSecretId, azure_cloud: AzureCloud) -> None:
    if reason := vault_cloud_reason(secret, azure_cloud):
        raise ValidationError(reason, details={"reason": "keyVaultInAnotherCloud"})


def checks_vault_cloud(endpoint: ModelEndpoint) -> bool:
    """Whether an endpoint's key has to be in its own cloud's vault.

    Always for Bedrock, as before. For the other providers it's checked for Azure Government only,
    so nothing already registered for commercial gateways changes.
    """

    return endpoint.is_bedrock() or (
        endpoint.azure_cloud == "government" and outside_azure(endpoint)
    )


def require_government_registration(request: ModelEndpointCreate) -> None:
    """Refuse a Government endpoint registered by URL, unless it's a provider outside Azure.

    That provider's key has to be named by its secret's URI, in an Azure Government vault.
    """

    if request.provider not in _KEYED_OUTSIDE_AZURE or (
        request.provider == ModelProvider.OPENAI_COMPATIBLE and not request.compatible_chat
    ):
        raise ValidationError(
            "Azure Government model endpoints are registered by ARM resource ID, so the gateway "
            "uses its managed identity. Only a provider outside Azure is registered by URL with a "
            "key there: AWS Bedrock, the Anthropic API, the OpenAI API, or an OpenAI-compatible "
            "endpoint registered with compatibleChat."
        )
    if azure_ai_cloud(str(request.endpoint)) is not None:
        raise ValidationError(
            "This is an Azure AI address. Register it by ARM resource ID, so the gateway uses its "
            "Azure Government managed identity."
        )
    if request.api_key is not None:
        raise ValidationError(
            "MOSAIC's own Key Vault is in commercial Azure, so it won't keep a key for an Azure "
            "Government gateway. Store the provider's API key in an Azure Government Key Vault "
            "yourself, and give MOSAIC that secret's URI."
        )
    if request.credential_secret_uri is not None:
        require_vault_cloud(
            KeyVaultSecretId.parse(str(request.credential_secret_uri)), request.azure_cloud
        )


REPLACE_KEY_REASON = (
    "MOSAIC doesn't keep keys for Azure Government gateways, so it has none to replace. Store the "
    "new key as a new version of the secret in your Azure Government Key Vault, and API Management "
    "reads it from there."
)
KEY_CHECK_REASON = (
    "Azure Government gateways reach Azure model endpoints with their managed identity, so MOSAIC "
    "doesn't check a key for this one. Remove the endpoint and register it by ARM resource ID."
)


# -- checking a key without reading it ------------------------------------------------------------


class SecretPresence(StrEnum):
    """What Azure Resource Manager said about a secret, which never includes its value."""

    PRESENT = "present"
    DISABLED = "disabled"
    MISSING = "missing"
    UNKNOWN = "unknown"


def government_key_access(
    secret: KeyVaultSecretId | None,
    *,
    vault_found: bool,
    presence: SecretPresence,
    provider: str = "AWS",
) -> tuple[EndpointAccess, ModelEndpointStatus]:
    """What MOSAIC knows about a Government endpoint's key, never claiming to have read it."""

    if secret is None:
        return _access(
            "MOSAIC doesn't know which Key Vault secret holds this endpoint's API key. Set its Key "
            "Vault secret URI.",
            ModelEndpointStatus.DEGRADED,
        )
    vault = secret.vault_name
    if not vault_found:
        return _access(
            f"MOSAIC can't find Key Vault {vault} in the subscriptions its Azure Government "
            "connection can read, so it can't check that the key is there. This isn't a denial: "
            "Reader on the vault lets MOSAIC check."
        )
    if presence == SecretPresence.MISSING:
        return _access(
            f"Key Vault {vault} has no secret named {secret.secret_name}. Store the key there, or "
            "set the endpoint's secret URI.",
            ModelEndpointStatus.DEGRADED,
            AccessEvaluation.PROBE,
        )
    if presence == SecretPresence.DISABLED:
        return _access(
            f"The secret {secret.secret_name} in Key Vault {vault} is disabled, so API Management "
            "can't read the key from it. Enable it, or set the endpoint's secret URI.",
            ModelEndpointStatus.DEGRADED,
            AccessEvaluation.PROBE,
        )
    if presence == SecretPresence.UNKNOWN:
        return _access(
            f"MOSAIC found Key Vault {vault} but couldn't check that the secret is in it. This "
            "isn't a denial: Reader on the vault lets MOSAIC check."
        )
    return _access(
        f"The secret is in Key Vault {vault}. MOSAIC doesn't read keys kept in Azure Government, "
        f"or send keys to {provider}, so an authorized gateway request is what tells whether "
        f"{provider} accepts it."
    )


def _access(
    message: str,
    status: ModelEndpointStatus = ModelEndpointStatus.PENDING,
    evaluation: AccessEvaluation = AccessEvaluation.NOT_EVALUATED,
) -> tuple[EndpointAccess, ModelEndpointStatus]:
    return EndpointAccess(can_read=False, evaluation=evaluation, message=message), status


# -- what an administrator is told ----------------------------------------------------------------


def endpoint_region(endpoint: ModelEndpoint) -> str | None:
    """The AWS region of a recognized Bedrock host, or None for any other host."""

    return bedrock_region(urlsplit(str(endpoint.endpoint)).hostname)


def leaves_government_notice(region: str | None, *, in_region: bool = False) -> str:
    """Where a Government gateway's requests go in AWS, said before anything is applied.

    An endpoint's region is where requests enter AWS. It's also where they're processed only for a
    model known to run in that region, which is what ``in_region`` says. With a cross-region
    inference profile, AWS may process them in other regions.
    """

    if region is not None and region.startswith(GOVCLOUD_REGION_PREFIX):
        check = "Check that both authorizations cover your data."
        if in_region:
            return (
                "Requests leave Azure Government. AWS processes prompts and responses in AWS "
                f"GovCloud (US), in {region}. {check}"
            )
        return (
            f"Requests leave Azure Government for AWS GovCloud (US), entering it in {region}. "
            f"{_cross_region('us-gov.')} {check}"
        )
    where = f" ({region})" if region else ""
    processed = (
        "AWS processes prompts and responses there."
        if in_region
        else _cross_region("us. or global.")
    )
    return (
        f"Requests leave Azure Government for a commercial AWS region{where}, which is not AWS "
        f"GovCloud. {processed} Check that this is allowed for your data."
    )


def _cross_region(prefixes: str) -> str:
    return (
        f"With a cross-region model ID, such as one that starts with {prefixes}, AWS may process "
        "prompts and responses in other regions too."
    )


CALL_LIMITS_ONLY = (
    "This gateway can limit calls but not tokens for Claude, because Azure Government has no v2 "
    "tier. If its logs carry no token counts either, token use is unknown here, not zero."
)


def key_holder(endpoint: ModelEndpoint) -> str:
    """Who accepts or refuses an endpoint's key, as a sentence names them."""

    if endpoint.is_bedrock():
        return "AWS"
    if endpoint.is_anthropic_api():
        return "Anthropic"
    return "OpenAI" if endpoint.is_openai_api() else "the provider"


def provider_leaves_government_notice(endpoint: ModelEndpoint) -> str:
    """Where a Government gateway's requests go, for any provider outside Azure.

    An OpenAI-compatible host can be anywhere, Azure Government included, so MOSAIC says it can't
    tell rather than claiming to know.
    """

    if endpoint.is_bedrock():
        return leaves_government_notice(endpoint_region(endpoint))
    allowed = "Check that this is allowed for your data."
    if endpoint.is_anthropic_api() or endpoint.is_openai_api():
        service = ANTHROPIC_LABEL if endpoint.is_anthropic_api() else OPENAI_LABEL
        return (
            f"Requests leave Azure Government for the {service}. {key_holder(endpoint)} processes "
            "prompts and responses outside Azure, where Azure Government's authorizations don't "
            f"cover them. {allowed}"
        )
    return (
        f"Requests go to {urlsplit(str(endpoint.endpoint)).hostname}. MOSAIC can't tell where that "
        "server runs, so assume prompts and responses leave Azure Government unless you know "
        f"otherwise. {allowed}"
    )


def government_provider_notes(endpoint: ModelEndpoint) -> tuple[str, ...]:
    """What a Government endpoint's own page says about it, for any provider outside Azure."""

    if endpoint.is_bedrock():
        return government_endpoint_notes(endpoint_region(endpoint))
    holder = key_holder(endpoint)
    return (
        provider_leaves_government_notice(endpoint),
        "The API key is in your Azure Government Key Vault. MOSAIC stores only the secret's "
        "identifier and never reads the key. API Management reads it from Key Vault itself.",
        f"MOSAIC doesn't send the key to {holder} to check it, so an authorized gateway request is "
        f"what tells whether {holder} accepts it.",
        "Models are declared by their exact ID. Declaring one doesn't prove it's available.",
    )


def government_standalone_notes(model: str) -> tuple[str, ...]:
    """What a Government publication's review says about its Bedrock route."""

    contract = standalone_contract(model)
    return (
        leaves_government_notice(contract.region, in_region=True),
        "The API key stays in your Azure Government Key Vault. MOSAIC never reads it, and doesn't "
        "renew it. AWS recommends short-term keys for production. API Management may take four "
        "hours to refresh a rotated secret.",
        "MOSAIC has not verified AWS accepts the key or model access. Registration and Apply do "
        "not invoke AWS. A usable connection needs an applied grant and valid upstream access.",
        CALL_LIMITS_ONLY,
        "This route replaces the inherited default backend forward with one unbuffered forward "
        "and never follows redirects. Custom inherited policies require separate reconciliation.",
    )


def government_endpoint_notes(region: str | None) -> tuple[str, ...]:
    """What a Government Bedrock endpoint's own page says about it."""

    supported = " and ".join(
        f"{item.display_name} on Mantle in {item.region}" for item in reversed(STANDALONE_CONTRACTS)
    )
    return (
        leaves_government_notice(region),
        "The API key is in your Azure Government Key Vault. MOSAIC stores only the secret's "
        "identifier and never reads the key. API Management reads it from Key Vault itself.",
        "MOSAIC doesn't send the key to AWS to check it, so an authorized gateway request is what "
        "tells whether AWS accepts it.",
        "A Bedrock API key can't list models, so model IDs are declared. Any of them can serve a "
        f"model pool. Standalone governed publication is limited to {supported}.",
    )
