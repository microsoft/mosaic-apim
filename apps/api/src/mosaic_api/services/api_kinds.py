"""One kind for each API: a model, an MCP server, or an ordinary API, never two. See ADR 0054.

Two records for one API would let two sets of grants, limits and usage describe the same calls.
"""

import asyncio
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass

from mosaic_api.domain import (
    MCP_METADATA_API_NAME,
    McpPublication,
    Publication,
    PublicationStatus,
    PublishedResourceKind,
)
from mosaic_api.errors import ConflictError
from mosaic_api.governed_apis import GovernedAs
from mosaic_api.model_pools import ModelPool
from mosaic_api.repositories import GatewayRepository
from mosaic_api.services.model_access import LEASED_WRITE_SECONDS, keep_lease, scope_lease

_KIND_LABELS: dict[GovernedAs, str] = {
    "api": "an API",
    "modelApi": "a model",
    "mcpServer": "an MCP server",
}


@dataclass(frozen=True)
class ApiKindsLease:
    """The right to record what the APIs on one gateway are governed as."""

    repository: GatewayRepository
    tenant_id: str
    scope: str
    owner: str

    @asynccontextmanager
    async def write(self) -> AsyncIterator[None]:
        """Make one write only while the lease is certainly held.

        The lease is renewed first, and the write gives up before the renewed lease can run out.
        So a holder that stalled can't record a kind over what the next one decided.
        """

        await keep_lease(self.repository, self.tenant_id, self.scope, self.owner)
        try:
            async with asyncio.timeout(LEASED_WRITE_SECONDS):
                yield
        except TimeoutError as error:
            raise ConflictError(
                "This took too long, so MOSAIC stopped. Reload to see what was saved, then try "
                "again.",
                details={"scope": self.scope},
            ) from error


@asynccontextmanager
async def api_kinds_lease(
    repository: GatewayRepository, tenant_id: str, gateway_id: str
) -> AsyncIterator[ApiKindsLease]:
    """Held while an API's kind is checked and recorded, so two people can't file it as two.

    Removing the gateway holds it too, so no record outlives the gateway. Take it last, after any
    publication lock. Check inside it, and make each write inside :meth:`ApiKindsLease.write`.
    """

    scope = f"apiKinds:{gateway_id}"
    async with scope_lease(
        repository,
        tenant_id,
        scope,
        busy_message=(
            "Someone else is changing which APIs MOSAIC governs on this gateway. Try again in a "
            "moment."
        ),
    ) as owner:
        yield ApiKindsLease(repository, tenant_id, scope, owner)


async def governed_kinds(
    repository: GatewayRepository, tenant_id: str, gateway_id: str
) -> dict[str, list[GovernedAs]]:
    """Every kind each API on a gateway is governed as, by its case-folded name.

    More than one only when both records are older than the rule. A draft MCP publication has a
    server record before anything is on the gateway, and may never be applied. It doesn't govern
    the API that has its name, which MOSAIC wouldn't publish over. A server someone imported
    counts, even when a draft points at it.
    """

    drafts = {
        publication.id
        for publication in await repository.list_mcp_publications(tenant_id, gateway_id=gateway_id)
        if not _unsettled(publication) and not publication.has_applied_api()
    }
    models = await repository.list_model_apis(tenant_id, gateway_id=gateway_id)
    servers = await repository.list_mcp_servers(tenant_id, gateway_id=gateway_id)
    apis = await repository.list_governed_apis(tenant_id, gateway_id=gateway_id)
    kinds: dict[str, list[GovernedAs]] = {}
    for model in models:
        kinds.setdefault(model.api_name.casefold(), []).append("modelApi")
    for server in servers:
        if server.imported_from_snapshot_id is not None or server.publication_id not in drafts:
            kinds.setdefault(server.api_name.casefold(), []).append("mcpServer")
    for api in apis:
        kinds.setdefault(api.api_name.casefold(), []).append("api")
    return kinds


def _unsettled(owner: Publication | McpPublication | ModelPool) -> bool:
    """Whether an apply is running or its outcome is unknown, so its record may be behind."""

    return owner.status == PublicationStatus.APPLYING or owner.access_state in {
        "applying",
        "unknown",
    }


async def mosaic_api_names(
    repository: GatewayRepository, tenant_id: str, gateway_id: str
) -> set[str]:
    """The case-folded names of the APIs MOSAIC created on a gateway, or may have.

    From what each apply recorded, never from a name that looks like MOSAIC's. An apply records an
    API once it exists, so one that's running, or whose outcome is unknown, also counts by the
    names it would create. For any other, the record is complete.
    """

    owners: list[Publication | McpPublication | ModelPool] = [
        *await repository.list_publications(tenant_id, gateway_id=gateway_id),
        *await repository.list_mcp_publications(tenant_id, gateway_id=gateway_id),
        *await repository.list_model_pools(tenant_id, gateway_id=gateway_id),
    ]
    names: set[str] = set()
    for owner in owners:
        created = {
            resource.name.casefold()
            for resource in owner.created_resources()
            if resource.kind == PublishedResourceKind.API
        }
        names |= created
        if _unsettled(owner):
            names.add(owner.api_name.casefold())
            # A publication from before the shared metadata API keeps one of its own (ADR 0017).
            if (
                isinstance(owner, McpPublication)
                and owner.metadata_api_name.casefold() not in created
            ):
                names.add(MCP_METADATA_API_NAME)
    return names


def refuse_other_kinds(
    names: Iterable[str], kinds: Mapping[str, list[GovernedAs]], wanted: GovernedAs
) -> None:
    """Refuse the whole request when any API in it is governed as something else."""

    taken = [
        (name, kind)
        for name in names
        for kind in kinds.get(name.casefold(), [])
        if kind != wanted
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
