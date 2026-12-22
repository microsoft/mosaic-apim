"""AWS Bedrock behind an Azure Government gateway (ADR 0041).

A Government gateway reaches an Azure backend with its own managed identity, never with a key.
Bedrock is the one exception: it isn't an Azure resource, so there's no identity to use and no
Azure cloud to compare, except the one its key is kept in. That key's vault decides which cloud's
gateways may call the endpoint, so the rule that a gateway and its backend share a cloud stays as
it is for every provider.

Everything that differs for Bedrock on Government is here: which keys are allowed, which vault they
may be in, which models can be published on their own, how a key is checked without being read, and
what an administrator is told about where requests go. Requests leaving Azure Government is
something MOSAIC says plainly in the review, and not something it refuses.
"""

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

from mosaic_api.clouds import AzureCloud, cloud_profile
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
    bedrock_region,
    gateway_tier,
)
from mosaic_api.errors import ValidationError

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


def key_allowed_on_government(provider: str, api_shape: str | None) -> bool:
    """Whether a Government gateway may send this kind of backend a key from Key Vault."""

    return provider == ModelProvider.AWS_BEDROCK and api_shape == ApiShape.ANTHROPIC_MESSAGES


def government_key_refused(gateway: Gateway, endpoint: ModelEndpoint) -> bool:
    """Whether a Government gateway must refuse an endpoint because of how it's reached.

    True for every endpoint reached with a key except a recognized Bedrock host, whatever its
    provider says, and for a Bedrock record that has no key. False for an endpoint reached with the
    gateway's identity, and for every Commercial gateway.
    """

    if gateway.azure_cloud != "government":
        return False
    if not (endpoint.uses_backend_key() or endpoint.is_bedrock()):
        return False
    return not (endpoint.uses_backend_key() and endpoint.is_bedrock() and endpoint_region(endpoint))


def government_key_backends(backends: Iterable[tuple[str, str]]) -> frozenset[str]:
    """Of a pool's backends, each a name and a URL, those a Government policy may send a key."""

    return frozenset(name for name, url in backends if bedrock_region(urlsplit(url).hostname))


def pool_keys_refused(shape: str, keyed: Collection[str], allowed: Collection[str]) -> bool:
    """Whether a Government pool policy would send a key it mustn't."""

    return bool(keyed) and (
        shape != ApiShape.ANTHROPIC_MESSAGES or any(name not in allowed for name in keyed)
    )


def vault_cloud_reason(secret: KeyVaultSecretId, azure_cloud: AzureCloud) -> str | None:
    """Why a secret's vault can't hold a Bedrock key for this cloud's gateways, or None.

    A gateway's identity exists in one Azure cloud, and so does a vault. This is what makes an
    endpoint's Azure cloud mean something for a backend that isn't in Azure.
    """

    suffix = cloud_profile(azure_cloud).key_vault_suffix
    if secret.vault_host.endswith(suffix):
        return None
    where = "an Azure Government" if azure_cloud == "government" else "a commercial Azure"
    return (
        f"Key Vault {secret.vault_name} is in another Azure cloud, where this endpoint's gateways "
        f"can't read it. Keep the Bedrock API key in {where} Key Vault, whose address ends in "
        f"{suffix}."
    )


def require_vault_cloud(secret: KeyVaultSecretId, azure_cloud: AzureCloud) -> None:
    if reason := vault_cloud_reason(secret, azure_cloud):
        raise ValidationError(reason, details={"reason": "keyVaultInAnotherCloud"})


def require_government_registration(request: ModelEndpointCreate) -> None:
    """Refuse a Government endpoint registered by URL, unless it's Bedrock with its key's URI."""

    if request.provider != ModelProvider.AWS_BEDROCK:
        raise ValidationError(
            "Azure Government model endpoints are registered by ARM resource ID, so the gateway "
            "uses its managed identity. Only AWS Bedrock is registered by URL with a key there."
        )
    if request.api_key is not None:
        raise ValidationError(
            "MOSAIC's own Key Vault is in commercial Azure, so it won't keep a key for an Azure "
            "Government gateway. Store the Bedrock API key in an Azure Government Key Vault "
            "yourself, and give MOSAIC that secret's URI."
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
    secret: KeyVaultSecretId | None, *, vault_found: bool, presence: SecretPresence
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
        "or send keys to AWS, so an authorized gateway request is what tells whether AWS accepts "
        "it."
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
