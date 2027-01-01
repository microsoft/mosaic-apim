"""A sign-in rule at Anthropic is for billing or for gateways, never for both (ADR 0055).

The rule MOSAIC reads billing figures with gives tokens that manage the whole Anthropic
organization, so no gateway may sign in with it. Whoever saves a rule holds ``rule_lease``, asks
here first, and saves inside what the lease gives. A billing connection asks again each time before
it signs in, and so do a model's review and Apply. Those need no lease: their endpoint is already
saved, so a connection that's being saved sees its rule.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from mosaic_api.errors import ConflictError, UpstreamError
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
# The names of a tenant's billing connections that sign in with a rule.
BillingRuleUsers = Callable[[str, str], Awaitable[list[str]]]
# What to do about it before an endpoint is saved, and the part that's the same ever after: a saved
# endpoint keeps its rule.
NEEDS_A_RULE = "Create a rule for this endpoint."
# The scope goes first. MOSAIC can't read a rule. So once billing has left one that still manages
# the organization, nothing here stops a gateway from being published with it.
SCOPE_FIRST = "first take the org:admin scope off this rule in the Claude Console, and only then"
FREE_THE_RULE = (
    f"{SCOPE_FIRST} give every billing connection that uses it another rule or delete the "
    "connection. Billing loses nothing by that order, because it already can't use a rule that an "
    "endpoint has. After both steps,"
)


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


async def refuse_billing_rule(
    find: BillingRuleUsers | None, tenant_id: str, rule_id: str, *, instead: str, **details: str
) -> None:
    """Raise if a gateway would sign in with a rule that MOSAIC reads billing figures with."""

    names = await find(tenant_id, rule_id) if find is not None else []
    if names:
        *others, last = names
        who = (
            f"The billing connections {', '.join(others)} and {last} sign in"
            if others
            else f"The billing connection {last} signs in"
        )
        raise ConflictError(
            f"{who} with this rule, which can manage the whole Anthropic organization. "
            f"A gateway must never have it. {instead}",
            details={**details, "reason": "ruleInUse"},
        )


async def billing_connections_with_rule(
    pricing: PricingRepository, tenant_id: str, rule_id: str
) -> list[str]:
    """The names of the billing connections that sign in with this rule. Several can share one."""

    return [
        connection.name
        for connection in await pricing.list_anthropic_billing_connections(tenant_id)
        if same_rule(connection.sign_in.rule_id, rule_id)
    ]
