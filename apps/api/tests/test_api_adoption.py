"""Governing an ordinary API: adopt it, describe it, and forget it again. See ADR 0054.

Two rules carry this file. Nothing here reaches API Management, whatever mode the gateway is in,
and an API is governed as one kind only.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from copy import deepcopy
from datetime import timedelta
from typing import Any, cast

import pytest
from apim_double import CONTRIBUTOR_PERMISSIONS, RESOURCE_ID, FakeApim
from azure.cosmos import exceptions
from azure.cosmos.aio import CosmosClient
from conftest import build_gateway_service
from fastapi.testclient import TestClient
from mosaic_api.approvals import ApprovalPolicyScope
from mosaic_api.domain import (
    MCP_METADATA_API_NAME,
    AuditEvent,
    CatalogEntryUpdate,
    CatalogVisibility,
    Gateway,
    GatewayCreate,
    GatewaySyncRun,
    GatewaySyncStatus,
    GatewayUpdate,
    ImportRequest,
    ManagementMode,
    McpPublication,
    McpServer,
    ModelApi,
    ModelApiCatalogUpdate,
    ModelProvider,
    Publication,
    PublicationStatus,
    PublishedResource,
    PublishedResourceKind,
    utc_now,
)
from mosaic_api.errors import ConflictError, NotFoundError, ValidationError
from mosaic_api.governed_apis import GovernedApi, GovernedApiUpdate, governed_api_id
from mosaic_api.observed import AiBackendKind, ObservedApi
from mosaic_api.repositories import InMemoryGatewayRepository
from mosaic_api.repositories.cosmos_gateway import CosmosGatewayRepository
from mosaic_api.services import GatewayService, api_kinds, gateways, model_access
from mosaic_api.services.directory import Actor
from mosaic_api.services.governed_apis import GovernedApiService
from pydantic import ValidationError as PydanticValidationError

ACTOR = Actor(object_id="admin-object-id", tenant_id="tenant-test")
OTHER_ACTOR = Actor(object_id="other-admin", tenant_id="tenant-other")
ECHO = ImportRequest(api_names=["echo-api"])


@pytest.fixture
def governed_apis(gateway_repository: InMemoryGatewayRepository) -> GovernedApiService:
    return GovernedApiService(gateway_repository)


async def _synced(service: GatewayService) -> Gateway:
    gateway = await service.register(ACTOR, GatewayCreate(azure_resource_id=RESOURCE_ID))
    await service.sync_now(ACTOR, gateway.id)
    return await service.get_gateway(ACTOR, gateway.id)


def _publication(gateway: Gateway, api_name: str, *, applied: bool) -> Publication:
    return Publication(
        id="publication",
        tenant_id=ACTOR.tenant_id,
        gateway_id=gateway.id,
        model_endpoint_id="endpoint",
        deployment_name="gpt",
        provider=ModelProvider.AZURE_OPENAI,
        display_name="GPT",
        api_name=api_name,
        api_path="gpt",
        backend_name="backend",
        fragment_name="fragment",
        product_name="product",
        subscription_name="subscription",
        shape_version="1",
        resources=_api_resources(api_name) if applied else [],
    )


def _api_resources(*names: str) -> list[PublishedResource]:
    return [
        PublishedResource(
            kind=PublishedResourceKind.API,
            name=name,
            resource_id=f"{RESOURCE_ID}/apis/{name}",
            created_by_mosaic=True,
        )
        for name in names
    ]


# ---------------------------------------------------------------------------
# Adopting
# ---------------------------------------------------------------------------


async def test_an_ordinary_api_is_adopted_from_what_the_sync_observed(
    gateway_service: GatewayService, governed_apis: GovernedApiService
) -> None:
    gateway = await _synced(gateway_service)

    adopted = await governed_apis.adopt(ACTOR, gateway.id, ECHO)

    observed = next(
        api for api in await gateway_service.list_apis(ACTOR, gateway.id) if api.name == "echo-api"
    )
    assert len(adopted) == 1
    record = adopted[0]
    assert record.gateway_id == gateway.id
    assert record.api_name == "echo-api"
    assert record.display_name == observed.display_name
    assert record.path == observed.path
    assert record.operation_count == observed.operation_count
    assert record.product_names == observed.product_names
    assert record.subscription_required == observed.subscription_required
    assert record.visibility == CatalogVisibility.CATALOG
    assert record.adopted_from_snapshot_id == observed.snapshot_id
    assert record.adopted_by == ACTOR.object_id
    assert await governed_apis.list_apis(ACTOR) == [record]


@pytest.mark.parametrize("mode", [ManagementMode.OBSERVE, ManagementMode.MANAGE])
async def test_governing_an_api_never_calls_the_gateway(
    gateway_repository: InMemoryGatewayRepository, mode: ManagementMode
) -> None:
    """The slice's promise: adopt, edit, read, adopt again and remove change nothing in Azure.

    Counting every call, not only writes, also shows that MOSAIC decides from what a sync already
    read.
    """

    fake = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    gateway_service = build_gateway_service(fake, gateway_repository)
    governed = GovernedApiService(gateway_repository)
    gateway = await _synced(gateway_service)
    gateway = await gateway_service.update(ACTOR, gateway.id, GatewayUpdate(management_mode=mode))
    assert gateway.management_mode == mode
    calls = len(fake.http_calls)

    await governed.list_candidates(ACTOR, gateway.id)
    record = (await governed.adopt(ACTOR, gateway.id, ECHO))[0]
    await governed.update(ACTOR, record.id, GovernedApiUpdate(summary="Echoes a request"))
    await governed.get_api(ACTOR, record.id)
    await governed.adopt(ACTOR, gateway.id, ECHO)
    await governed.remove(ACTOR, record.id)

    assert fake.writes == []
    assert fake.http_calls[calls:] == []


async def test_adopting_again_refreshes_the_api_and_keeps_what_people_wrote(
    gateway_service: GatewayService,
    governed_apis: GovernedApiService,
    gateway_repository: InMemoryGatewayRepository,
) -> None:
    gateway = await _synced(gateway_service)
    first = (await governed_apis.adopt(ACTOR, gateway.id, ECHO))[0]
    await governed_apis.update(
        ACTOR,
        first.id,
        GovernedApiUpdate(
            summary="Echoes a request",
            visibility=CatalogVisibility.PRIVATE,
            owning_team="Integration",
            contact_url="mailto:integration@example.com",
        ),
    )
    observed = next(
        item
        for item in await gateway_service.list_apis(ACTOR, gateway.id)
        if item.name == "echo-api"
    )
    gateway_repository.observed[observed.id] = observed.model_copy(update={"path": "echo/v2"})

    again = (await governed_apis.adopt(ACTOR, gateway.id, ECHO))[0]

    assert again.id == first.id
    assert again.created_at == first.created_at
    assert again.path == "echo/v2"
    assert again.summary == "Echoes a request"
    assert again.visibility == CatalogVisibility.PRIVATE
    assert again.owning_team == "Integration"
    assert again.contact_url == "mailto:integration@example.com"
    assert len(await governed_apis.list_apis(ACTOR, gateway.id)) == 1


async def test_one_unknown_name_adopts_nothing(
    gateway_service: GatewayService, governed_apis: GovernedApiService
) -> None:
    gateway = await _synced(gateway_service)

    with pytest.raises(ValidationError) as refused:
        await governed_apis.adopt(
            ACTOR, gateway.id, ImportRequest(api_names=["echo-api", "invented"])
        )

    assert refused.value.details["unknown"] == ["invented"]
    assert await governed_apis.list_apis(ACTOR) == []


async def test_a_gateway_is_synced_before_anything_is_adopted(
    gateway_service: GatewayService, governed_apis: GovernedApiService
) -> None:
    gateway = await gateway_service.register(ACTOR, GatewayCreate(azure_resource_id=RESOURCE_ID))

    with pytest.raises(ValidationError, match="Synchronise this gateway"):
        await governed_apis.adopt(ACTOR, gateway.id, ECHO)


# ---------------------------------------------------------------------------
# One kind for each API
# ---------------------------------------------------------------------------


async def test_candidates_are_the_ordinary_apis_and_say_what_each_is_governed_as(
    gateway_service: GatewayService, governed_apis: GovernedApiService
) -> None:
    gateway = await _synced(gateway_service)
    await governed_apis.adopt(ACTOR, gateway.id, ECHO)
    await gateway_service.import_model_apis(
        ACTOR, gateway.id, ImportRequest(api_names=["chat-api"])
    )

    result = await governed_apis.list_candidates(ACTOR, gateway.id)

    # The gateway's MCP servers are APIs to API Management, and they have their own section.
    assert {item.api_name: item.governed_as for item in result.candidates} == {
        "chat-api": "modelApi",
        "echo-api": "api",
    }
    by_name = {item.api_name: item for item in result.candidates}
    assert by_name["chat-api"].ai_kind == AiBackendKind.AZURE_OPENAI
    assert by_name["echo-api"].ai_kind == AiBackendKind.NONE
    assert result.snapshot_id
    assert result.last_synced_at == gateway.last_synced_at


async def test_an_api_governed_as_a_model_is_not_adopted_as_an_api(
    gateway_service: GatewayService, governed_apis: GovernedApiService
) -> None:
    gateway = await _synced(gateway_service)
    await gateway_service.import_model_apis(ACTOR, gateway.id, ECHO)

    with pytest.raises(ConflictError, match="echo-api is already governed as a model") as refused:
        await governed_apis.adopt(
            ACTOR, gateway.id, ImportRequest(api_names=["chat-api", "echo-api"])
        )

    assert refused.value.details == {
        "reason": "governedAsAnotherKind",
        "apis": [{"apiName": "echo-api", "governedAs": "modelApi"}],
    }
    assert await governed_apis.list_apis(ACTOR) == []


async def test_an_api_governed_as_an_api_is_not_imported_as_a_model(
    gateway_service: GatewayService, governed_apis: GovernedApiService
) -> None:
    gateway = await _synced(gateway_service)
    await governed_apis.adopt(ACTOR, gateway.id, ECHO)

    with pytest.raises(ConflictError, match="echo-api is already governed as an API") as refused:
        await gateway_service.import_model_apis(
            ACTOR, gateway.id, ImportRequest(api_names=["chat-api", "echo-api"])
        )

    assert refused.value.details == {
        "reason": "governedAsAnotherKind",
        "apis": [{"apiName": "echo-api", "governedAs": "api"}],
    }
    assert await gateway_service.list_model_apis(ACTOR) == []


async def test_a_name_reused_for_an_mcp_server_is_not_governed_twice(
    gateway_service: GatewayService,
    governed_apis: GovernedApiService,
    gateway_repository: InMemoryGatewayRepository,
) -> None:
    """An API can be deleted in Azure and its name reused, so the names can meet across types."""

    gateway = await _synced(gateway_service)
    record = (await governed_apis.adopt(ACTOR, gateway.id, ECHO))[0]
    reused = record.model_copy(
        update={
            "id": governed_api_id(ACTOR.tenant_id, gateway.id, "orders-mcp"),
            "api_name": "orders-mcp",
        }
    )
    gateway_repository.governed_apis[reused.id] = reused

    with pytest.raises(ConflictError, match="orders-mcp is already governed as an API"):
        await gateway_service.import_mcp_servers(
            ACTOR, gateway.id, ImportRequest(api_names=["orders-mcp"])
        )

    server = McpServer(
        id="server",
        tenant_id=ACTOR.tenant_id,
        gateway_id=gateway.id,
        api_name="chat-api",
        display_name="Chat",
        path="chat",
        imported_from_snapshot_id="snapshot",
    )
    gateway_repository.mcp_servers[server.id] = server
    with pytest.raises(ConflictError, match="chat-api is already governed as an MCP server"):
        await governed_apis.adopt(ACTOR, gateway.id, ImportRequest(api_names=["chat-api"]))


async def test_an_api_mosaic_created_is_neither_offered_nor_adopted(
    gateway_service: GatewayService,
    governed_apis: GovernedApiService,
    gateway_repository: InMemoryGatewayRepository,
) -> None:
    gateway = await _synced(gateway_service)
    gateway_repository.publications["publication"] = _publication(
        gateway, "chat-api", applied=True
    )

    offered = await governed_apis.list_candidates(ACTOR, gateway.id)

    assert [item.api_name for item in offered.candidates] == ["echo-api"]
    with pytest.raises(ConflictError, match="MOSAIC created chat-api"):
        await governed_apis.adopt(ACTOR, gateway.id, ImportRequest(api_names=["chat-api"]))


@pytest.mark.parametrize(
    "state",
    [
        {"status": PublicationStatus.APPLYING},
        {"access_state": "applying"},
        {"access_state": "unknown", "status": PublicationStatus.FAILED},
    ],
)
async def test_an_apply_in_flight_or_unconfirmed_may_own_its_api(
    gateway_service: GatewayService,
    governed_apis: GovernedApiService,
    gateway_repository: InMemoryGatewayRepository,
    state: dict[str, Any],
) -> None:
    """What an apply created is recorded after it exists, so a sync can see the API first."""

    gateway = await _synced(gateway_service)
    gateway_repository.publications["publication"] = _publication(
        gateway, "Chat-API", applied=False
    ).model_copy(update=state)

    offered = await governed_apis.list_candidates(ACTOR, gateway.id)

    assert [item.api_name for item in offered.candidates] == ["echo-api"]
    with pytest.raises(ConflictError, match="MOSAIC created chat-api"):
        await governed_apis.adopt(ACTOR, gateway.id, ImportRequest(api_names=["chat-api"]))


async def test_a_leftover_backend_does_not_reserve_the_name_of_an_api(
    gateway_service: GatewayService,
    governed_apis: GovernedApiService,
    gateway_repository: InMemoryGatewayRepository,
) -> None:
    """A failed cleanup is settled: what it recorded says exactly what MOSAIC still owns."""

    gateway = await _synced(gateway_service)
    gateway_repository.publications["publication"] = _publication(
        gateway, "echo-api", applied=False
    ).model_copy(
        update={
            "status": PublicationStatus.FAILED,
            "resources": [
                PublishedResource(
                    kind=PublishedResourceKind.BACKEND,
                    name="backend",
                    resource_id=f"{RESOURCE_ID}/backends/backend",
                    created_by_mosaic=True,
                )
            ],
        }
    )

    assert await governed_apis.adopt(ACTOR, gateway.id, ECHO)


def _mcp_publication(gateway: Gateway, **changes: Any) -> McpPublication:
    return McpPublication(
        id="mcp",
        tenant_id=ACTOR.tenant_id,
        gateway_id=gateway.id,
        mcp_endpoint_id="endpoint",
        display_name="Orders",
        api_name="mosaic-mcp-orders",
        api_path="mosaic/mcp/orders",
        backend_name="backend",
        fragment_name="fragment",
        metadata_api_name="mosaic-mcp-orders-prm",
        mcp_server_id="server",
        **changes,
    )


@pytest.mark.parametrize(
    ("created", "status", "offered"),
    [
        # Its first apply is running, and hasn't recorded the shared API yet.
        ((), PublicationStatus.APPLYING, False),
        # Applied before the shared API existed, so it has a metadata API of its own.
        (("mosaic-mcp-orders", "mosaic-mcp-orders-prm"), PublicationStatus.PUBLISHED, True),
        (("mosaic-mcp-orders", "mosaic-mcp-orders-prm"), PublicationStatus.APPLYING, True),
    ],
    ids=["first apply", "older layout", "older layout applying"],
)
async def test_the_shared_sign_in_api_is_reserved_only_by_a_publication_that_uses_it(
    gateway_service: GatewayService,
    governed_apis: GovernedApiService,
    gateway_repository: InMemoryGatewayRepository,
    created: tuple[str, ...],
    status: PublicationStatus,
    offered: bool,
) -> None:
    gateway = await _synced(gateway_service)
    echo = next(
        item
        for item in await gateway_service.list_apis(ACTOR, gateway.id)
        if item.name == "echo-api"
    )
    gateway_repository.observed["shared"] = echo.model_copy(
        update={"id": "shared", "name": MCP_METADATA_API_NAME, "path": ""}
    )
    gateway_repository.mcp_publications["mcp"] = _mcp_publication(
        gateway, resources=_api_resources(*created), status=status
    )

    candidates = (await governed_apis.list_candidates(ACTOR, gateway.id)).candidates

    assert (MCP_METADATA_API_NAME in {item.api_name for item in candidates}) is offered


async def test_a_name_with_two_records_from_before_the_rule_takes_neither_kind_again(
    gateway_service: GatewayService,
    governed_apis: GovernedApiService,
    gateway_repository: InMemoryGatewayRepository,
) -> None:
    gateway = await _synced(gateway_service)
    await gateway_service.import_model_apis(ACTOR, gateway.id, ECHO)
    await gateway_service.import_mcp_servers(
        ACTOR, gateway.id, ImportRequest(api_names=["orders-mcp"])
    )
    model = next(iter(gateway_repository.model_apis.values()))
    server = next(iter(gateway_repository.mcp_servers.values()))
    gateway_repository.model_apis["second"] = model.model_copy(
        update={"id": "second", "api_name": "orders-mcp"}
    )
    gateway_repository.mcp_servers["second"] = server.model_copy(
        update={"id": "second", "api_name": "echo-api"}
    )

    with pytest.raises(ConflictError, match="echo-api is already governed as an MCP server"):
        await gateway_service.import_model_apis(ACTOR, gateway.id, ECHO)
    with pytest.raises(ConflictError, match="orders-mcp is already governed as a model"):
        await gateway_service.import_mcp_servers(
            ACTOR, gateway.id, ImportRequest(api_names=["orders-mcp"])
        )
    with pytest.raises(ConflictError) as refused:
        await governed_apis.adopt(ACTOR, gateway.id, ECHO)
    assert refused.value.details["apis"] == [
        {"apiName": "echo-api", "governedAs": "modelApi"},
        {"apiName": "echo-api", "governedAs": "mcpServer"},
    ]


async def test_the_shared_mcp_sign_in_api_is_not_offered(
    gateway_service: GatewayService,
    governed_apis: GovernedApiService,
    gateway_repository: InMemoryGatewayRepository,
) -> None:
    gateway = await _synced(gateway_service)
    echo = next(
        item
        for item in await gateway_service.list_apis(ACTOR, gateway.id)
        if item.name == "echo-api"
    )
    gateway_repository.observed["shared"] = echo.model_copy(
        update={"id": "shared", "name": MCP_METADATA_API_NAME, "path": ""}
    )
    gateway_repository.mcp_publications["mcp"] = _mcp_publication(
        gateway, resources=_api_resources("mosaic-mcp-orders", MCP_METADATA_API_NAME)
    )

    offered = await governed_apis.list_candidates(ACTOR, gateway.id)

    assert [item.api_name for item in offered.candidates] == ["chat-api", "echo-api"]


async def test_a_publication_that_was_never_applied_claims_no_api(
    gateway_service: GatewayService,
    governed_apis: GovernedApiService,
    gateway_repository: InMemoryGatewayRepository,
) -> None:
    """A draft that names someone's API can't be applied over it, so it doesn't own it either."""

    gateway = await _synced(gateway_service)
    gateway_repository.publications["publication"] = _publication(
        gateway, "echo-api", applied=False
    )

    assert await governed_apis.adopt(ACTOR, gateway.id, ECHO)


class SlowRepository(InMemoryGatewayRepository):
    """Lets other work run around each read and write, as a real store does."""

    async def list_model_apis(
        self, tenant_id: str, *, gateway_id: str | None = None
    ) -> list[ModelApi]:
        found = await super().list_model_apis(tenant_id, gateway_id=gateway_id)
        await asyncio.sleep(0.01)
        return found

    async def list_governed_apis(
        self, tenant_id: str, *, gateway_id: str | None = None
    ) -> list[GovernedApi]:
        found = await super().list_governed_apis(tenant_id, gateway_id=gateway_id)
        await asyncio.sleep(0.01)
        return found

    async def get_governed_api(self, tenant_id: str, governed_api_id: str) -> GovernedApi | None:
        found = await super().get_governed_api(tenant_id, governed_api_id)
        await asyncio.sleep(0.01)
        return found


async def test_two_administrators_cannot_file_one_api_as_two_kinds() -> None:
    repository = SlowRepository()
    gateway_service = build_gateway_service(FakeApim(), repository)
    governed = GovernedApiService(repository)
    gateway = await _synced(gateway_service)

    results = await asyncio.gather(
        gateway_service.import_model_apis(ACTOR, gateway.id, ECHO),
        governed.adopt(ACTOR, gateway.id, ECHO),
        return_exceptions=True,
    )

    assert sum(isinstance(result, ConflictError) for result in results) == 1
    assert len(repository.model_apis) + len(repository.governed_apis) == 1


class OvertakenRepository(InMemoryGatewayRepository):
    """Loses the lease after the first record is saved, as a holder that stalled would."""

    saved = 0

    def _overtake(self) -> None:
        self.saved += 1
        for key in self.scope_leases:
            self.scope_leases[key] = ("someone-else", utc_now() + timedelta(minutes=1))

    async def save_governed_api(
        self, governed_api: GovernedApi, audit_event: AuditEvent
    ) -> GovernedApi:
        self._overtake()
        return await super().save_governed_api(governed_api, audit_event)

    async def save_model_api(self, model_api: ModelApi, audit_event: AuditEvent) -> ModelApi:
        self._overtake()
        return await super().save_model_api(model_api, audit_event)

    async def save_mcp_server(self, mcp_server: McpServer, audit_event: AuditEvent) -> McpServer:
        self._overtake()
        return await super().save_mcp_server(mcp_server, audit_event)


@pytest.mark.parametrize("kind", ["api", "model", "mcp"])
async def test_a_holder_that_lost_the_lease_records_nothing_more(kind: str) -> None:
    repository = OvertakenRepository()
    gateway_service = build_gateway_service(FakeApim(), repository)
    gateway = await _synced(gateway_service)
    apis = ImportRequest(api_names=["chat-api", "echo-api"])
    servers = ImportRequest(api_names=["orders-mcp", "weather-mcp"])

    with pytest.raises(ConflictError, match="took too long"):
        if kind == "api":
            await GovernedApiService(repository).adopt(ACTOR, gateway.id, apis)
        elif kind == "model":
            await gateway_service.import_model_apis(ACTOR, gateway.id, apis)
        else:
            await gateway_service.import_mcp_servers(ACTOR, gateway.id, servers)

    assert repository.saved == 1


async def test_a_write_gives_up_before_its_lease_can_run_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Stalled(InMemoryGatewayRepository):
        async def save_governed_api(
            self, governed_api: GovernedApi, audit_event: AuditEvent
        ) -> GovernedApi:
            await asyncio.sleep(5)
            return await super().save_governed_api(governed_api, audit_event)

    monkeypatch.setattr(model_access, "LEASED_WRITE_SECONDS", 0.01)
    repository = Stalled()
    gateway = await _synced(build_gateway_service(FakeApim(), repository))

    with pytest.raises(ConflictError, match="took too long"):
        await GovernedApiService(repository).adopt(ACTOR, gateway.id, ECHO)

    assert repository.governed_apis == {}


Change = Callable[[GatewayService, GovernedApiService, Gateway, GovernedApi], Awaitable[Any]]


@pytest.mark.parametrize(
    "change",
    [
        lambda _, governed, gateway, __: governed.adopt(ACTOR, gateway.id, ECHO),
        lambda _, governed, __, record: governed.update(
            ACTOR, record.id, GovernedApiUpdate(summary="Echoes")
        ),
        lambda gateways, _, gateway, __: gateways.import_model_apis(
            ACTOR, gateway.id, ImportRequest(api_names=["chat-api"])
        ),
    ],
    ids=["adopt", "edit", "import a model"],
)
@pytest.mark.parametrize("after", [0.005, 0.015])
async def test_a_gateway_removed_meanwhile_leaves_no_record(change: Change, after: float) -> None:
    repository = SlowRepository()
    gateway_service = build_gateway_service(FakeApim(), repository)
    governed = GovernedApiService(repository)
    gateway = await _synced(gateway_service)
    record = (await governed.adopt(ACTOR, gateway.id, ECHO))[0]

    async def remove_soon() -> None:
        await asyncio.sleep(after)
        await gateway_service.delete(ACTOR, gateway.id)

    await asyncio.gather(
        change(gateway_service, governed, gateway, record), remove_soon(), return_exceptions=True
    )

    assert repository.gateways == {}
    assert repository.governed_apis == {}
    assert repository.model_apis == {}


async def test_a_refused_gateway_removal_leaves_everything_as_it_was(
    gateway_service: GatewayService,
    governed_apis: GovernedApiService,
    gateway_repository: InMemoryGatewayRepository,
) -> None:
    gateway = await _synced(gateway_service)
    await governed_apis.adopt(ACTOR, gateway.id, ECHO)
    observed = dict(gateway_repository.observed)
    runs = dict(gateway_repository.sync_runs)

    async with api_kinds.api_kinds_lease(gateway_repository, ACTOR.tenant_id, gateway.id):
        with pytest.raises(ConflictError, match="Someone else is changing which APIs"):
            await gateway_service.delete(ACTOR, gateway.id)

    assert observed and gateway_repository.observed == observed
    assert runs and gateway_repository.sync_runs == runs
    assert len(gateway_repository.governed_apis) == 1
    assert list(gateway_repository.gateways) == [gateway.id]


class CutOff(InMemoryGatewayRepository):
    """Stops a gateway's removal after a few batches: the lease is lost, or the store fails."""

    batches_left: int | None = None
    lose_lease = False

    async def delete_gateway_records(
        self, tenant_id: str, gateway_id: str, *, limit: int
    ) -> int:
        if self.batches_left is not None:
            self.batches_left -= 1
            if self.batches_left == 0:
                if not self.lose_lease:
                    raise RuntimeError("The store is throttled")
                for key in self.scope_leases:
                    self.scope_leases[key] = ("someone-else", utc_now() + timedelta(minutes=1))
        return await super().delete_gateway_records(tenant_id, gateway_id, limit=limit)


@pytest.mark.parametrize("lose_lease", [True, False])
async def test_a_gateway_removal_cut_off_partway_finishes_when_tried_again(
    monkeypatch: pytest.MonkeyPatch, lose_lease: bool
) -> None:
    monkeypatch.setattr(gateways, "GATEWAY_REMOVAL_BATCH", 3)
    repository = CutOff()
    gateway_service = build_gateway_service(FakeApim(), repository)
    gateway = await _synced(gateway_service)
    await GovernedApiService(repository).adopt(ACTOR, gateway.id, ECHO)
    before = len(repository.observed)
    repository.batches_left, repository.lose_lease = 3, lose_lease

    with pytest.raises(ConflictError, match="Remove it again to finish") as stopped:
        await gateway_service.delete(ACTOR, gateway.id)

    assert stopped.value.details["reason"] == "removalUnfinished"
    assert 0 < len(repository.observed) < before
    assert list(repository.gateways) == [gateway.id]
    # Records go only after everything observed, so none is lost while the gateway may stay.
    assert len(repository.governed_apis) == 1

    repository.scope_leases.clear()
    repository.batches_left = None
    await gateway_service.delete(ACTOR, gateway.id)

    assert repository.gateways == {}
    assert repository.observed == {}
    assert repository.sync_runs == {}
    assert repository.governed_apis == {}


async def test_a_large_gateway_is_not_held_to_the_time_of_one_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Slow(InMemoryGatewayRepository):
        batches = 0

        async def delete_gateway_records(
            self, tenant_id: str, gateway_id: str, *, limit: int
        ) -> int:
            self.batches += 1
            await asyncio.sleep(0.06)
            return await super().delete_gateway_records(tenant_id, gateway_id, limit=limit)

    monkeypatch.setattr(gateways, "GATEWAY_REMOVAL_BATCH", 2)
    monkeypatch.setattr(model_access, "LEASED_WRITE_SECONDS", 0.5)
    repository = Slow()
    gateway_service = build_gateway_service(FakeApim(), repository)
    gateway = await _synced(gateway_service)

    await gateway_service.delete(ACTOR, gateway.id)

    # Longer in all than one write may take.
    assert repository.batches * 0.06 > 0.5
    assert repository.gateways == {}


class RemovedMeanwhile(InMemoryGatewayRepository):
    """Someone else removes a record just after an edit has read it for the last time."""

    reads_left = 0

    def _last_read(self) -> bool:
        self.reads_left -= 1
        return self.reads_left == 0

    async def get_model_api(self, tenant_id: str, model_api_id: str) -> ModelApi | None:
        found = await super().get_model_api(tenant_id, model_api_id)
        if self._last_read():
            self.model_apis.clear()
        return found

    async def get_mcp_server(self, tenant_id: str, mcp_server_id: str) -> McpServer | None:
        found = await super().get_mcp_server(tenant_id, mcp_server_id)
        if self._last_read():
            self.mcp_servers.clear()
        return found


async def test_editing_a_catalog_entry_never_brings_a_removed_record_back() -> None:
    repository = RemovedMeanwhile()
    gateway_service = build_gateway_service(FakeApim(), repository)
    gateway = await _synced(gateway_service)
    model = (await gateway_service.import_model_apis(ACTOR, gateway.id, ECHO))[0]
    server = (
        await gateway_service.import_mcp_servers(
            ACTOR, gateway.id, ImportRequest(api_names=["orders-mcp"])
        )
    )[0]

    # Once to find its publication, and once more inside that publication's lock.
    repository.reads_left = 2
    with pytest.raises(ConflictError, match="reload it"):
        await gateway_service.update_model_api_catalog(
            ACTOR, model.id, ModelApiCatalogUpdate(summary="Back again")
        )
    repository.reads_left = 1
    with pytest.raises(ConflictError, match="reload it"):
        await gateway_service.update_mcp_server_catalog(
            ACTOR, server.id, CatalogEntryUpdate(summary="Back again")
        )

    assert repository.model_apis == {}
    assert repository.mcp_servers == {}


# ---------------------------------------------------------------------------
# Reading, describing and removing
# ---------------------------------------------------------------------------


async def test_reading_an_api_lists_its_operations(
    gateway_service: GatewayService, governed_apis: GovernedApiService
) -> None:
    gateway = await _synced(gateway_service)
    record = (await governed_apis.adopt(ACTOR, gateway.id, ECHO))[0]

    detail = await governed_apis.get_api(ACTOR, record.id)

    assert detail.api == record
    assert detail.in_latest_sync is True
    assert detail.last_synced_at == gateway.last_synced_at
    assert detail.operations == await gateway_service.list_operations(
        ACTOR, gateway.id, "echo-api"
    )
    assert len(detail.operations) == record.operation_count > 0


async def test_an_api_deleted_in_azure_stays_on_record_and_says_so(
    gateway_service: GatewayService,
    governed_apis: GovernedApiService,
    gateway_repository: InMemoryGatewayRepository,
) -> None:
    gateway = await _synced(gateway_service)
    record = (await governed_apis.adopt(ACTOR, gateway.id, ECHO))[0]
    await gateway_repository.delete_observed_for_gateway(ACTOR.tenant_id, gateway.id)

    detail = await governed_apis.get_api(ACTOR, record.id)

    assert detail.api == record
    assert detail.in_latest_sync is False
    assert detail.operations == []


async def test_a_sync_that_could_not_read_the_apis_is_not_evidence_about_them(
    fake_apim: FakeApim, gateway_service: GatewayService, governed_apis: GovernedApiService
) -> None:
    """An unread API is neither present nor gone. MOSAIC keeps what it saw last and says so."""

    gateway = await _synced(gateway_service)
    record = (await governed_apis.adopt(ACTOR, gateway.id, ECHO))[0]
    fake_apim.fail_always("apis", 500)
    await gateway_service.sync_now(ACTOR, gateway.id)

    assert (await governed_apis.get_api(ACTOR, record.id)).in_latest_sync is None
    offered = await governed_apis.list_candidates(ACTOR, gateway.id)
    assert {item.api_name: item.in_latest_sync for item in offered.candidates} == {
        "chat-api": None,
        "echo-api": None,
    }


async def test_a_partial_sync_still_confirms_the_apis_it_did_read(
    fake_apim: FakeApim, gateway_service: GatewayService, governed_apis: GovernedApiService
) -> None:
    """A failed product read keeps every older API record, including one deleted in Azure."""

    fake_apim.extra_apis.append(
        (
            {
                "id": f"{RESOURCE_ID}/apis/old-api",
                "name": "old-api",
                "properties": {"displayName": "Old", "path": "old", "protocols": ["https"]},
            },
            [],
            None,
        )
    )
    gateway = await _synced(gateway_service)
    fake_apim.extra_apis.clear()
    fake_apim.fail_always("products", 500)
    await gateway_service.sync_now(ACTOR, gateway.id)

    offered = await governed_apis.list_candidates(ACTOR, gateway.id)

    assert {item.api_name: item.in_latest_sync for item in offered.candidates} == {
        "chat-api": True,
        "echo-api": True,
        "old-api": None,
    }


async def test_a_failed_sync_confirms_nothing(
    gateway_service: GatewayService,
    governed_apis: GovernedApiService,
    gateway_repository: InMemoryGatewayRepository,
) -> None:
    gateway = await _synced(gateway_service)
    record = (await governed_apis.adopt(ACTOR, gateway.id, ECHO))[0]
    assert (await governed_apis.get_api(ACTOR, record.id)).in_latest_sync is True
    failed = GatewaySyncRun(
        id="failed",
        tenant_id=ACTOR.tenant_id,
        gateway_id=gateway.id,
        status=GatewaySyncStatus.FAILED,
    )
    await gateway_repository.save_sync_run(failed)

    assert (await governed_apis.get_api(ACTOR, record.id)).in_latest_sync is None
    offered = await governed_apis.list_candidates(ACTOR, gateway.id)
    assert {item.in_latest_sync for item in offered.candidates} == {None}

    # One that's still running hasn't said anything yet.
    await gateway_repository.save_sync_run(
        failed.model_copy(update={"status": GatewaySyncStatus.RUNNING})
    )
    assert (await governed_apis.get_api(ACTOR, record.id)).in_latest_sync is True


async def test_an_api_is_gone_only_when_the_latest_sync_established_it(
    fake_apim: FakeApim, gateway_service: GatewayService, governed_apis: GovernedApiService
) -> None:
    """It could have been made again since, and a sync that read nothing wouldn't know."""

    fake_apim.extra_apis.append(
        (
            {
                "id": f"{RESOURCE_ID}/apis/old-api",
                "name": "old-api",
                "properties": {"displayName": "Old", "path": "old", "protocols": ["https"]},
            },
            [],
            None,
        )
    )
    gateway = await _synced(gateway_service)
    record = (
        await governed_apis.adopt(ACTOR, gateway.id, ImportRequest(api_names=["old-api"]))
    )[0]
    fake_apim.extra_apis.clear()
    await gateway_service.sync_now(ACTOR, gateway.id)
    assert (await governed_apis.get_api(ACTOR, record.id)).in_latest_sync is False

    fake_apim.fail_always("apis", 500)
    await gateway_service.sync_now(ACTOR, gateway.id)

    assert (await governed_apis.get_api(ACTOR, record.id)).in_latest_sync is None


async def test_an_update_changes_only_what_it_names(
    gateway_service: GatewayService, governed_apis: GovernedApiService
) -> None:
    gateway = await _synced(gateway_service)
    record = (await governed_apis.adopt(ACTOR, gateway.id, ECHO))[0]
    await governed_apis.update(
        ACTOR,
        record.id,
        GovernedApiUpdate(
            summary="  Echoes a request  ",
            owning_team="Integration",
            visibility=CatalogVisibility.PRIVATE,
        ),
    )

    updated = await governed_apis.update(
        ACTOR, record.id, GovernedApiUpdate(owning_team=" ", visibility=None)
    )

    assert updated.summary == "Echoes a request"
    assert updated.owning_team is None
    assert updated.visibility == CatalogVisibility.PRIVATE
    assert updated.api_name == "echo-api"
    assert (await governed_apis.get_api(ACTOR, record.id)).api == updated


@pytest.mark.parametrize(
    "contact",
    [
        "https://wiki.example.com/echo",
        "http://wiki.example.com",
        "mailto:integration@example.com",
    ],
)
def test_a_contact_is_a_web_or_mail_link(contact: str) -> None:
    assert GovernedApiUpdate(contact_url=f" {contact} ").contact_url == contact


@pytest.mark.parametrize(
    "contact",
    [
        "javascript:alert(1)",
        "JavaScript:alert(1)",
        "data:text/html,hello",
        "//wiki.example.com",
        "wiki.example.com",
        "https://",
        "https://user:secret@wiki.example.com",
        "https://wiki.example.com/a b",
        "https://[broken",
        "mailto:",
        "mailto:integration",
    ],
)
def test_anything_else_is_refused_as_a_contact(contact: str) -> None:
    """The console and the portal will render it as a link that people follow."""

    with pytest.raises(PydanticValidationError):
        GovernedApiUpdate(contact_url=contact)


async def test_each_change_is_audited(
    gateway_service: GatewayService,
    governed_apis: GovernedApiService,
    gateway_repository: InMemoryGatewayRepository,
) -> None:
    gateway = await _synced(gateway_service)
    record = (await governed_apis.adopt(ACTOR, gateway.id, ECHO))[0]
    await governed_apis.update(ACTOR, record.id, GovernedApiUpdate(summary="Echoes"))
    await governed_apis.remove(ACTOR, record.id)

    events = [
        event
        for event in gateway_repository.audit_events.values()
        if event.resource_type == "governedApi"
    ]

    assert [event.action for event in events] == [
        "governedApi.adopted",
        "governedApi.updated",
        "governedApi.removed",
    ]
    assert {event.resource_id for event in events} == {record.id}
    assert {event.actor_object_id for event in events} == {ACTOR.object_id}


async def test_a_removed_api_can_be_filed_as_a_model(
    gateway_service: GatewayService, governed_apis: GovernedApiService
) -> None:
    gateway = await _synced(gateway_service)
    record = (await governed_apis.adopt(ACTOR, gateway.id, ECHO))[0]

    await governed_apis.remove(ACTOR, record.id)

    with pytest.raises(NotFoundError):
        await governed_apis.get_api(ACTOR, record.id)
    assert await gateway_service.import_model_apis(ACTOR, gateway.id, ECHO)


async def test_removing_a_gateway_removes_its_governed_apis(
    gateway_service: GatewayService,
    governed_apis: GovernedApiService,
    gateway_repository: InMemoryGatewayRepository,
) -> None:
    gateway = await _synced(gateway_service)
    await governed_apis.adopt(ACTOR, gateway.id, ECHO)

    await gateway_service.delete(ACTOR, gateway.id)

    assert gateway_repository.governed_apis == {}


async def test_another_tenant_sees_and_changes_nothing(
    gateway_service: GatewayService, governed_apis: GovernedApiService
) -> None:
    gateway = await _synced(gateway_service)
    record = (await governed_apis.adopt(ACTOR, gateway.id, ECHO))[0]

    assert await governed_apis.list_apis(OTHER_ACTOR) == []
    for attempt in (
        governed_apis.get_api(OTHER_ACTOR, record.id),
        governed_apis.update(OTHER_ACTOR, record.id, GovernedApiUpdate(summary="Taken")),
        governed_apis.remove(OTHER_ACTOR, record.id),
        governed_apis.adopt(OTHER_ACTOR, gateway.id, ECHO),
        governed_apis.list_candidates(OTHER_ACTOR, gateway.id),
    ):
        with pytest.raises(NotFoundError):
            await attempt
    assert (await governed_apis.get_api(ACTOR, record.id)).api == record


# ---------------------------------------------------------------------------
# The Cosmos store
# ---------------------------------------------------------------------------


class Container:
    """Just enough of a Cosmos container for one record's life."""

    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}
        # How many documents queries have returned, which is what a caller pays for.
        self.returned = 0

    async def execute_item_batch(
        self, *, batch_operations: list[tuple[Any, ...]], partition_key: str
    ) -> list[dict[str, Any]]:
        for operation in batch_operations:
            if operation[0] == "replace" and operation[1][0] not in self.items:
                raise exceptions.CosmosBatchOperationError(
                    error_index=0,
                    headers={},
                    status_code=404,
                    message="The batch failed",
                    operation_responses=[{"statusCode": 404}, {"statusCode": 424}],
                )
            if operation[0] == "delete":
                del self.items[operation[1][0]]
            else:
                document = deepcopy(operation[1][-1])
                self.items[document["id"]] = {**document, "_etag": "etag"}
        return [{"statusCode": 200} for _ in batch_operations]

    async def create_item(self, body: dict[str, Any]) -> dict[str, Any]:
        self.items[body["id"]] = body
        return body

    async def upsert_item(self, body: dict[str, Any]) -> dict[str, Any]:
        return await self.create_item(body)

    async def read_item(self, *, item: str, partition_key: str) -> dict[str, Any]:
        document = self.items.get(item)
        if document is None or document["tenantId"] != partition_key:
            raise exceptions.CosmosResourceNotFoundError(status_code=404)
        return deepcopy(document)

    async def delete_item(self, *, item: str, partition_key: str, **_: Any) -> None:
        if self.items.pop(item, None) is None:
            raise exceptions.CosmosResourceNotFoundError(status_code=404)

    def query_items(
        self, *, query: str, parameters: list[dict[str, Any]], partition_key: str, **_: Any
    ) -> AsyncIterator[dict[str, Any]]:
        wanted = {item["name"].lstrip("@"): item["value"] for item in parameters}
        found = [
            document
            for document in self.items.values()
            if document["tenantId"] == partition_key
            and all(
                document.get(name) == wanted[name]
                for name in ("entityType", "gatewayId")
                if name in wanted
            )
            and ("c.status != @running" not in query or document["status"] != wanted["running"])
        ]
        if "ORDER BY c.startedAt DESC" in query:
            found.sort(key=lambda document: document["startedAt"], reverse=True)
        if "SELECT TOP 1 " in query:
            found = found[:1]
        elif "SELECT TOP @limit " in query:
            found = found[: wanted["limit"]]
        # A page is sent whole, however few of its rows the caller goes on to use.
        self.returned += len(found)

        async def rows() -> AsyncIterator[dict[str, Any]]:
            for document in found:
                yield deepcopy(document)

        return rows()


class Cosmos:
    def __init__(self) -> None:
        self.containers = {name: Container() for name in ("desired", "audit", "sync", "observed")}

    def get_database_client(self, _name: str) -> "Cosmos":
        return self

    def get_container_client(self, name: str) -> Container:
        return self.containers[name]


def _event(action: str) -> AuditEvent:
    return AuditEvent(
        id=f"audit-{action}",
        tenant_id=ACTOR.tenant_id,
        action=action,
        resource_type="governedApi",
        resource_id="record",
        actor_object_id=ACTOR.object_id,
    )


async def test_cosmos_keeps_lists_and_removes_a_governed_api() -> None:
    cosmos = Cosmos()
    repository = CosmosGatewayRepository(
        cast(CosmosClient, cosmos), "db", "desired", "audit", "sync", "observed"
    )
    gateway = Gateway(
        id="gateway",
        tenant_id=ACTOR.tenant_id,
        name="Shared",
        azure_resource_id=RESOURCE_ID,
        subscription_id="subscription",
        resource_group="group",
        service_name="service",
    )
    records = [
        GovernedApi(
            id=governed_api_id(ACTOR.tenant_id, gateway_id, name),
            tenant_id=ACTOR.tenant_id,
            gateway_id=gateway_id,
            api_name=name,
            display_name=name,
            path=name,
            adopted_from_snapshot_id="snapshot",
        )
        for gateway_id, name in (("gateway", "b"), ("gateway", "a"), ("other", "c"))
    ]
    for record in records:
        await repository.save_governed_api(record, _event(f"adopted-{record.api_name}"))

    stored = cosmos.containers["desired"].items[records[0].id]
    assert stored["entityType"] == "governedApi"
    assert [item.api_name for item in await repository.list_governed_apis(ACTOR.tenant_id)] == [
        "a",
        "b",
        "c",
    ]
    found = await repository.get_governed_api(ACTOR.tenant_id, records[0].id)
    assert found is not None and found.api_name == "b"

    await repository.delete_governed_api(found, _event("removed"))
    assert await repository.get_governed_api(ACTOR.tenant_id, records[0].id) is None

    await repository.create_gateway(gateway, _event("registered"))
    # Every kind of record shares one container, so an ID can name something else.
    assert await repository.get_governed_api(ACTOR.tenant_id, gateway.id) is None

    await repository.delete_gateway(gateway, _event("forgotten"))
    left = await repository.list_governed_apis(ACTOR.tenant_id)
    assert [item.api_name for item in left] == ["c"]


async def test_cosmos_removes_a_gateways_records_a_batch_at_a_time() -> None:
    cosmos = Cosmos()
    repository = CosmosGatewayRepository(
        cast(CosmosClient, cosmos), "db", "desired", "audit", "sync", "observed"
    )
    for gateway_id in ("gateway", "other"):
        common: dict[str, Any] = {"tenant_id": ACTOR.tenant_id, "gateway_id": gateway_id}
        for index in range(3):
            api = ObservedApi(
                id=f"{gateway_id}-{index}",
                name=f"api-{index}",
                display_name="API",
                path="api",
                snapshot_id="snapshot",
                **common,
            )
            await cosmos.containers["observed"].upsert_item(
                api.model_dump(mode="json", by_alias=True)
            )
        await repository.save_sync_run(GatewaySyncRun(id=f"{gateway_id}-run", **common))
        await repository.save_governed_api(
            GovernedApi(
                id=f"{gateway_id}-api",
                api_name="echo-api",
                display_name="Echo",
                path="echo",
                adopted_from_snapshot_id="snapshot",
                **common,
            ),
            _event(f"adopted-{gateway_id}"),
        )

    removed = []
    while count := await repository.delete_gateway_records(ACTOR.tenant_id, "gateway", limit=2):
        removed.append(count)

    assert removed == [2, 1, 1, 1]
    assert set(cosmos.containers["observed"].items) == {"other-0", "other-1", "other-2"}
    assert list(cosmos.containers["sync"].items) == ["other-run"]
    assert await repository.get_governed_api(ACTOR.tenant_id, "gateway-api") is None
    assert await repository.get_governed_api(ACTOR.tenant_id, "other-api") is not None


async def _sync_history(repository: Any, ended: int) -> None:
    now = utc_now()
    statuses = [GatewaySyncStatus.SUCCEEDED] * (ended - 1) + [
        GatewaySyncStatus.FAILED,
        GatewaySyncStatus.RUNNING,
    ]
    for index, status in enumerate(statuses):
        for gateway_id, late in (("gateway", 0), ("other", 60)):
            await repository.save_sync_run(
                GatewaySyncRun(
                    id=f"{gateway_id}-run-{index}",
                    tenant_id=ACTOR.tenant_id,
                    gateway_id=gateway_id,
                    status=status,
                    started_at=now + timedelta(minutes=index + late),
                )
            )


async def test_both_stores_find_the_latest_sync_that_ended() -> None:
    cosmos = Cosmos()
    stores = [
        InMemoryGatewayRepository(),
        CosmosGatewayRepository(
            cast(CosmosClient, cosmos), "db", "desired", "audit", "sync", "observed"
        ),
    ]
    for store in stores:
        assert await store.latest_ended_sync_run(ACTOR.tenant_id, "gateway") is None
        await _sync_history(store, ended=30)
        cosmos.containers["sync"].returned = 0

        latest = await store.latest_ended_sync_run(ACTOR.tenant_id, "gateway")

        assert latest is not None
        assert (latest.id, latest.status) == ("gateway-run-29", GatewaySyncStatus.FAILED)
        assert await store.latest_ended_sync_run("tenant-other", "gateway") is None
    # The store picks it. The gateway's whole history isn't read to find one run.
    assert cosmos.containers["sync"].returned == 1


async def test_removing_sync_runs_reads_each_of_them_once() -> None:
    cosmos = Cosmos()
    repository = CosmosGatewayRepository(
        cast(CosmosClient, cosmos), "db", "desired", "audit", "sync", "observed"
    )
    await _sync_history(repository, ended=30)

    while await repository.delete_gateway_records(ACTOR.tenant_id, "gateway", limit=4):
        pass

    assert cosmos.containers["sync"].returned == 31
    assert all(key.startswith("other") for key in cosmos.containers["sync"].items)


async def test_cosmos_replaces_a_catalog_entry_only_while_it_exists() -> None:
    cosmos = Cosmos()
    repository = CosmosGatewayRepository(
        cast(CosmosClient, cosmos), "db", "desired", "audit", "sync", "observed"
    )
    common: dict[str, Any] = {
        "tenant_id": ACTOR.tenant_id,
        "gateway_id": "gateway",
        "api_name": "echo-api",
        "display_name": "Echo",
        "path": "echo",
        "imported_from_snapshot_id": "snapshot",
    }
    model, server = ModelApi(id="model", **common), McpServer(id="server", **common)

    with pytest.raises(ConflictError, match="reload it"):
        await repository.replace_model_api(model, _event("edited"))
    with pytest.raises(ConflictError, match="reload it"):
        await repository.replace_mcp_server(server, _event("edited"))
    assert cosmos.containers["desired"].items == {}

    await repository.save_model_api(model, _event("imported"))
    edited = model.model_copy(update={"summary": "Echoes"})
    await repository.replace_model_api(edited, _event("edited"))
    stored = await repository.get_model_api(ACTOR.tenant_id, "model")
    assert stored is not None and stored.summary == "Echoes"


# ---------------------------------------------------------------------------
# HTTP surface
# ---------------------------------------------------------------------------


def _register_and_sync(client: TestClient) -> str:
    created = client.post("/api/v1/gateways", json={"azureResourceId": RESOURCE_ID})
    assert created.status_code == 201, created.text
    gateway_id = str(created.json()["id"])
    run_id = client.post(f"/api/v1/gateways/{gateway_id}/sync").json()["id"]
    for _ in range(100):
        run = client.get(f"/api/v1/gateways/{gateway_id}/sync-runs/{run_id}").json()
        if run["status"] != "running":
            return gateway_id
    raise AssertionError("sync did not finish")


def test_the_routes_carry_an_api_from_candidate_to_removal(gateway_client: TestClient) -> None:
    gateway_id = _register_and_sync(gateway_client)

    offered = gateway_client.get(f"/api/v1/gateways/{gateway_id}/api-candidates")
    assert offered.status_code == 200, offered.text
    assert [
        (item["apiName"], item["governedAs"]) for item in offered.json()["candidates"]
    ] == [("chat-api", None), ("echo-api", None)]

    adopted = gateway_client.post(
        f"/api/v1/gateways/{gateway_id}/adopt-apis", json={"apiNames": ["echo-api"]}
    )
    assert adopted.status_code == 201, adopted.text
    record = adopted.json()[0]
    assert record["entityType"] == "governedApi"
    assert record["visibility"] == "catalog"

    listed = gateway_client.get("/api/v1/apis", params={"gateway": gateway_id})
    assert [item["id"] for item in listed.json()] == [record["id"]]

    changed = gateway_client.patch(
        f"/api/v1/apis/{record['id']}",
        json={"owningTeam": "Integration", "contactUrl": "https://wiki.example.com/echo"},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["owningTeam"] == "Integration"

    detail = gateway_client.get(f"/api/v1/apis/{record['id']}").json()
    assert detail["api"]["contactUrl"] == "https://wiki.example.com/echo"
    assert detail["inLatestSync"] is True
    assert {(item["method"], item["urlTemplate"]) for item in detail["operations"]}

    assert gateway_client.delete(f"/api/v1/apis/{record['id']}").status_code == 204
    assert gateway_client.get("/api/v1/apis").json() == []
    assert gateway_client.get(f"/api/v1/apis/{record['id']}").status_code == 404


def test_the_model_import_answers_conflict_for_an_api_governed_as_an_api(
    gateway_client: TestClient,
) -> None:
    gateway_id = _register_and_sync(gateway_client)
    gateway_client.post(
        f"/api/v1/gateways/{gateway_id}/adopt-apis", json={"apiNames": ["echo-api"]}
    )

    refused = gateway_client.post(
        f"/api/v1/gateways/{gateway_id}/import-apis", json={"apiNames": ["echo-api"]}
    )

    assert refused.status_code == 409
    assert refused.json()["details"]["reason"] == "governedAsAnotherKind"


@pytest.mark.parametrize(
    "payload",
    [{"contactUrl": "javascript:alert(1)"}, {"summary": "x" * 2001}, {"apiName": "renamed"}],
)
def test_an_update_it_cannot_accept_is_refused(
    gateway_client: TestClient, payload: dict[str, str]
) -> None:
    assert gateway_client.patch("/api/v1/apis/any", json=payload).status_code == 422


def test_a_grant_cannot_name_an_api_yet(gateway_client: TestClient) -> None:
    """Grants on APIs are a later change, and the refusal of auto-approval has to arrive with them.

    Until then no approval policy can cover an API either, because it can't name the kind.
    """

    granted = gateway_client.post(
        "/api/v1/entitlements",
        json={
            "subject": {"kind": "user", "id": "person"},
            "resource": {"kind": "api", "id": "echo"},
        },
    )
    assert granted.status_code == 422
    assert "resource" in granted.text
    with pytest.raises(PydanticValidationError, match="resourceKinds"):
        ApprovalPolicyScope.model_validate({"environments": ["dev"], "resourceKinds": ["api"]})
