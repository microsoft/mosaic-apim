"""A write whose lease is gone is refused by the store, however late it arrives. ADR 0058."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from azure.cosmos import exceptions
from azure.cosmos.aio import CosmosClient
from mosaic_api.domain import deterministic_id
from mosaic_api.errors import ConflictError
from mosaic_api.model_adoption import (
    AdoptionPolicy,
    AdoptionSettings,
    adoption_policy_id,
    adoption_settings_id,
)
from mosaic_api.model_classes import ModelClassSettingsUpdate, default_model_class_settings
from mosaic_api.repositories import (
    CostCenterRepository,
    GatewayRepository,
    InMemoryCostCenterRepository,
    InMemoryGatewayRepository,
)
from mosaic_api.repositories.base import LeaseFence, LeaseLostError
from mosaic_api.repositories.cosmos_cost_centers import CosmosCostCenterRepository
from mosaic_api.repositories.cosmos_model_adoption import CosmosModelAdoptionRepository
from mosaic_api.repositories.memory_model_adoption import InMemoryModelAdoptionRepository
from mosaic_api.repositories.model_adoption import ModelAdoptionRepository
from mosaic_api.services import model_access
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_access import leased_write, scope_lease
from mosaic_api.services.model_classes import ADOPTION_SCOPE, ModelClassService
from test_model_access_repositories import Cosmos, audit, gateway_repository, lease_fence

TENANT = "tenant"
ACTOR = Actor(tenant_id=TENANT, object_id="admin")
LEASE = (TENANT, deterministic_id("scopeLease", TENANT, ADOPTION_SCOPE))
NOW = datetime(2026, 12, 31, tzinfo=UTC)
SETTINGS = AdoptionSettings(id=adoption_settings_id(TENANT), tenant_id=TENANT)
POLICY = AdoptionPolicy(
    id=adoption_policy_id(TENANT, "center"),
    tenant_id=TENANT,
    cost_center_id="center",
    saved_by="admin",
    saved_at=NOW,
    rules=[],
)


class Stores:
    """The three stores a guarded write involves, all in memory or all in one Cosmos account."""

    def __init__(self, backend: str) -> None:
        self.cosmos = Cosmos()
        client = cast(CosmosClient, self.cosmos)
        self.gateways: GatewayRepository = InMemoryGatewayRepository()
        self.classes: CostCenterRepository = InMemoryCostCenterRepository()
        self.adoption: ModelAdoptionRepository = InMemoryModelAdoptionRepository()
        if backend == "cosmos":
            self.gateways = gateway_repository(self.cosmos)
            self.classes = CosmosCostCenterRepository(client, "db", "desired", "audit")
            self.adoption = CosmosModelAdoptionRepository(client, "db", "desired", "audit")
        self.service = ModelClassService(
            self.classes, gateway_repository=self.gateways, adoption_repository=self.adoption
        )

    @property
    def desired(self) -> Any:
        return self.cosmos.containers["desired"]

    async def release(self, owner: str = "writer") -> None:
        await self.gateways.release_scope_lease(TENANT, ADOPTION_SCOPE, owner)

    async def rename(self) -> None:
        """Save the classes through the service, with a new name for the first."""

        view = await self.service.get(ACTOR)
        renamed = view.classes[0].model_copy(update={"label": "Best"})
        await self.service.save(
            ACTOR,
            ModelClassSettingsUpdate(
                revision=view.revision, classes=[renamed, *view.classes[1:]], assignments=[]
            ),
        )

    async def first_class(self) -> str:
        return (await self.service.get(ACTOR)).classes[0].label


@pytest.fixture(params=["memory", "cosmos"])
def stores(request: pytest.FixtureRequest) -> Stores:
    return Stores(request.param)


@pytest.mark.parametrize("gone", ["let go", "taken over", "let go and taken"])
async def test_no_guarded_write_lands_once_its_lease_is_gone(stores: Stores, gone: str) -> None:
    fence = await lease_fence(stores.gateways)
    classes = await stores.classes.save_model_class_settings(
        default_model_class_settings(TENANT), audit(), fence
    )
    settings = await stores.adoption.save(SETTINGS, audit(), fence)
    policy = await stores.adoption.save(POLICY, audit(), fence)
    if gone == "taken over":
        fence = await stores.gateways.renew_scope_lease(
            TENANT, ADOPTION_SCOPE, "writer", lease_seconds=-1
        )
    else:
        await stores.release()
    if gone != "let go":
        await stores.gateways.acquire_scope_lease(
            TENANT, ADOPTION_SCOPE, "next", lease_seconds=60
        )

    entry = audit().model_copy(update={"id": "audit_late"})
    writes: list[Callable[[], Awaitable[Any]]] = [
        lambda: stores.classes.save_model_class_settings(
            classes.model_copy(update={"classes": classes.classes[:1]}), entry, fence
        ),
        lambda: stores.adoption.save(
            settings.model_copy(update={"revision": 9}), entry, fence
        ),
        lambda: stores.adoption.save(policy.model_copy(update={"revision": 9}), entry, fence),
        lambda: stores.adoption.delete_policy(policy, entry, fence),
    ]
    for write in writes:
        with pytest.raises(LeaseLostError):
            await write()
    # Nothing of any of them is there, and whoever holds the lease now still does.
    assert await stores.classes.get_model_class_settings(TENANT) == classes
    assert await stores.adoption.get_settings(TENANT) == settings
    assert await stores.adoption.get_policy(TENANT, "center") == policy
    assert (TENANT, entry.id) not in stores.cosmos.containers["audit"].items
    if gone != "let go":
        await stores.gateways.renew_scope_lease(TENANT, ADOPTION_SCOPE, "next", lease_seconds=60)


async def test_a_record_that_changed_says_so_even_when_the_lease_is_gone_too(
    stores: Stores,
) -> None:
    """Trying again wouldn't help. What the person has in front of them is out of date."""

    fence = await lease_fence(stores.gateways)
    read = await stores.adoption.save(SETTINGS, audit(), fence)
    await stores.adoption.save(read.model_copy(update={"revision": 1}), audit(), fence)
    await stores.release()
    with pytest.raises(ConflictError, match="Reload"):
        await stores.adoption.save(read.model_copy(update={"revision": 2}), audit(), fence)


async def test_one_guard_can_hold_two_writes(stores: Stores) -> None:
    """Each write makes a new version of the lease, and the next one goes by that."""

    async with (
        scope_lease(stores.gateways, TENANT, ADOPTION_SCOPE) as owner,
        leased_write(stores.gateways, TENANT, ADOPTION_SCOPE, owner) as fence,
    ):
        await stores.adoption.save(SETTINGS, audit(), fence)
        await stores.adoption.save(POLICY, audit(), fence)
    assert await stores.adoption.get_settings(TENANT) is not None
    assert await stores.adoption.get_policy(TENANT, "center") is not None
    # And the lease was let go, although the writes changed it.
    await stores.gateways.acquire_scope_lease(TENANT, ADOPTION_SCOPE, "next", lease_seconds=60)


async def test_a_write_changes_nothing_about_the_lease_but_its_version() -> None:
    stores = Stores("cosmos")
    fence = await lease_fence(stores.gateways)
    before = dict(stores.desired.items[LEASE])
    await stores.adoption.save(SETTINGS, audit(), fence)
    after = dict(stores.desired.items[LEASE])
    assert before.pop("_etag") != after.pop("_etag")
    assert after == before


async def test_a_store_that_does_not_say_the_leases_new_version_allows_no_more_writes() -> None:
    stores = Stores("cosmos")
    fence = await lease_fence(stores.gateways)
    commit = stores.desired.execute_item_batch

    async def silent(**values: Any) -> list[dict[str, Any]]:
        *answers, _ = await commit(**values)
        return [*answers, {"statusCode": 200}]

    stores.desired.execute_item_batch = silent
    await stores.adoption.save(SETTINGS, audit(), fence)
    with pytest.raises(LeaseLostError):
        await stores.adoption.save(POLICY, audit(), fence)


class Held(Stores):
    """A Cosmos account whose next batch arrives only when it's told to, whoever stopped waiting."""

    def __init__(self) -> None:
        super().__init__("cosmos")
        self.arrives = asyncio.Event()
        self.sent: asyncio.Task[Any] | None = None

    def hold_next_batch(self) -> None:
        commit = self.desired.execute_item_batch

        async def held(**values: Any) -> Any:
            async def arrive() -> Any:
                await self.arrives.wait()
                return await commit(**values)

            self.desired.execute_item_batch = commit
            self.sent = asyncio.create_task(arrive())
            return await asyncio.shield(self.sent)

        self.desired.execute_item_batch = held

    async def land(self) -> BaseException | None:
        """Let the batch arrive, and say how it failed, if it did."""

        assert self.sent is not None
        self.arrives.set()
        [answer] = await asyncio.gather(self.sent, return_exceptions=True)
        return answer if isinstance(answer, BaseException) else None


async def test_a_batch_that_arrives_after_its_lease_was_let_go_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The record still has the version that was read, so only the lease can tell."""

    stores = Held()
    await stores.rename()
    monkeypatch.setattr(model_access, "LEASED_WRITE_SECONDS", 0.05)
    view = await stores.service.get(ACTOR)
    late = ModelClassSettingsUpdate(
        revision=view.revision, classes=view.classes[1:], assignments=[]
    )
    stores.hold_next_batch()
    with pytest.raises(ConflictError, match="took too long"):
        await stores.service.save(ACTOR, late)
    assert LEASE not in stores.desired.items
    # Someone else now writes something that names the class the late batch removes.
    fence = await lease_fence(stores.gateways)
    await stores.adoption.save(SETTINGS, audit(), fence)

    assert isinstance(await stores.land(), exceptions.CosmosBatchOperationError)
    assert await stores.first_class() == "Best"
    assert await stores.service.get(ACTOR) == view


async def test_a_batch_that_arrives_just_before_the_release_is_there_for_the_next_holder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It changes the lease between the release's read and its delete. The release reads again."""

    stores = Held()
    monkeypatch.setattr(model_access, "LEASED_WRITE_SECONDS", 0.05)
    delete = stores.desired.delete_item
    landed: list[BaseException | None] = []

    async def after_the_batch(*, item: str, **values: Any) -> None:
        if item == LEASE[1] and not landed:
            landed.append(await stores.land())
        await delete(item=item, **values)

    stores.desired.delete_item = after_the_batch
    stores.hold_next_batch()
    with pytest.raises(ConflictError, match="Reload to see what was saved"):
        await stores.rename()
    assert landed == [None]
    assert LEASE not in stores.desired.items
    await lease_fence(stores.gateways, "next")
    assert await stores.first_class() == "Best"


async def test_a_release_leaves_a_lease_the_same_owner_has_taken_again() -> None:
    """A budget check uses one owner for all its checks, and two can overlap once one runs out.

    The second takes the lease over between the first one's read and its delete.
    """

    stores = Stores("cosmos")
    await lease_fence(stores.gateways)
    # The first check took it a while ago, and it has run out.
    stores.desired.items[LEASE].update(createdAt=NOW.isoformat(), expiresAt=NOW.isoformat())
    delete = stores.desired.delete_item
    taken: list[dict[str, Any]] = []

    async def after_a_takeover(**values: Any) -> None:
        if not taken:
            await stores.gateways.acquire_scope_lease(
                TENANT, ADOPTION_SCOPE, "writer", lease_seconds=60
            )
            taken.append(dict(stores.desired.items[LEASE]))
        await delete(**values)

    stores.desired.delete_item = after_a_takeover
    await stores.release()
    assert stores.desired.items[LEASE] == taken[0]
    # Nobody else can start while the second one still holds it.
    with pytest.raises(ConflictError, match="already in progress"):
        await lease_fence(stores.gateways, "another")


async def test_a_release_gives_up_on_a_lease_that_never_stops_changing() -> None:
    """It expires by itself, so letting go of it never holds anyone up for longer than that."""

    stores = Stores("cosmos")
    await lease_fence(stores.gateways)
    tries = 0

    async def changed(**_: Any) -> None:
        nonlocal tries
        tries += 1
        raise exceptions.CosmosAccessConditionFailedError(status_code=412)

    stores.desired.delete_item = changed
    await stores.release()
    assert tries == 5 and LEASE in stores.desired.items


@pytest.mark.parametrize(("lease", "records"), [("memory", "cosmos"), ("cosmos", "memory")])
async def test_a_fence_only_guards_the_store_its_lease_is_in(lease: str, records: str) -> None:
    fence: LeaseFence = await lease_fence(Stores(lease).gateways)
    with pytest.raises(TypeError):
        await Stores(records).adoption.save(SETTINGS, audit(), fence)
