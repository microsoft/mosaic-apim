"""Which gateways a provider accepts without a key, where only the customer can say.

Anthropic and OpenAI both decide from a record the customer makes with them, which names the
gateway's Azure identity. Reading that record takes a credential that manages the customer's whole
organization, so MOSAIC doesn't hold one. The administrator ticks each gateway instead, and MOSAIC
holds them to the identity it had when they did. Each provider module supplies its own words.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from mosaic_api.domain import CoveredGateway, Gateway, GatewayTier, ModelEndpoint, gateway_tier
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.integrations.token_exchange import NO_CACHE_MESSAGE


@dataclass(frozen=True)
class SignInWords:
    """How one provider's refusals name it, its record of who may sign in, and what to do."""

    provider: str
    # Completes "it can't tell whether ... covers it".
    record: str
    # Completes "doesn't list this gateway as ...".
    listed_as: str
    # What to do with an object ID at the provider. ``{}`` is the ID, as the sentence names it.
    use: str
    # What to do in MOSAIC once that's done.
    tick: str = "tick the gateway on the endpoint"


def no_model_list(words: SignInWords) -> str:
    """Why syncing an endpoint without a key finds nothing, and what to do instead."""

    return (
        f"This endpoint has no key, so MOSAIC can't read {words.provider}'s model list. Declare "
        "the model IDs to serve instead."
    )


def no_key_to_replace(words: SignInWords) -> str:
    """Why an endpoint without a key takes none, and what to do instead."""

    return (
        f"This endpoint has no key to replace: the gateway signs in to {words.provider} with its "
        f"own Azure identity. To use a key, register {words.provider} again as another endpoint."
    )


def sign_in_identity(gateway: Gateway, words: SignInWords) -> str:
    """The object ID a gateway shows a provider, or why it has none, as a ``ValidationError``.

    The policy names no identity, so API Management uses the system-assigned one. MOSAIC may have
    read another: a gateway that has only user-assigned identities can't sign in here.
    """

    capabilities = gateway.capabilities
    details = {"gatewayId": gateway.id}
    if gateway_tier(capabilities.sku_name) == GatewayTier.CONSUMPTION:
        raise ValidationError(
            f"{gateway.name}: {NO_CACHE_MESSAGE}", details={**details, "reason": "noTokenCache"}
        )
    if capabilities.principal_id and capabilities.principal_system_assigned:
        return capabilities.principal_id
    read = capabilities.identity_observed and (
        not capabilities.principal_id or capabilities.principal_system_assigned is not None
    )
    raise ValidationError(
        f"The gateway signs in to {words.provider} with its system-assigned managed identity, and "
        f"{gateway.name} has none. Turn it on and re-run the gateway's access check first."
        if read
        else f"MOSAIC hasn't read {gateway.name}'s identity yet, so it can't tell whether "
        f"{words.record} covers it. Re-run the gateway's access check first.",
        details={**details, "reason": "gatewayIdentityUnknown"},
    )


def require_seen_identity(gateway: Gateway, ticked: CoveredGateway, words: SignInWords) -> None:
    """Refuse a tick for an object ID that isn't the one MOSAIC has read.

    The administrator copied what they were shown to the provider. If the gateway has another
    identity by now, they'd be told it's covered when it isn't.
    """

    identity = sign_in_identity(gateway, words)
    if identity.casefold() != ticked.object_id.casefold():
        raise ConflictError(
            f"{gateway.name}'s identity has changed. Its object ID is now {identity}. "
            f"{words.use.format('that')}, then tick the gateway again.",
            details={
                "gatewayId": gateway.id, "objectId": identity, "reason": "gatewayIdentityChanged",
            },
        )


def require_ticked_gateway(
    endpoint: ModelEndpoint,
    gateway: Gateway,
    ticked: Sequence[CoveredGateway],
    words: SignInWords,
) -> None:
    """Refuse a gateway the administrator hasn't said the provider accepts.

    The identity has to be the one they ticked: a gateway that got a new one no longer matches what
    they set up at the provider.
    """

    identity = sign_in_identity(gateway, words)
    details = {"modelEndpointId": endpoint.id, "gatewayId": gateway.id, "objectId": identity}
    saved = next((item for item in ticked if item.gateway_id == gateway.id), None)
    if saved is None:
        raise ConflictError(
            f"{endpoint.name} doesn't list {gateway.name} as {words.listed_as}. "
            f"{words.use.format(f'object ID {identity}')}, then {words.tick}.",
            details={**details, "reason": "gatewayNotCovered"},
        )
    if saved.object_id.casefold() != identity.casefold():
        raise ConflictError(
            f"{gateway.name}'s identity changed after it was ticked on {endpoint.name}. "
            f"{words.use.format(f'its new object ID {identity}')} and re-run the gateway's "
            "access check. Then tick the gateway on the endpoint again.",
            details={**details, "reason": "gatewayIdentityChanged"},
        )
