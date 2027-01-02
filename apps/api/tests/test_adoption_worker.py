"""Noticing new models, and holding what cost centers' rules would add. See ADR 0058."""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any, cast

import pytest
from azure.cosmos.aio import CosmosClient
from mosaic_api import main
from mosaic_api.cost_centers import CostCenter, CostCenterLimit, PersonLimits, PooledQuota
from mosaic_api.domain import EntitlementResource
from mosaic_api.errors import ConflictError, NotFoundError
from mosaic_api.model_adoption import (
    Adoption,
    AdoptionDismissal,
    AdoptionPolicy,
    AdoptionSettings,
    AdoptionStatus,
    AvailabilityEvent,
    adoption_policy_id,
    adoption_settings_id,
)
from mosaic_api.repositories.cosmos_cost_centers import CosmosCostCenterRepository
from mosaic_api.repositories.cosmos_model_adoption import CosmosModelAdoptionRepository
from mosaic_api.repositories.memory_model_adoption import InMemoryModelAdoptionRepository
from mosaic_api.services import adoption_worker
from mosaic_api.services.adoption_review import AdoptionReviewService
from mosaic_api.services.adoption_worker import ADDS_A_SAVE, ADOPTION_ACTOR, AdoptionWorker
from mosaic_api.services.notification_links import request_path
from mosaic_api.services.notifications import notification_title
from test_cost_centers import ok
from test_entra_cost_center_runtime import CENTER, audit
from test_governed_lifecycle import ACTOR, TENANT
from test_model_access_repositories import Cosmos, gateway_repository, lease_fence
from test_model_adoption import BOUNDS, GENERAL, NOW, ROUTES, Desk, client, rule

EVERY = tuple(AdoptionStatus)
DAY = timedelta(days=1)
MINUTE = timedelta(minutes=1)


class Bench(Desk):
    """The desk with a switch that's on, a worker, and a clock. Its own model is old."""

    async def prepare(self, backend: str) -> None:
        self.now = NOW
        self.cosmos = Cosmos()
        store: InMemoryModelAdoptionRepository | CosmosModelAdoptionRepository
        if backend == "memory":
            store = InMemoryModelAdoptionRepository(cost_centers=self.cost_center_records)
        else:
            store = CosmosModelAdoptionRepository(
                cast(CosmosClient, self.cosmos), "db", "desired", "audit"
            )
            self.keep_in_cosmos()
        self.open(store)
        self.store = store
        self.review = AdoptionReviewService(
            store,
            adoption=self.rules,
            centers=self.cost_center_records,
            gateways=self.gateways,
            budgets=self.budgets,
            entitlements=self.grants,
            clock=lambda: self.now,
        )
        self.worker = self.another_worker()
        self.rules._clock = lambda: self.now
        await self.made(self.model_id, NOW - DAY)
        await self.switch(True)

    def keep_in_cosmos(self) -> None:
        """Keep cost centers and leases with the adoptions, as a deployment does. An approval
        writes all three in one transaction."""

        centers = CosmosCostCenterRepository(
            cast(CosmosClient, self.cosmos), "db", "desired", "audit"
        )
        desired = self.cosmos.containers["desired"]
        for kept in (
            *self.cost_center_records.cost_centers.values(),
            *self.cost_center_records.group_reservations.values(),
        ):
            desired.generation += 1
            desired.items[(kept.tenant_id, kept.id)] = {
                **centers._document(kept), "_etag": f"etag-{desired.generation}",
            }
        for name in dir(CosmosCostCenterRepository):
            method = getattr(centers, name)
            if not name.startswith("_") and asyncio.iscoroutinefunction(method):
                setattr(self.cost_center_records, name, method)
        leases = gateway_repository(self.cosmos)
        for name in ("acquire_scope_lease", "renew_scope_lease", "release_scope_lease"):
            setattr(self.gateways, name, getattr(leases, name))

    def put_center(self, center: CostCenter) -> None:
        """Another cost center with the same group, which no real save would allow."""

        self.cost_center_records.cost_centers[(TENANT, center.id)] = center
        if isinstance(self.store, CosmosModelAdoptionRepository):
            self.cosmos.containers["desired"].items[(TENANT, center.id)] = {
                **self.store._document(center), "_etag": "etag-put",
            }

    def drop_center(self, center: str) -> None:
        del self.cost_center_records.cost_centers[(TENANT, center)]
        self.cosmos.containers["desired"].items.pop((TENANT, center), None)

    def another_worker(self) -> AdoptionWorker:
        return AdoptionWorker(
            self.store,
            adoption=self.rules,
            review=self.review,
            centers=self.cost_center_records,
            budgets=self.budgets,
            entitlements=self.grants,
            tenant_id=TENANT,
            clock=lambda: self.now,
        )

    async def made(self, model_id: str, at: datetime) -> None:
        """Say when the model's record was made."""

        model = await self.gateways.get_model_api(TENANT, model_id)
        assert model is not None
        await self.gateways.save_model_api(model.model_copy(update={"created_at": at}), audit())

    async def publish(self, number: int, at: datetime | None = None) -> str:
        await self.another_model(number)
        await self.made(f"model-{number}", at or self.now + MINUTE)
        return f"model-{number}"

    async def write(self, record: AdoptionSettings | AdoptionPolicy) -> None:
        fence = await lease_fence(self.gateways, tenant=TENANT)
        await self.store.save(record, audit(), fence)
        await self.gateways.release_scope_lease(TENANT, "model-adoption", "writer")

    async def remove(self, policy: AdoptionPolicy) -> None:
        fence = await lease_fence(self.gateways, tenant=TENANT)
        await self.store.delete_policy(policy, audit(), fence)
        await self.gateways.release_scope_lease(TENANT, "model-adoption", "writer")

    async def switch(self, on: bool, **bounds: Any) -> None:
        """What turning it on or off saves, with these bounds."""

        found = await self.store.get_settings(TENANT)
        current = found or AdoptionSettings(id=adoption_settings_id(TENANT), tenant_id=TENANT)
        started = self.now if on and not current.enabled else current.started_at
        changed = AdoptionSettings.model_validate(
            {
                **current.model_dump(by_alias=False),
                "enabled": on,
                "started_at": started,
                "revision": current.revision + 1,
                "bounds": {**BOUNDS, **bounds},
            }
        ).model_copy(update={"etag": current.etag})
        await self.write(changed)

    async def rules_for(self, center: str, *rules: dict[str, Any], enabled: bool = True) -> None:
        before = await self.store.get_policy(TENANT, center)
        policy = AdoptionPolicy.model_validate(
            {
                "id": adoption_policy_id(TENANT, center),
                "tenant_id": TENANT,
                "cost_center_id": center,
                "revision": before.revision + 1 if before else 1,
                "enabled": enabled,
                "saved_by": "author",
                "saved_at": NOW,
                "rules": list(rules or [rule()]),
            }
        ).model_copy(update={"etag": before.etag if before else None})
        await self.write(policy)

    async def centers(self, count: int) -> None:
        """More cost centers like Research, each with the same rule."""

        center = await self.cost_center_records.get_cost_center(TENANT, CENTER)
        assert center is not None
        for number in range(count):
            copy = center.model_copy(update={"id": f"center-{number}", "name": f"C{number}"})
            self.put_center(copy)
            await self.rules_for(copy.id)

    async def adds(self) -> list[Adoption]:
        return await self.store.list_adoptions(TENANT, statuses=EVERY)

    async def events(self) -> list[AvailabilityEvent]:
        """Every one, also of a model that was removed since."""

        kept = (
            self.store.records
            if isinstance(self.store, InMemoryModelAdoptionRepository)
            else self.cosmos.containers["desired"].items
        )
        return await self.store.list_events(TENANT, [item for _, item in kept])

    def audits(self) -> list[Any]:
        """The worker's and the review's entries, as either store keeps them."""

        if isinstance(self.store, InMemoryModelAdoptionRepository):
            found = [
                item.model_dump(mode="json", by_alias=True)
                for item in self.store.audit_events.values()
            ]
        else:
            found = list(self.cosmos.containers["audit"].items.values())
        return [item for item in found if item["action"].startswith("modelAdoption.")]

    def center_audits(self) -> list[Any]:
        if isinstance(self.store, InMemoryModelAdoptionRepository):
            found = [
                item.model_dump(mode="json", by_alias=True)
                for item in self.cost_center_records.audit_events.values()
            ]
        else:
            found = list(self.cosmos.containers["audit"].items.values())
        return [item for item in found if item["action"] == "costCenter.modelAdded"]

    def documents(self) -> list[dict[str, Any]]:
        return deepcopy(list(self.cosmos.containers["desired"].items.values()))

    def notices(self) -> list[dict[str, Any]]:
        if isinstance(self.store, InMemoryModelAdoptionRepository):
            return [
                item.model_dump(mode="json", by_alias=True)
                for item in self.store.notification_events.values()
            ]
        return [item for item in self.documents() if item["entityType"] == "notificationEvent"]


@pytest.fixture(params=["memory", "cosmos"])
async def bench(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Bench]:
    built = Bench()
    await built.setup_all()
    await built.center()
    await built.change_center(resource_access=[], limits=[])
    await built.prepare(request.param)
    monkeypatch.setattr("mosaic_api.services.model_classes.utc_now", lambda: built.now)
    yield built
    await built.mcps.aclose()
    await built.pools.aclose()
    await built.close()


def watch(log: Counter[str], *stores: Any) -> None:
    """Count every call of these stores, by the name of the method."""

    for store in stores:
        for name in dir(type(store)):
            method = getattr(store, name)
            if name.startswith("_") or not asyncio.iscoroutinefunction(method):
                continue

            def counted(
                name: str = name, method: Callable[..., Awaitable[Any]] = method
            ) -> Callable[..., Awaitable[Any]]:
                async def call(*args: Any, **values: Any) -> Any:
                    log[name] += 1
                    return await method(*args, **values)

                return call

            setattr(store, name, counted())


# -- what is new ---------------------------------------------------------------------------------


async def test_a_run_reads_little_when_there_is_nothing_to_do(bench: Bench) -> None:
    await bench.rules_for(CENTER)
    await bench.classify("small")
    log: Counter[str] = Counter()
    watch(
        log,
        *(bench.store, bench.gateways, bench.cost_center_records, bench.budgets),
        *(bench.environments, bench.endpoints, bench.entitlements, bench.directory),
    )

    async def reads() -> dict[str, int]:
        log.clear()
        await bench.worker.run()
        return dict(log)

    # On, and nothing published since. Its own model is older than the switch.
    on = {"get_settings": 2, "list_unfinished": 1, "list_model_apis": 1}
    assert await reads() == on
    await bench.publish(1)
    await bench.classify("small")
    await bench.worker.run()
    # On, and every new model has been looked at.
    assert await reads() == {**on, "list_events": 1}
    await bench.publish(2)
    await bench.switch(False)
    before = len(bench.audits())
    # Off, with a new model waiting. What was approved before is still finished.
    assert await reads() == {"get_settings": 2, "list_unfinished": 1}
    assert len(bench.audits()) == before
    found = await bench.store.get_settings(TENANT)
    assert found is not None
    await bench.write(found.model_copy(update={"started_at": None}))
    # Never turned on, as in most deployments.
    assert await reads() == {"get_settings": 1}


async def test_only_a_model_made_after_the_switch_is_new(bench: Bench) -> None:
    await bench.rules_for(CENTER)
    same = await bench.publish(1, bench.now)
    new = await bench.publish(2, bench.now + timedelta(microseconds=1))
    await bench.classify("small")
    for _ in range(3):
        await bench.worker.run()
        bench.now += 40 * DAY
    assert {item.resource.id for item in await bench.events()} == {new}
    assert {item.resource.id for item in await bench.adds()} == {new} and same not in {new}


async def test_a_model_published_while_the_switch_was_off_is_not_new(bench: Bench) -> None:
    """Turning it on again starts again. Nobody is asked about what came while it was off."""

    await bench.rules_for(CENTER)
    first = await bench.publish(1)
    await bench.classify("small")
    await bench.worker.run()
    bench.now += DAY
    await bench.switch(False)
    between = await bench.publish(2)
    await bench.classify("small")
    bench.now += DAY
    await bench.switch(True)
    after = await bench.publish(3)
    await bench.classify("small")
    for _ in range(3):
        await bench.worker.run()
        bench.now += 40 * DAY
    looked_at = {item.resource.id for item in await bench.events()}
    assert looked_at == {first, after} and between not in looked_at


async def test_each_new_model_is_looked_at_once_in_every_cost_center(bench: Bench) -> None:
    await bench.centers(2)
    await bench.rules_for(GENERAL, rule(access=None))
    await bench.rules_for(CENTER, rule(classes=["frontier"]))
    model = await bench.publish(1)
    await bench.classify("small")
    for _ in range(3):
        await bench.worker.run()
    adds = await bench.adds()
    # Research's rule covers another class.
    assert {item.cost_center_id for item in adds} == {"center-0", "center-1", GENERAL}
    assert len(adds) == 3
    [event] = await bench.events()
    assert (event.state, event.class_key, event.held, event.blocked) == ("evaluated", "small", 3, 0)
    assert event.resource.id == model and event.class_set_at == bench.now
    assert len(bench.notices()) == 1
    [add] = [item for item in adds if item.cost_center_id == "center-0"]
    assert (add.status, add.automatic, add.access_synced) == ("held", False, None)
    assert (add.access, add.saved_by, add.saved_as) == ("requestOnly", "author", "administrator")
    assert add.pool == PooledQuota(monthly_tokens=1000) and add.event_id == event.id
    assert {item.code for item in add.checks} >= {"ruleHolds", "automationOff"}
    assert [(item.actor, item.action) for item in add.history] == [(ADOPTION_ACTOR, "held")]
    [general] = [item for item in adds if item.cost_center_id == GENERAL]
    assert general.access is None


async def test_two_workers_at_once_make_nothing_twice(bench: Bench) -> None:
    await bench.centers(3)
    await bench.publish(1)
    await bench.classify("small")
    record, together = bench.store.record, asyncio.Barrier(2)
    waited: set[str] = set()

    async def meet(records: Any, entry: Any, notifications: Any = ()) -> None:
        # Both have read that nothing is there before either writes.
        name = asyncio.current_task().get_name()  # type: ignore[union-attr]
        if name not in waited:
            waited.add(name)
            await together.wait()
        await record(records, entry, notifications)

    bench.store.record = meet  # type: ignore[method-assign]
    async with asyncio.timeout(10):
        async with asyncio.TaskGroup() as group:
            for number in range(2):
                group.create_task(bench.another_worker().run(), name=f"worker-{number}")
    assert waited == {"worker-0", "worker-1"}
    await bench.another_worker().run()
    assert len(await bench.adds()) == 3
    assert len(await bench.events()) == len(bench.notices()) == 1
    assert Counter(item["action"] for item in bench.audits())["modelAdoption.evaluated"] == 1


# -- waiting for a class -------------------------------------------------------------------------


async def test_a_new_model_waits_thirty_days_for_a_class(bench: Bench) -> None:
    await bench.rules_for(CENTER)
    published = bench.now + MINUTE
    await bench.publish(1, published)
    before = len(bench.audits())
    bench.now = published + 30 * DAY - MINUTE
    await bench.worker.run()
    assert await bench.events() == [] and len(bench.audits()) == before

    bench.now = published + 30 * DAY
    await bench.worker.run()
    [event] = await bench.events()
    assert (event.state, event.class_key, event.class_set_at) == ("expired", None, None)
    assert [item["action"] for item in bench.audits()[before:]] == ["modelAdoption.expired"]

    # A class that comes later changes nothing.
    await bench.classify("small")
    await bench.worker.run()
    assert await bench.events() == [event] and await bench.adds() == []
    assert bench.notices() == []


@pytest.mark.parametrize(
    ("given", "state"), [(29, "evaluated"), (30, "evaluated"), (31, "expired")]
)
async def test_the_class_has_to_come_in_time_and_the_worker_may_be_late(
    bench: Bench, given: int, state: str
) -> None:
    await bench.rules_for(CENTER)
    published = bench.now + MINUTE
    await bench.publish(1, published)
    bench.now = published + given * DAY
    await bench.classify("small")
    bench.now = published + 35 * DAY
    await bench.worker.run()
    [event] = await bench.events()
    assert event.state == state
    assert len(await bench.adds()) == (1 if state == "evaluated" else 0)


async def test_models_that_wait_for_a_class_do_not_hold_up_one_that_has_it(bench: Bench) -> None:
    await bench.rules_for(CENTER)
    ready = await bench.publish(9, bench.now + 60 * MINUTE)
    await bench.classify("small")
    for number in range(adoption_worker.MODELS_A_RUN + 1):
        await bench.publish(number)
    await bench.worker.run()
    assert [item.resource.id for item in await bench.events()] == [ready]


async def test_a_run_looks_at_the_oldest_first_and_the_next_goes_on(bench: Bench) -> None:
    await bench.rules_for(CENTER)
    most = adoption_worker.MODELS_A_RUN
    names = [await bench.publish(n, bench.now + (20 - n) * MINUTE) for n in range(most + 2)]
    await bench.classify("small")
    await bench.worker.run()
    assert {item.resource.id for item in await bench.events()} == set(names[2:])
    await bench.worker.run()
    assert {item.resource.id for item in await bench.events()} == set(names)


# -- which models --------------------------------------------------------------------------------


async def test_only_a_model_mosaic_publishes_and_offers_is_looked_at(bench: Bench) -> None:
    await bench.rules_for(CENTER)
    names = [await bench.publish(number) for number in range(4)]
    await bench.classify("small")

    async def publication(number: int, **changes: Any) -> None:
        found = await bench.gateways.get_publication(TENANT, f"publication-{number}")
        assert found is not None
        await bench.gateways.save_publication(found.model_copy(update=changes), audit())

    # Unpublished, or a draft: the gateway has no API of it.
    await publication(0, resources=[], applied_access=None, status="draft", last_applied_at=None)
    await publication(1, azure_cloud="government")
    imported = await bench.gateways.get_model_api(TENANT, names[2])
    assert imported is not None
    await bench.gateways.save_model_api(
        imported.model_copy(
            update={"publication_id": None, "imported_from_snapshot_id": "snapshot"}
        ),
        audit(),
    )
    await bench.worker.run()
    assert [item.resource.id for item in await bench.events()] == [names[3]]


async def test_a_model_that_is_removed_and_published_again_is_new_again(bench: Bench) -> None:
    await bench.rules_for(CENTER)
    model = await bench.publish(1)
    await bench.classify("small")
    await bench.worker.run()
    bench.now += DAY
    # The same ID, because it comes from the gateway and the name.
    await bench.made(model, bench.now)
    await bench.worker.run()
    assert len(await bench.events()) == 1
    await bench.classify("small")
    await bench.worker.run()
    assert [item.resource.id for item in await bench.events()] == [model, model]
    assert len(await bench.adds()) == len(bench.notices()) == 2


# -- what the rules come to ----------------------------------------------------------------------


async def test_a_broken_bound_is_saved_as_blocked_with_the_reason(bench: Bench) -> None:
    await bench.centers(1)
    await bench.rules_for(CENTER, rule(limits={"kind": "explicit", "pool": {"monthly_tokens": 1}}))
    await bench.switch(True, max_pooled_monthly_tokens=500)
    await bench.publish(1)
    await bench.classify("small")
    await bench.worker.run()
    status = {item.cost_center_id: item for item in await bench.adds()}
    assert status[CENTER].status == "held" and status["center-0"].status == "blocked"
    assert "The most is 500." in " ".join(item.message for item in status["center-0"].checks)
    [event] = await bench.events()
    assert (event.held, event.blocked) == (1, 1)
    [notice] = bench.notices()
    assert "waits for approval in 1 cost center." in notice["data"]["summary"]
    assert "In 1 cost center, something has to be fixed first." in notice["data"]["summary"]


async def test_there_is_no_add_where_the_rules_have_nothing_to_do(bench: Bench) -> None:
    await bench.centers(1)
    await bench.rules_for("center-0", enabled=False)
    model = await bench.publish(1)
    await bench.change_center(
        limits=[
            CostCenterLimit(
                resource=EntitlementResource(kind="modelApi", id=model),
                pool=PooledQuota(monthly_calls=5),
            )
        ]
    )
    await bench.rules_for(CENTER)
    await bench.rules_for("deleted")
    await bench.classify("small")
    await bench.worker.run()
    [event] = await bench.events()
    assert (event.state, event.held, event.blocked) == ("evaluated", 0, 0)
    assert await bench.adds() == [] and bench.notices() == []

    # Rules that are turned on or written later don't reach back.
    await bench.rules_for("center-0")
    await bench.worker.run()
    assert await bench.adds() == [] and await bench.events() == [event]


async def test_a_rule_that_adds_without_asking_is_held_too(bench: Bench) -> None:
    """The second switch can't be on yet. If it ever were, the add would still wait."""

    await bench.rules_for(CENTER, rule(mode="add"))
    found = await bench.store.get_settings(TENANT)
    assert found is not None
    await bench.write(found.model_copy(update={"automation_enabled": True}))
    await bench.publish(1)
    await bench.classify("small")
    decide = bench.rules.decide

    def nothing_against_it(*args: Any, **values: Any) -> Any:
        return decide(*args, **values).model_copy(update={"outcome": "add", "checks": []})

    bench.rules.decide = nothing_against_it  # type: ignore[method-assign]
    await bench.worker.run()
    [add] = await bench.adds()
    assert add.status == "held" and not add.automatic


async def test_runs_leave_every_cost_center_and_gateway_as_it_was(bench: Bench) -> None:
    await bench.centers(3)
    await bench.rules_for(CENTER, rule(access="automatic"))
    await bench.switch(True, automatic_access_allowed=True)
    await bench.publish(1)
    await bench.classify("small")
    stores = (
        *(bench.cost_center_records, bench.gateways, bench.entitlements),
        *(bench.directory, bench.budgets, bench.endpoints),
    )

    def everything() -> list[Any]:
        return [
            *(
                deepcopy({name: it for name, it in vars(store).items() if isinstance(it, dict)})
                for store in stores
            ),
            [item for item in bench.documents() if item["entityType"] == "costCenter"],
        ]

    before = everything()
    settings = await bench.store.get_settings(TENANT)
    policies = await bench.store.list_policies(TENANT)
    methods = ("PUT", "PATCH", "DELETE", "POST")
    writes = [list(bench.apim.write_paths(method)) for method in methods]
    for _ in range(3):
        await bench.worker.run()
    [add] = [item for item in await bench.adds() if item.cost_center_id == CENTER]
    await bench.review.check(ACTOR, add.id)
    await bench.review.dismiss(ACTOR, add.id, AdoptionDismissal())
    assert everything() == before
    assert await bench.store.get_settings(TENANT) == settings
    assert await bench.store.list_policies(TENANT) == policies
    assert [list(bench.apim.write_paths(method)) for method in methods] == writes


# -- saving --------------------------------------------------------------------------------------


async def test_many_cost_centers_take_several_saves_and_one_notice(bench: Bench) -> None:
    await bench.centers(95)
    await bench.publish(1)
    await bench.classify("small")
    sizes: list[int] = []
    record = bench.store.record

    async def noted(records: Any, entry: Any, notifications: Any = ()) -> None:
        sizes.append(len(records))
        await record(records, entry, notifications)

    bench.store.record = noted  # type: ignore[method-assign]
    await bench.worker.run()
    # Each with the event.
    assert sizes == [ADDS_A_SAVE + 1, ADDS_A_SAVE + 1, 15 + 1]
    assert len(await bench.adds()) == 95
    [event] = await bench.events()
    assert event.held == 95 and len(bench.notices()) == 1


async def test_a_run_that_stopped_halfway_is_finished_by_the_next(bench: Bench) -> None:
    await bench.centers(50)
    await bench.publish(1)
    await bench.classify("small")
    record, calls = bench.store.record, 0

    async def once(records: Any, entry: Any, notifications: Any = ()) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("the store is gone")
        await record(records, entry, notifications)

    bench.store.record = once  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="1 new models"):
        await bench.worker.run()
    [event] = await bench.events()
    assert len(await bench.adds()) == ADDS_A_SAVE
    assert (event.state, len(event.waiting), bench.notices()) == ("started", 10, [])
    first = {item.id: item.created_at for item in await bench.adds()}
    bench.now += MINUTE
    await bench.worker.run()
    adds = await bench.adds()
    assert len(adds) == 50 and len(bench.notices()) == 1
    assert {item.id: item.created_at for item in adds if item.id in first} == first
    [event] = await bench.events()
    assert (event.state, event.waiting, event.held) == ("evaluated", [], 50)
    await bench.worker.run()
    assert len(await bench.adds()) == 50 and len(bench.notices()) == 1


async def stopped_halfway(bench: Bench) -> None:
    """Fifty cost centers match, and the store fails after the first save."""

    await bench.centers(50)
    await bench.publish(1)
    await bench.classify("small")
    record, calls = bench.store.record, 0

    async def once(*args: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("the store is gone")
        await record(*args)

    bench.store.record = once  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="1 new models"):
        await bench.worker.run()
    bench.store.record = record  # type: ignore[method-assign]
    bench.now += MINUTE


async def test_finishing_later_keeps_to_the_cost_centers_that_matched(bench: Bench) -> None:
    await stopped_halfway(bench)
    [event] = await bench.events()
    removed = event.waiting[0]
    # One that had no rules then, and one whose rules were turned off since.
    await bench.rules_for(CENTER)
    await bench.rules_for(removed, enabled=False)
    await bench.worker.run()
    found = {item.cost_center_id for item in await bench.adds()}
    assert len(found) == 49 and not {CENTER, removed} & found
    [event] = await bench.events()
    assert (event.state, event.held, len(bench.notices())) == ("evaluated", 49, 1)


@pytest.mark.parametrize("late", ["noClassInTime", "noClass", "anotherClass"])
async def test_what_was_started_is_finished_and_never_expires(bench: Bench, late: str) -> None:
    await stopped_halfway(bench)
    if late != "noClassInTime":
        bench.now += 31 * DAY
    await bench.classify(*(["standard"] if late == "anotherClass" else []))
    await bench.worker.run()
    [event] = await bench.events()
    # The rest no longer match. The forty that did are told about.
    assert (event.state, event.held, event.class_key) == ("evaluated", ADDS_A_SAVE, "small")
    assert len(await bench.adds()) == ADDS_A_SAVE and len(bench.notices()) == 1


async def test_a_worker_that_finishes_in_the_middle_of_another_makes_nothing_twice(
    bench: Bench,
) -> None:
    """The second takes the rest over between the first one's two saves."""

    await bench.centers(50)
    await bench.publish(1)
    await bench.classify("small")
    record, calls = bench.store.record, 0

    async def taken_over(*args: Any) -> None:
        nonlocal calls
        calls += 1
        await record(*args)
        if calls == 1:
            await bench.another_worker().run()

    bench.store.record = taken_over  # type: ignore[method-assign]
    await bench.worker.run()
    [event] = await bench.events()
    assert (event.state, event.held) == ("evaluated", 50)
    assert len(await bench.adds()) == 50 and len(bench.notices()) == 1
    assert calls == 2


async def test_what_was_decided_before_the_rest_was_saved_waits_for_nobody(bench: Bench) -> None:
    await stopped_halfway(bench)
    for add in await bench.adds():
        await bench.review.dismiss(ACTOR, add.id, AdoptionDismissal())
    [event] = await bench.events()
    for center in event.waiting:
        await bench.rules_for(center, enabled=False)
    await bench.worker.run()
    [event] = await bench.events()
    assert (event.state, event.held, event.blocked) == ("evaluated", 0, 0)
    assert bench.notices() == []


async def test_a_worker_with_older_rules_adds_nothing_once_it_is_finished(bench: Bench) -> None:
    """It read rules that match. The other read none, and was done first."""

    await bench.rules_for(CENTER)
    await bench.publish(1)
    await bench.classify("small")
    record = bench.store.record
    met = False

    async def after_the_other(*args: Any) -> None:
        nonlocal met
        if not met:
            met = True
            await bench.rules_for(CENTER, enabled=False)
            await bench.another_worker().run()
        await record(*args)

    bench.store.record = after_the_other  # type: ignore[method-assign]
    await bench.worker.run()
    [event] = await bench.events()
    assert (event.state, event.held) == ("evaluated", 0)
    assert await bench.adds() == [] and bench.notices() == []


async def test_a_model_that_fails_does_not_stop_the_others(bench: Bench) -> None:
    await bench.rules_for(CENTER)
    broken = {await bench.publish(number) for number in range(adoption_worker.MODELS_A_RUN)}
    fine = await bench.publish(9, bench.now + 60 * MINUTE)
    await bench.classify("small")
    priced = bench.rules.priced

    async def failing(tenant_id: str, models: Any) -> Any:
        if models[0].facts.resource.id in broken:
            raise RuntimeError("no price today")
        return await priced(tenant_id, models)

    bench.rules.priced = failing  # type: ignore[method-assign]
    tried: list[str] = []

    async def counted(tenant_id: str, models: Any) -> Any:
        tried.append(models[0].facts.resource.id)
        return await failing(tenant_id, models)

    bench.rules.priced = counted  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="5 new models"):
        await bench.worker.run()
    # A run stops after as many as it may look at, whatever came of them.
    assert set(tried) == broken and await bench.events() == []
    with pytest.raises(RuntimeError, match="4 new models"):
        await bench.worker.run()
    # Those that failed go last, so they never keep a newer one waiting.
    assert tried[5] == fine and len(tried) == 10
    assert [item.resource.id for item in await bench.events()] == [fine]
    bench.rules.priced = priced  # type: ignore[method-assign]
    await bench.worker.run()
    assert len(await bench.events()) == 6


async def test_records_audit_entry_and_notice_are_saved_together_or_not_at_all(
    bench: Bench,
) -> None:
    await bench.centers(2)
    await bench.publish(1)
    await bench.classify("small")
    await bench.worker.run()
    [event] = await bench.events()
    [first, second] = await bench.adds()
    before = (len(bench.audits()), len(bench.notices()))
    again = first.model_copy(update={"id": "another", "etag": None})
    # The second is already there, so the first isn't saved either.
    for records in (
        [again, second.model_copy(update={"etag": None})],
        [again, second.model_copy(update={"etag": "an older version"})],
        [again, event.model_copy(update={"etag": None})],
    ):
        with pytest.raises(ConflictError):
            await bench.store.record(records, audit())
    assert await bench.store.get_adoption(TENANT, "another") is None
    assert (len(bench.audits()), len(bench.notices())) == before


def _add(number: int, **values: Any) -> Adoption:
    return Adoption.model_validate(
        {
            "id": f"add-{number:03}",
            "tenant_id": TENANT,
            "created_at": NOW + number * MINUTE,
            "cost_center_id": CENTER,
            "cost_center_name": "Research",
            "resource": {"kind": "modelApi", "id": f"model-{number}"},
            "model_created_at": NOW,
            "model_name": f"Model {number}",
            "class_key": "small",
            "event_id": f"event-{number}",
            "policy_id": "policy",
            "policy_revision": 1,
            "rule": rule(),
            "saved_by": "author",
            "saved_as": "administrator",
            "bounds_revision": 1,
            "digest": "digest",
            "status": "held",
            **values,
        }
    )


async def test_the_list_is_the_newest_of_what_was_asked_for(bench: Bench) -> None:
    for number in range(0, 520, 40):
        await bench.store.record([_add(item) for item in range(number, number + 40)], audit())
    await bench.store.record(
        [_add(900, status="dismissed"), _add(901, cost_center_id="other", status="blocked")],
        audit(),
    )
    found = await bench.review.list_adoptions(ACTOR)
    assert len(found) == 500 and [item.id for item in found[:2]] == ["add-901", "add-519"]
    rest = await bench.review.list_adoptions(ACTOR, skip=500)
    assert [item.id for item in rest] == [f"add-{number:03}" for number in range(20, -1, -1)]
    assert await bench.review.list_adoptions(ACTOR, skip=521) == []
    [other] = await bench.review.list_adoptions(ACTOR, cost_center_id="other")
    assert other.id == "add-901"
    [gone] = await bench.review.list_adoptions(ACTOR, statuses=[AdoptionStatus.DISMISSED])
    assert gone.id == "add-900"
    assert [item.id for item in await bench.store.adoptions_of(TENANT, "event-7")] == ["add-007"]
    assert await bench.store.list_adoptions("another", statuses=EVERY) == []
    assert await bench.store.get_adoption("another", "add-900") is None


async def test_the_records_have_what_the_parts_still_to_come_need(bench: Bench) -> None:
    """An earlier version refuses a record with a field it doesn't know, so none can come later."""

    await bench.rules_for(CENTER)
    await bench.publish(1)
    await bench.classify("small")
    await bench.worker.run()
    [add], [event] = await bench.adds(), await bench.events()
    assert {"automatic", "accessSynced", "decidedBy", "decidedAs", "decidedAt"} <= set(
        add.model_dump(by_alias=True)
    )
    assert "added" in event.model_dump(by_alias=True)
    for status in ("held", "blocked", "added", "dismissed", "superseded"):
        for decided in ("administrator", "contact", "system"):
            _add(1, status=status, decided_as=decided)


async def test_the_notice_is_one_an_earlier_version_can_read(bench: Bench) -> None:
    await bench.rules_for(CENTER)
    model = await bench.publish(1)
    await bench.classify("small")
    await bench.worker.run()
    [notice] = bench.notices()
    assert notice["eventType"] == "request.pendingReview"
    assert notice["audience"]["includeAdministrators"] is True
    subject = {name: item for name, item in notice["subject"].items() if item is not None}
    assert set(subject) == {"resource", "integration"} and subject["resource"]["id"] == model
    assert notice["data"]["resourceName"] == "Model 001"
    if isinstance(bench.store, InMemoryModelAdoptionRepository):
        [event] = bench.store.notification_events.values()
        assert notification_title(event) == "MOSAIC: Model 001 is new and needs your review"
        assert request_path(event.subject, "admin") == "/entitlements?tab=newModels"
        assert request_path(event.subject, "portal") is None


async def test_the_audit_says_what_was_held_without_the_names_people_typed(bench: Bench) -> None:
    await bench.rules_for(CENTER, rule(name="Private words"))
    before = len(bench.audits())
    await bench.publish(1)
    await bench.classify("small")
    await bench.worker.run()
    [entry] = bench.audits()[before:]
    assert entry["action"] == "modelAdoption.evaluated"
    assert entry["details"]["held"] == [CENTER] and entry["details"]["blocked"] == []
    assert entry["details"]["classKey"] == "small"
    assert entry["actorObjectId"] == ADOPTION_ACTOR and "Private words" not in str(entry)


@pytest.mark.parametrize("who", ["preview", "worker"])
async def test_no_store_is_read_once_for_each_limit(bench: Bench, who: str) -> None:
    await bench.rules_for(CENTER)
    new = 0

    async def reads(limits: int) -> Counter[str]:
        nonlocal new
        new += 1
        await bench.publish(new)
        await bench.classify("small")
        await bench.change_center(
            limits=[
                CostCenterLimit(resource=item, person=PersonLimits(calls_per_minute=5))
                for item in [*bench.resources, *others][:limits]
            ]
        )
        log.clear()
        if who == "worker":
            await bench.worker.run()
        else:
            await bench.preview(rule(), resource={"kind": "modelApi", "id": f"model-{new}"})
        return Counter(log)

    others = [
        EntitlementResource(kind="modelApi", id=await bench.publish(number, NOW - DAY))
        for number in range(50, 60)
    ]
    log: Counter[str] = Counter()
    watch(log, bench.gateways, bench.cost_center_records)
    assert await reads(3) == await reads(13)
    assert log["get_mcp_server"] == log["get_model_pool"] == 0


# -- looking again, and deciding against it ------------------------------------------------------


async def held(bench: Bench) -> Adoption:
    await bench.rules_for(CENTER)
    await bench.publish(1)
    await bench.classify("small")
    await bench.worker.run()
    [add] = await bench.adds()
    return add


async def test_a_check_decides_again_and_saves_what_it_finds(bench: Bench) -> None:
    add = await held(bench)
    bench.now += DAY
    same = await bench.review.check(ACTOR, add.id)
    # Nothing it depends on has changed, so what a person would approve is the same.
    assert (same.status, same.digest) == ("held", add.digest)
    assert [item.action for item in same.history] == ["held", "checked"]
    assert same.history[-1].actor == ACTOR.object_id and same.updated_at == bench.now

    await bench.switch(True, max_pooled_monthly_tokens=500)
    blocked = await bench.review.check(ACTOR, add.id)
    assert blocked.status == "blocked" and blocked.digest != add.digest
    await bench.switch(True)
    again = await bench.review.check(ACTOR, add.id)
    assert (again.status, again.digest) == ("held", add.digest)
    assert (await bench.review.get(ACTOR, add.id)).model_copy(update={"etag": None}) == (
        again.model_copy(update={"etag": None})
    )
    assert [item["action"] for item in bench.audits()[-1:]] == ["modelAdoption.checked"]


async def test_a_check_uses_the_rule_as_it_was_when_the_model_was_new(bench: Bench) -> None:
    add = await held(bench)
    await bench.rules_for(
        CENTER, rule(limits={"kind": "explicit", "pool": {"monthly_tokens": 1}}), enabled=False
    )
    checked = await bench.review.check(ACTOR, add.id)
    assert (checked.pool, checked.rule, checked.status) == (add.pool, add.rule, "held")


async def test_a_model_whose_class_the_rule_no_longer_covers_is_blocked(bench: Bench) -> None:
    add = await held(bench)
    await bench.classify("standard")
    checked = await bench.review.check(ACTOR, add.id)
    assert checked.status == "blocked" and checked.class_key == "standard"
    assert [item.code for item in checked.checks if item.result == "block"] == ["classChanged"]
    await bench.classify("small")
    assert (await bench.review.check(ACTOR, add.id)).digest == add.digest


@pytest.mark.parametrize("mode", ["hold", "add"])
async def test_a_model_whose_class_was_taken_away_is_blocked_without_one(
    bench: Bench, mode: str
) -> None:
    await bench.rules_for(CENTER, rule(mode=mode))
    await bench.publish(1)
    await bench.classify("small")
    await bench.worker.run()
    [add] = await bench.adds()
    await bench.classify()
    checked = await bench.review.check(ACTOR, add.id)
    assert (checked.status, checked.class_key) == ("blocked", "")
    assert [item.code for item in checked.checks if item.result == "block"] == ["classChanged"]
    await bench.classify("small")
    assert (await bench.review.check(ACTOR, add.id)).digest == add.digest


@pytest.mark.parametrize("why", ["modelReplaced", "modelGone", "centerGone", "setByHand"])
async def test_an_add_that_has_lost_its_point_is_superseded(bench: Bench, why: str) -> None:
    add = await held(bench)
    if why == "modelReplaced":
        await bench.made(add.resource.id, bench.now + DAY)
    elif why == "modelGone":
        del bench.gateways.model_apis[add.resource.id]
    elif why == "centerGone":
        bench.drop_center(CENTER)
    else:
        await bench.change_center(
            limits=[CostCenterLimit(resource=add.resource, pool=PooledQuota(monthly_calls=5))]
        )
    found = await bench.review.check(ACTOR, add.id)
    assert (found.status, found.decided_as, found.decided_by) == ("superseded", "system", None)
    assert found.history[-1].action == "superseded" and found.history[-1].note
    assert await bench.review.list_adoptions(ACTOR) == []
    with pytest.raises(ConflictError) as refused:
        await bench.review.check(ACTOR, add.id)
    assert refused.value.details == {"reason": "notHeld", "status": "superseded"}


async def test_a_model_that_is_unpublished_for_now_stays_held(bench: Bench) -> None:
    add = await held(bench)
    publication = await bench.gateways.get_publication(TENANT, "publication-1")
    assert publication is not None
    await bench.gateways.save_publication(
        publication.model_copy(
            update={"resources": [], "status": "draft", "last_applied_at": None}
        ),
        audit(),
    )
    with pytest.raises(ConflictError) as refused:
        await bench.review.check(ACTOR, add.id)
    assert refused.value.details["reason"] == "notPublished"
    assert await bench.review.get(ACTOR, add.id) == add


async def test_dismissing_works_with_the_switch_off_and_checking_does_not(bench: Bench) -> None:
    add = await held(bench)
    await bench.switch(False)
    with pytest.raises(ConflictError) as refused:
        await bench.review.check(ACTOR, add.id)
    assert refused.value.details["reason"] == "off"
    done = await bench.review.dismiss(ACTOR, add.id, AdoptionDismissal(note=" Not  this one "))
    assert (done.status, done.decided_by, done.decided_as) == (
        "dismissed", ACTOR.object_id, "administrator",
    )
    assert done.decided_at == bench.now and done.history[-1].note == "Not this one"
    # What someone typed is on the add, and not in the audit.
    assert bench.audits()[-1]["action"] == "modelAdoption.dismissed"
    assert "Not this one" not in str(bench.audits())
    with pytest.raises(ConflictError) as refused:
        await bench.review.dismiss(ACTOR, add.id, AdoptionDismissal())
    assert refused.value.details["reason"] == "notHeld"
    await bench.switch(True)
    await bench.worker.run()
    # The model was looked at before, so nobody is asked again.
    assert [item.status for item in await bench.adds()] == ["dismissed"]


async def test_of_two_decisions_at_once_only_one_is_saved(bench: Bench) -> None:
    add = await held(bench)
    read = bench.store.get_adoption

    async def before_the_other(*_: Any) -> Adoption:
        bench.store.get_adoption = read  # type: ignore[method-assign]
        await bench.review.dismiss(ACTOR, add.id, AdoptionDismissal())
        return add

    bench.store.get_adoption = before_the_other  # type: ignore[method-assign]
    with pytest.raises(ConflictError) as refused:
        await bench.review.check(ACTOR, add.id)
    assert refused.value.details["reason"] == "adoptionChanged"
    assert (await bench.review.get(ACTOR, add.id)).status == "dismissed"


async def test_an_add_keeps_its_last_twenty_entries(bench: Bench) -> None:
    add = await held(bench)
    for _ in range(25):
        await bench.review.check(ACTOR, add.id)
    history = (await bench.review.get(ACTOR, add.id)).history
    assert len(history) == 20 and {item.action for item in history} == {"checked"}


async def test_an_add_nobody_has_is_not_found(bench: Bench) -> None:
    with pytest.raises(NotFoundError):
        await bench.review.check(ACTOR, "nothing")


# -- a deployment, for now -----------------------------------------------------------------------


def test_a_deployment_looks_for_new_models_every_five_minutes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker waits for the switch, which starts off."""

    named: dict[str, dict[str, Any]] = {}
    schedule = main.ScheduledFeatureWorker.__init__

    def noted(self: Any, *args: Any, **values: Any) -> None:
        named[values["name"]] = {**values, "action": args[2]}
        schedule(self, *args, **values)

    monkeypatch.setattr(main.ScheduledFeatureWorker, "__init__", noted)
    with client("Admin", "User") as admin:
        worker = named["modelAdoption"]
        assert (worker["interval_seconds"], worker["timeout_seconds"]) == (300, 300)
        assert worker["action"].__self__.__class__ is AdoptionWorker
        assert ok(admin.get(f"{ROUTES}/settings"))["enabled"] is False
        update = {"expectedRevision": 0, "bounds": {}, "enabled": True}
        on = ok(admin.put(f"{ROUTES}/settings", json=update))
        assert on["enabled"] is True and on["startedAt"]
        assert ok(admin.get(f"{ROUTES}/adoptions")) == []


# -- the routes ----------------------------------------------------------------------------------


def test_the_routes_list_show_and_dismiss_what_is_held() -> None:
    with client("Admin", "User") as admin:
        store = cast(Any, admin.app).state.model_adoption_repository
        asyncio.run(store.record([_add(1), _add(2, cost_center_id="other")], audit()))
        asyncio.run(store.record([_add(3, status="dismissed")], audit()))
        held = ok(admin.get(f"{ROUTES}/adoptions"))
        assert [item["id"] for item in held] == ["add-002", "add-001"]
        only = ok(admin.get(f"{ROUTES}/adoptions", params={"costCenterId": "other"}))
        assert [item["id"] for item in only] == ["add-002"]
        both = ok(admin.get(f"{ROUTES}/adoptions", params={"status": ["held", "dismissed"]}))
        assert len(both) == 3
        assert admin.get(f"{ROUTES}/adoptions", params={"status": "odd"}).status_code == 422
        assert ok(admin.get(f"{ROUTES}/adoptions/add-001")) == held[1]
        off = admin.post(f"{ROUTES}/adoptions/add-001/check")
        assert off.status_code == 409
        # The note is optional, and so is sending anything.
        bare = ok(admin.post(f"{ROUTES}/adoptions/add-002/dismiss"))
        assert bare["status"] == "dismissed" and bare["history"][-1]["note"] is None
        done = ok(admin.post(f"{ROUTES}/adoptions/add-001/dismiss", json={"note": "No"}))
        assert done["status"] == "dismissed" and done["history"][-1]["note"] == "No"
        for method, path in (
            *(("GET", ""), ("POST", "/check"), ("POST", "/dismiss"), ("POST", "/approve")),
        ):
            body = {"expectedDigest": "digest"} if path == "/approve" else {}
            missing = admin.request(method, f"{ROUTES}/adoptions/nothing{path}", json=body)
            assert missing.status_code == 404, path


def test_only_an_administrator_reaches_them() -> None:
    with client("User") as person:
        for method, path in (
            ("GET", ""),
            ("GET", "/add-001"),
            ("POST", "/add-001/check"),
            ("POST", "/add-001/approve"),
            ("POST", "/add-001/dismiss"),
        ):
            answer = person.request(method, f"{ROUTES}/adoptions{path}", json={})
            assert answer.status_code == 403, path
