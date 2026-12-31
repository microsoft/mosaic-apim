"""A sign-in rule at Anthropic is for billing or for gateways, never for both (ADR 0055).

The rule MOSAIC reads billing figures with gives tokens that manage the whole Anthropic
organization, so no gateway may sign in with it. Whoever saves a rule holds ``rule_lease``, asks
here first, and saves inside what the lease gives. A billing connection asks again each time before
it signs in.
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from mosaic_api.errors import UpstreamError
from mosaic_api.repositories.base import (
    GatewayRepository,
    ModelEndpointRepository,
    PricingRepository,
)
from mosaic_api.services.model_access import LEASED_WRITE_SECONDS, keep_lease, scope_lease

RULE_SCOPE = "anthropic-sign-in-rules"
RULE_BUSY = "MOSAIC is saving another Anthropic sign-in rule. Try again in a moment."
# Around a save. ``nullcontext`` is one that guards nothing.
Saving = Callable[[], AbstractAsyncContextManager[None]]


@asynccontextmanager
async def bounded_save() -> AsyncIterator[None]:
    """Around a save, with a lease or without: a stalled one is given up, and that's said."""

    try:
        async with asyncio.timeout(LEASED_WRITE_SECONDS):
            yield
    except TimeoutError:
        raise UpstreamError(
            "MOSAIC couldn't tell whether this was saved. Reload the page before you try again."
        ) from None


@asynccontextmanager
async def rule_lease(gateways: GatewayRepository, tenant_id: str) -> AsyncIterator[Saving]:
    """Held while a rule is looked for and saved, so the other side can't save it in between.

    The look can outlast the lease. So a save goes inside what this gives: the lease is renewed
    first, which fails if it ran out, and the save is given up before the renewed one can.
    """

    async with scope_lease(gateways, tenant_id, RULE_SCOPE, busy_message=RULE_BUSY) as owner:

        @asynccontextmanager
        async def saving() -> AsyncIterator[None]:
            await keep_lease(gateways, tenant_id, RULE_SCOPE, owner)
            async with bounded_save():
                yield

        yield saving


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
