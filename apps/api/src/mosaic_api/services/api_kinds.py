"""One kind for each API: a model, an MCP server, or an ordinary API, never two. See ADR 0054.

Two records for one API would let two sets of grants, limits and usage describe the same calls.
"""

from collections.abc import Iterable
from contextlib import AbstractAsyncContextManager

from mosaic_api.domain import McpPublication, Publication, PublishedResourceKind
from mosaic_api.errors import ConflictError
from mosaic_api.governed_apis import GovernedAs
from mosaic_api.model_pools import ModelPool
from mosaic_api.repositories import GatewayRepository
from mosaic_api.services.model_access import scope_lease

_KIND_LABELS: dict[GovernedAs, str] = {
    "api": "an API",
    "modelApi": "a model",
    "mcpServer": "an MCP server",
}


def api_kinds_lease(
    repository: GatewayRepository, tenant_id: str, gateway_id: str
) -> AbstractAsyncContextManager[str]:
    """Held while an API's kind is checked and recorded, so two people can't file it as two."""

    return scope_lease(
        repository,
        tenant_id,
        f"apiKinds:{gateway_id}",
        busy_message=(
            "Someone else is changing which APIs MOSAIC governs on this gateway. Try again in a "
            "moment."
        ),
    )


async def governed_kinds(
    repository: GatewayRepository, tenant_id: str, gateway_id: str
) -> dict[str, GovernedAs]:
    """What each API on a gateway is governed as, by its case-folded name."""

    models = await repository.list_model_apis(tenant_id, gateway_id=gateway_id)
    servers = await repository.list_mcp_servers(tenant_id, gateway_id=gateway_id)
    apis = await repository.list_governed_apis(tenant_id, gateway_id=gateway_id)
    kinds: dict[str, GovernedAs] = {item.api_name.casefold(): "modelApi" for item in models}
    kinds.update({item.api_name.casefold(): "mcpServer" for item in servers})
    kinds.update({item.api_name.casefold(): "api" for item in apis})
    return kinds


async def mosaic_api_names(
    repository: GatewayRepository, tenant_id: str, gateway_id: str
) -> set[str]:
    """The case-folded names of the APIs MOSAIC created on a gateway.

    From what each apply recorded, never from a name that looks like MOSAIC's.
    """

    owners: list[Publication | McpPublication | ModelPool] = [
        *await repository.list_publications(tenant_id, gateway_id=gateway_id),
        *await repository.list_mcp_publications(tenant_id, gateway_id=gateway_id),
        *await repository.list_model_pools(tenant_id, gateway_id=gateway_id),
    ]
    return {
        resource.name.casefold()
        for owner in owners
        for resource in owner.resources
        if resource.kind == PublishedResourceKind.API and resource.created_by_mosaic
    }


def refuse_other_kinds(
    names: Iterable[str], kinds: dict[str, GovernedAs], wanted: GovernedAs
) -> None:
    """Refuse the whole request when any API in it is governed as something else."""

    taken = [
        (name, kind)
        for name in names
        if (kind := kinds.get(name.casefold())) is not None and kind != wanted
    ]
    if not taken:
        return
    described = "; ".join(
        f"{name} is already governed as {_KIND_LABELS[kind]}" for name, kind in taken
    )
    raise ConflictError(
        f"{described}. An API is governed as one kind only. Remove the record it has now before "
        "you file it as another kind.",
        details={
            "reason": "governedAsAnotherKind",
            "apis": [{"apiName": name, "governedAs": kind} for name, kind in taken],
        },
    )
