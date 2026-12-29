"""A sign-in rule at Anthropic is for billing or for gateways, never for both (ADR 0055).

The rule MOSAIC reads billing figures with gives tokens that manage the whole Anthropic
organization, so no gateway may sign in with it. Whoever saves a rule asks here first, and holds
``RULE_SCOPE`` until it's saved. A billing connection asks again each time before it signs in.
"""

from mosaic_api.repositories.base import ModelEndpointRepository, PricingRepository

RULE_SCOPE = "anthropic-sign-in-rules"
RULE_BUSY = "MOSAIC is saving another Anthropic sign-in rule. Try again in a moment."


def same_rule(one: str, other: str) -> bool:
    return one.strip().casefold() == other.strip().casefold()


async def endpoint_with_rule(
    endpoints: ModelEndpointRepository, tenant_id: str, rule_id: str
) -> str | None:
    """The name of an endpoint whose gateways sign in with this rule."""

    for endpoint in await endpoints.list_endpoints(tenant_id):
        federation = endpoint.anthropic.federation if endpoint.anthropic is not None else None
        if federation is not None and same_rule(federation.rule_id, rule_id):
            return endpoint.name
    return None


async def billing_connection_with_rule(
    pricing: PricingRepository, tenant_id: str, rule_id: str
) -> str | None:
    """The name of a billing connection that signs in with this rule."""

    for connection in await pricing.list_anthropic_billing_connections(tenant_id):
        if same_rule(connection.sign_in.rule_id, rule_id):
            return connection.name
    return None
