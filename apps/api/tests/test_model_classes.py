"""Model classes: what may be saved, who may save it, and that nothing older reads it. ADR 0058."""

import ast
import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import mosaic_api.repositories as repositories
import pytest
from azure.cosmos.aio import CosmosClient
from conftest import reviewed_unpublish
from fastapi.testclient import TestClient
from mosaic_api.config import Settings
from mosaic_api.domain import ModelApi, deterministic_id, utc_now
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.main import create_app
from mosaic_api.model_classes import (
    MAX_ASSIGNMENTS,
    MAX_CLASSES,
    ModelClassSettingsUpdate,
    ModelClassSettingsView,
    default_model_class_settings,
)
from mosaic_api.model_pools import ModelPool, PoolModel
from mosaic_api.notifications import NotificationEventType, NotificationSubject
from mosaic_api.repositories import (
    CostCenterRepository,
    InMemoryCostCenterRepository,
    InMemoryGatewayRepository,
)
from mosaic_api.repositories.cosmos_cost_centers import CosmosCostCenterRepository
from mosaic_api.repositories.memory_model_adoption import InMemoryModelAdoptionRepository
from mosaic_api.services import model_access, model_classes
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_classes import ModelClassService
from pydantic import ValidationError as ModelValidationError
from test_cost_centers import ok
from test_governed_lifecycle import ACTOR as PUBLISHER
from test_governed_lifecycle import Harness
from test_model_access_repositories import Cosmos, audit, gateway_repository, lease_fence

TENANT = "tenant"
ACTOR = Actor(tenant_id=TENANT, object_id="admin-1", name="Ada", username="ada@example.test")
CLASSES = [
    {"key": "frontier", "label": "Frontier"},
    {"key": "small", "label": "Small", "description": "Cheap and quick"},
]
MODEL = {"kind": "modelApi", "id": "gpt"}
POOLED = {"kind": "poolModel", "id": "shared", "scope_id": "pool-a"}
# When the desk's models were made, and when one was made again. Both are before any class is given.
MADE = datetime(2026, 12, 1, 9, 30, 0, 123456, tzinfo=UTC)
REMADE = datetime(2026, 12, 2, 9, 30, 0, 123456, tzinfo=UTC)


def choice(resource: dict[str, Any], key: str, made: datetime = MADE) -> dict[str, Any]:
    chosen = {"resource": resource, "class_key": key}
    return chosen | ({"model_created_at": made} if resource["kind"] == "modelApi" else {})


def rules(*assignments: dict[str, Any], classes: Any = CLASSES, **values: Any) -> dict[str, Any]:
    return {"classes": classes, "assignments": list(assignments), **values}


# -- what may be saved ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("values", "message"),
    [
        (rules(classes=[{"key": "Small", "label": "Small"}]), "pattern"),
        (rules(classes=[{"key": "s" * 33, "label": "Small"}]), "pattern"),
        (rules(classes=[{"key": "small", "label": " \n "}]), "printable"),
        (rules(classes=[{"key": "small", "label": "x" * 81}]), "80"),
        (rules(classes=[{**CLASSES[1], "description": "\x07"}]), "printable"),
        (rules(classes=[CLASSES[1], CLASSES[1]]), "its own key"),
        (
            rules(classes=[CLASSES[1], {"key": "tiny", "label": "SMALL"}]),
            "Two classes are named Small",
        ),
        (rules(choice(MODEL, "medium")), "isn't a class"),
        (rules(choice(MODEL, "small"), choice(MODEL, "frontier")), "one class"),
        (rules(choice({"kind": "mcpServer", "id": "tools"}, "small")), "exact model"),
        (rules(choice({"kind": "product", "id": "p", "scope_id": "g"}, "small")), "exact model"),
        # Otherwise one model could be named twice and hold two classes.
        (rules(choice({**MODEL, "scope_id": "elsewhere"}, "small")), "scopeId"),
        (rules(choice(MODEL, "small") | {"set_by": "someone-else"}), "Extra inputs"),
        # Without it, nothing says which of two models under one ID is meant.
        (rules({"resource": MODEL, "class_key": "small"}), "needs modelCreatedAt"),
        (rules(choice(POOLED, "small") | {"model_created_at": MADE}), "needs modelCreatedAt"),
    ],
)
def test_what_may_not_be_saved(values: dict[str, Any], message: str) -> None:
    with pytest.raises(ModelValidationError, match=message):
        ModelClassSettingsUpdate.model_validate(values)


def test_there_is_a_limit_to_classes_and_to_classified_models() -> None:
    many = [{"key": f"c{index}", "label": f"C {index}"} for index in range(MAX_CLASSES + 1)]
    assert len(ModelClassSettingsUpdate.model_validate(rules(classes=many[:-1])).classes) == 20
    with pytest.raises(ModelValidationError):
        ModelClassSettingsUpdate.model_validate(rules(classes=many))
    models = [
        choice({"kind": "modelApi", "id": f"m{index}"}, "small")
        for index in range(MAX_ASSIGNMENTS + 1)
    ]
    assert len(ModelClassSettingsUpdate.model_validate(rules(*models[:-1])).assignments) == 2000
    with pytest.raises(ModelValidationError):
        ModelClassSettingsUpdate.model_validate(rules(*models))


# -- the service, over both stores ---------------------------------------------------------------


class LeasesInCosmos(InMemoryGatewayRepository):
    """Models in memory, and leases in the account that holds the records they guard."""

    def __init__(self, cosmos: Cosmos) -> None:
        super().__init__()
        leases = gateway_repository(cosmos)
        self.acquire_scope_lease = leases.acquire_scope_lease  # type: ignore[method-assign]
        self.renew_scope_lease = leases.renew_scope_lease  # type: ignore[method-assign]
        self.release_scope_lease = leases.release_scope_lease  # type: ignore[method-assign]


class Desk:
    """One tenant with a published model, and one model ID that two pools both offer."""

    def __init__(self, backend: str) -> None:
        self.cosmos = Cosmos()
        self.records: CostCenterRepository = (
            InMemoryCostCenterRepository()
            if backend == "memory"
            else CosmosCostCenterRepository(
                cast(CosmosClient, self.cosmos), "db", "desired", "audit"
            )
        )
        self.gateways = (
            InMemoryGatewayRepository() if backend == "memory" else LeasesInCosmos(self.cosmos)
        )
        self.adoption = InMemoryModelAdoptionRepository()
        self.service = ModelClassService(
            self.records, gateway_repository=self.gateways, adoption_repository=self.adoption
        )

    async def take_over_lease(self) -> None:
        """What happens to a holder that stalls until its lease runs out. Nothing, without one."""

        scope = model_classes.ADOPTION_SCOPE
        if isinstance(self.gateways, LeasesInCosmos):
            lease = self.cosmos.containers["desired"].items.get(
                (TENANT, deterministic_id("scopeLease", TENANT, scope))
            )
            if lease is None:
                return
            lease["expiresAt"] = (utc_now() - timedelta(seconds=1)).isoformat()
        else:
            held = self.gateways.scope_leases.get((TENANT, scope))
            if held is None:
                return
            self.gateways.scope_leases[(TENANT, scope)] = (held[0], utc_now())
        await self.gateways.acquire_scope_lease(TENANT, scope, "another", lease_seconds=60)

    async def publish(self, name: str, tenant: str = TENANT) -> ModelApi:
        return await self.gateways.save_model_api(
            ModelApi(
                id=name,
                tenant_id=tenant,
                gateway_id="gateway",
                api_name=name,
                display_name=name,
                path=name,
                publication_id=f"publication-{name}",
                created_at=MADE,
            ),
            audit(),
        )

    async def replace(self, name: str) -> None:
        """Remove the model and publish another under its name, which has the same ID."""

        old = await self.gateways.get_model_api(TENANT, name)
        assert old is not None
        await self.gateways.delete_model_api(old, audit())
        await self.gateways.save_model_api(
            old.model_copy(update={"created_at": REMADE}), audit()
        )

    async def open(self) -> "Desk":
        await self.publish("gpt")
        for pool in ("pool-a", "pool-b"):
            await self.gateways.save_model_pool(
                ModelPool(
                    id=pool,
                    tenant_id=TENANT,
                    gateway_id="gateway",
                    display_name=pool,
                    api_name=pool,
                    api_path=pool,
                    fragment_name=pool,
                    product_name=pool,
                    subscription_name=pool,
                    models=[
                        PoolModel(
                            id="shared",
                            public_name="shared",
                            display_name="Shared",
                            backend_pool_name=pool,
                        )
                    ],
                ),
                audit(),
            )
        return self

    async def save(self, *assignments: dict[str, Any], **values: Any) -> ModelClassSettingsView:
        revision = values.pop("revision", (await self.service.get(ACTOR)).revision)
        return await self.service.save(
            ACTOR,
            ModelClassSettingsUpdate.model_validate(
                rules(*assignments, revision=revision, **values)
            ),
        )

    def audits(self) -> list[dict[str, Any]]:
        """Each class change's audit entry as it is stored, oldest first."""

        if isinstance(self.records, InMemoryCostCenterRepository):
            found = [
                item.model_dump(mode="json", by_alias=True)
                for item in self.records.audit_events.values()
            ]
        else:
            found = list(self.cosmos.containers["audit"].items.values())
        return sorted(
            (item for item in found if item["action"] == "modelClasses.updated"),
            key=lambda item: item["createdAt"],
        )


@pytest.fixture(params=["memory", "cosmos"])
async def desk(request: pytest.FixtureRequest) -> Desk:
    return await Desk(request.param).open()


def held(view: ModelClassSettingsView) -> dict[tuple[str, str | None], str]:
    return {
        (item.resource.id, item.resource.scope_id): item.class_key for item in view.assignments
    }


async def test_a_class_is_read_back_for_the_exact_model_only(desk: Desk) -> None:
    start = await desk.service.get(ACTOR)
    assert start.revision is None and start.assignments == []
    assert [item.key for item in start.classes] == [
        "frontier", "standard", "small", "reasoning", "embedding", "image",
    ]
    other = {**POOLED, "scope_id": "pool-b"}
    view = await desk.save(choice(POOLED, "small"), choice(other, "frontier"))
    # The same model ID in two pools is two models, and the unclassified one has no class at all.
    assert held(view) == {("shared", "pool-a"): "small", ("shared", "pool-b"): "frontier"}
    assert held(await desk.service.get(ACTOR)) == held(view)
    assert {item.set_by for item in view.assignments} == {ACTOR.object_id}


async def test_what_is_read_as_json_can_be_sent_back_exactly(desk: Desk) -> None:
    await desk.save(choice(MODEL, "small"), choice(POOLED, "frontier"))
    seen = (await desk.service.get(ACTOR)).model_dump(mode="json", by_alias=True)
    for item in seen["assignments"]:
        del item["setBy"], item["setAt"]
    view = await desk.service.save(ACTOR, ModelClassSettingsUpdate.model_validate(seen))
    assert view.revision == seen["revision"] and len(desk.audits()) == 1


async def test_nobody_sees_or_names_another_tenants_models(desk: Desk) -> None:
    await desk.publish("theirs", tenant="other")
    await desk.save(choice(MODEL, "small"))
    stranger = Actor(tenant_id="other", object_id="admin-2")
    assert (await desk.service.get(stranger)).assignments == []
    with pytest.raises(ValidationError) as refused:
        await desk.save(choice({"kind": "modelApi", "id": "theirs"}, "small"))
    assert refused.value.details["reason"] == "unknownModel"


async def test_the_second_of_two_saves_from_one_revision_is_refused(desk: Desk) -> None:
    for _ in range(2):  # Once when nothing is stored yet, and once over what is.
        revision = (await desk.service.get(ACTOR)).revision
        kept = await desk.save(
            choice(MODEL, "small" if revision is None else "frontier"), revision=revision
        )
        with pytest.raises(ConflictError) as refused:
            await desk.save(revision=revision)
        assert refused.value.details["reason"] == "modelClassesChanged"
        assert held(await desk.service.get(ACTOR)) == held(kept)


@pytest.mark.parametrize("saved_before", [False, True])
async def test_two_saves_that_both_passed_the_revision_check_keep_only_one(
    desk: Desk, saved_before: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lease ran out, so nothing kept them apart. The store still refuses the second."""

    @asynccontextmanager
    async def ran_out(*_: Any, **__: Any) -> AsyncIterator[Any]:
        yield fence

    # One fence for both, so only the record's own version is left to tell them apart.
    fence = await lease_fence(desk.gateways)
    monkeypatch.setattr(model_classes, "scope_lease", ran_out)
    monkeypatch.setattr(model_classes, "leased_write", ran_out)

    if saved_before:
        await desk.save()
    revision = (await desk.service.get(ACTOR)).revision
    read = desk.gateways.list_model_apis
    checked: list[str] = []
    both = asyncio.Event()

    async def together(tenant_id: str, **values: Any) -> list[ModelApi]:
        # The service reads the models after it has compared the revision, and before it writes.
        if len(checked) < 2:
            checked.append(tenant_id)
            assert len(desk.audits()) == saved_before
            if len(checked) == 2:
                both.set()
            await both.wait()
        return await read(tenant_id, **values)

    desk.gateways.list_model_apis = together  # type: ignore[method-assign]
    updates = [
        ModelClassSettingsUpdate.model_validate(rules(choice(MODEL, key), revision=revision))
        for key in ("small", "frontier")
    ]
    async with asyncio.timeout(10):
        results = await asyncio.gather(
            *(desk.service.save(ACTOR, item) for item in updates), return_exceptions=True
        )
    assert len(checked) == 2
    refused = [item for item in results if isinstance(item, ConflictError)]
    assert [item.details["reason"] for item in refused] == ["modelClassesChanged"], results
    assert len(desk.audits()) == 1 + saved_before


async def test_a_class_a_model_still_has_cannot_be_removed(desk: Desk) -> None:
    await desk.save(choice(MODEL, "small"))
    # Not even together with the model's class: that would unclassify models nobody looked at.
    with pytest.raises(ConflictError) as refused:
        await desk.save(classes=CLASSES[:1])
    assert refused.value.details == {"reason": "classInUse", "classes": ["small"], "models": 1}
    assert held(await desk.service.get(ACTOR)) == {("gpt", None): "small"}
    await desk.save(choice(MODEL, "frontier"))
    view = await desk.save(choice(MODEL, "frontier"), classes=CLASSES[:1])
    assert [item.key for item in view.classes] == ["frontier"]


async def test_a_model_that_is_gone_is_refused_when_saved_and_left_out_when_read(
    desk: Desk,
) -> None:
    for gone in (
        {"kind": "modelApi", "id": "gone"},
        {**POOLED, "id": "gone"},
        {**POOLED, "scope_id": "pool-gone"},
    ):
        with pytest.raises(ValidationError) as refused:
            await desk.save(choice(gone, "small"))
        assert refused.value.details["reason"] == "unknownModel"
    await desk.save(choice(MODEL, "small"))
    model = await desk.gateways.get_model_api(TENANT, "gpt")
    assert model is not None
    await desk.gateways.delete_model_api(model, audit())
    assert (await desk.service.get(ACTOR)).assignments == []
    # Nothing has the class any more, so it can go, and the leftover goes with it.
    await desk.save(classes=CLASSES[:1])
    assert desk.audits()[-1]["details"] == {
        "classesRemoved": ["small"],
        "models": [{"resource": {"kind": "modelApi", "id": "gpt"}, "from": "small", "to": None}],
    }


async def test_a_new_model_under_an_old_ones_id_starts_without_a_class(desk: Desk) -> None:
    """A model's ID comes from its gateway and API name, so publishing again brings it back."""

    await desk.save(choice(MODEL, "small"))
    await desk.replace("gpt")
    assert (await desk.service.get(ACTOR)).assignments == []
    # It can be given one, by naming the new model.
    view = await desk.save(choice(MODEL, "frontier", REMADE))
    assert held(view) == {("gpt", None): "frontier"}
    assert view.assignments[0].model_created_at == REMADE


@pytest.mark.parametrize("had_a_class", [False, True])
async def test_a_save_written_before_a_model_was_replaced_is_refused(
    desk: Desk, had_a_class: bool
) -> None:
    """The classes didn't change, so the revision alone can't tell."""

    if had_a_class:
        await desk.save(choice(MODEL, "small"))
    before = await desk.service.get(ACTOR)
    await desk.replace("gpt")
    with pytest.raises(ConflictError) as refused:
        await desk.save(choice(MODEL, "small"), revision=before.revision)
    assert refused.value.details["reason"] == "modelReplaced"
    after = await desk.service.get(ACTOR)
    assert after.revision == before.revision and after.assignments == []
    assert len(desk.audits()) == had_a_class


async def test_a_model_replaced_while_its_class_is_saved_does_not_get_it(desk: Desk) -> None:
    """The save read the first model, and the second was there before the save was written."""

    read = desk.gateways.list_model_apis
    replaced: list[str] = []

    async def then_replaced(tenant_id: str, **values: Any) -> list[ModelApi]:
        found = await read(tenant_id, **values)
        if not replaced:
            replaced.append("gpt")
            assert desk.audits() == []
            await desk.replace("gpt")
        return found

    update = ModelClassSettingsUpdate.model_validate(rules(choice(MODEL, "small"), revision=None))
    desk.gateways.list_model_apis = then_replaced  # type: ignore[method-assign]
    view = await desk.service.save(ACTOR, update)
    assert replaced and len(desk.audits()) == 1
    # The answer says which model it saved the class for, and that isn't the one there now.
    assert [item.model_created_at for item in view.assignments] == [MADE]
    assert (await desk.service.get(ACTOR)).assignments == []


async def test_unpublishing_keeps_a_class_and_removing_the_model_ends_it() -> None:
    harness = Harness()
    await harness.setup()
    await harness.govern()
    await harness.apply()
    classes = ModelClassService(
        harness.cost_center_records,
        gateway_repository=harness.gateways,
        adoption_repository=InMemoryModelAdoptionRepository(),
    )
    model = await harness.gateways.get_model_api(PUBLISHER.tenant_id, harness.model_id)
    assert model is not None
    chosen = choice({"kind": "modelApi", "id": model.id}, "small", model.created_at)
    await classes.save(PUBLISHER, ModelClassSettingsUpdate.model_validate(rules(chosen)))
    grants_before = harness.entitlements.entitlements.copy()
    await reviewed_unpublish(harness.service, PUBLISHER, harness.publication_id)
    await harness.service.wait_for_idle()
    publication = await harness.service.get_publication(PUBLISHER, harness.publication_id)
    assert publication.unpublished_at is not None
    assert held(await classes.get(PUBLISHER)) == {(harness.model_id, None): "small"}
    await harness.gateway_service.delete_model_api(PUBLISHER, harness.model_id)
    assert (await classes.get(PUBLISHER)).assignments == []
    assert harness.entitlements.entitlements == grants_before
    await harness.close()


async def test_each_save_has_one_audit_entry_with_only_keys_and_models(desk: Desk) -> None:
    await desk.save(choice(MODEL, "small"))
    renamed = [CLASSES[0], {"key": "small", "label": "Compact", "description": "Private words"}]
    await desk.save(choice(MODEL, "frontier"), choice(POOLED, "small"), classes=renamed)
    await desk.save(choice(POOLED, "small"), classes=renamed[::-1])
    gpt = {"kind": "modelApi", "id": "gpt"}
    pooled = {"kind": "poolModel", "id": "shared", "scopeId": "pool-a"}
    entries = desk.audits()
    assert [item["details"] for item in entries] == [
        # The first save is compared with the classes everyone saw before it.
        {
            "firstSave": True,
            "classesRemoved": ["standard", "reasoning", "embedding", "image"],
            "classesEdited": ["small"],
            "models": [{"resource": gpt, "from": None, "to": "small"}],
        },
        {
            "classesEdited": ["small"],
            "models": [
                {"resource": gpt, "from": "small", "to": "frontier"},
                {"resource": pooled, "from": None, "to": "small"},
            ],
        },
        {
            "classOrder": ["small", "frontier"],
            "models": [{"resource": gpt, "from": "frontier", "to": None}],
        },
    ]
    assert {item["actorObjectId"] for item in entries} == {ACTOR.object_id}
    assert {item["resourceType"] for item in entries} == {"modelAdoption"}
    assert "Compact" not in str(entries) and "Private words" not in str(entries)


async def test_saving_what_is_already_there_writes_nothing(desk: Desk) -> None:
    first = await desk.save(choice(MODEL, "small"))
    again = await desk.save(choice(MODEL, "small"))
    assert again == first
    assert len(desk.audits()) == 1


async def test_a_save_answers_with_what_it_saved_and_not_with_what_came_next(desk: Desk) -> None:
    commit = desk.records.save_model_class_settings

    async def then_another(settings: Any, entry: Any, fence: Any) -> Any:
        saved = await commit(settings, entry, fence)
        await commit(saved.model_copy(update={"assignments": []}), audit(), fence)
        return saved

    desk.records.save_model_class_settings = then_another  # type: ignore[method-assign]
    view = await desk.save(choice(MODEL, "small"))
    latest = await desk.service.get(ACTOR)
    assert held(view) == {("gpt", None): "small"} and latest.assignments == []
    # Its version is the one it saved, so the next save over it is refused.
    assert view.revision and view.revision != latest.revision
    with pytest.raises(ConflictError):
        await desk.save(choice(MODEL, "frontier"), revision=view.revision)


@pytest.mark.parametrize("changes", [True, False])
async def test_a_save_stops_when_someone_took_over_its_lease(desk: Desk, changes: bool) -> None:
    """Even one with nothing to write: what it read may not be what's saved any more."""

    view = await desk.save(choice(MODEL, "small"))
    read = desk.gateways.list_model_apis

    async def too_slow(tenant_id: str, **values: Any) -> list[ModelApi]:
        found = await read(tenant_id, **values)
        await desk.take_over_lease()
        return found

    desk.gateways.list_model_apis = too_slow  # type: ignore[method-assign]
    with pytest.raises(ConflictError, match="took too long"):
        await desk.save(
            choice(MODEL, "frontier" if changes else "small"), revision=view.revision
        )
    assert len(desk.audits()) == 1


async def test_a_write_gives_up_before_its_lease_can_run_out(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stalls(*_: Any) -> Any:
        await asyncio.sleep(60)

    monkeypatch.setattr(model_access, "LEASED_WRITE_SECONDS", 0.05)
    desk.records.save_model_class_settings = stalls  # type: ignore[method-assign]
    with pytest.raises(ConflictError, match="took too long"):
        await desk.save(choice(MODEL, "small"))


async def test_who_set_a_class_stays_until_the_class_changes(desk: Desk) -> None:
    before = (await desk.save(choice(MODEL, "small"))).assignments[0]
    second = Actor(tenant_id=TENANT, object_id="admin-2")
    revision = (await desk.service.get(second)).revision
    update = ModelClassSettingsUpdate.model_validate(
        rules(choice(MODEL, "small"), choice(POOLED, "small"), revision=revision)
    )
    view = await desk.service.save(second, update)
    by_id = {item.resource.id: item for item in view.assignments}
    assert by_id["gpt"] == before
    assert by_id["shared"].set_by == "admin-2"


# -- the stores ----------------------------------------------------------------------------------


@pytest.mark.parametrize("backend", ["memory", "cosmos"])
async def test_classes_are_one_conditional_document_with_its_audit_event(backend: str) -> None:
    desk = Desk(backend)
    assert await desk.records.get_model_class_settings(TENANT) is None
    first = default_model_class_settings(TENANT)
    fence = await lease_fence(desk.gateways)
    await desk.records.save_model_class_settings(first, audit(), fence)
    with pytest.raises(ConflictError):
        await desk.records.save_model_class_settings(first, audit(), fence)
    read = await desk.records.get_model_class_settings(TENANT)
    assert read is not None and read.etag
    changed = read.model_copy(update={"classes": read.classes[:1]})
    await desk.records.save_model_class_settings(changed, audit(), fence)
    with pytest.raises(ConflictError):
        await desk.records.save_model_class_settings(changed, audit(), fence)
    stored = await desk.records.get_model_class_settings(TENANT)
    assert stored is not None and stored.classes == changed.classes
    # A document of its own: nothing that an earlier version reads has changed.
    assert await desk.records.get_settings(TENANT) is None
    assert await desk.records.get_tag_settings(TENANT) is None
    if backend == "cosmos":
        documents = desk.cosmos.containers["desired"].items.values()
        assert sorted(item["entityType"] for item in documents) == [
            "modelClassSettings",
            "scopeLease",
        ]


def _names_a_type(query: ast.expr | None, method: ast.AST) -> bool:
    """Whether a query's text always names the type it reads, whichever way it was put together.

    Text that is added together names one if any part does. A variable does only if everything it
    is set to does, so one branch can't answer for another. Anything else isn't known to.
    """

    if isinstance(query, ast.Constant):
        return isinstance(query.value, str) and "c.entityType =" in query.value
    if isinstance(query, ast.JoinedStr):
        return any(_names_a_type(part, method) for part in query.values)
    if isinstance(query, ast.FormattedValue):
        return _names_a_type(query.value, method)
    if isinstance(query, ast.BinOp) and isinstance(query.op, ast.Add):
        return _names_a_type(query.left, method) or _names_a_type(query.right, method)
    if isinstance(query, ast.IfExp):
        return _names_a_type(query.body, method) and _names_a_type(query.orelse, method)
    if isinstance(query, ast.Name):
        values = [
            node.value
            for node in ast.walk(method)
            if isinstance(node, ast.Assign)
            and any(isinstance(item, ast.Name) and item.id == query.id for item in node.targets)
        ]
        return bool(values) and all(_names_a_type(value, method) for value in values)
    return False


def _queries(source: str) -> Iterator[tuple[str, str, bool]]:
    """Each Cosmos query in a module: its method, what it queries, and whether it names a type."""

    for node in ast.parse(source).body:
        if not isinstance(node, ast.ClassDef):
            continue
        for method in node.body:
            if not isinstance(method, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for call in ast.walk(method):
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute):
                    if call.func.attr == "query_items":
                        query = next((it.value for it in call.keywords if it.arg == "query"), None)
                        yield (
                            method.name,
                            ast.unparse(call.func.value),
                            _names_a_type(query, method),
                        )
                    # These read every document in a partition, whatever its type.
                    assert call.func.attr not in {"read_all_items", "query_items_change_feed"}


def test_each_query_is_checked_on_its_own() -> None:
    source = '''
class Repository:
    async def two(self):
        typed = "SELECT * FROM c WHERE c.entityType = @type"
        self._desired.query_items(query=typed + " ORDER BY c.id")
        self._desired.query_items(query="SELECT * FROM c WHERE c.tenantId = @tenant")

    async def branches(self, every):
        if every:
            query = "SELECT * FROM c"
        else:
            query = "SELECT * FROM c WHERE c.entityType = @type"
        self._desired.query_items(query=query)

    async def unknown(self, query):
        self._desired.query_items(query=query)
'''
    assert [(name, typed) for name, _, typed in _queries(source)] == [
        ("two", True),
        ("two", False),
        ("branches", False),
        ("unknown", False),
    ]


def test_no_query_of_desired_state_reads_every_type_of_document() -> None:
    """An earlier version refuses a document it doesn't know, and one refusal fails a whole list.

    So a new type of document is safe in ``desired-state`` only while each query there names the
    type it reads. A new query must too.
    """

    desired: dict[str, list[str]] = {}
    others: set[str] = set()
    for path in sorted(Path(repositories.__file__).parent.glob("cosmos*.py")):
        for method, target, typed in _queries(path.read_text(encoding="utf-8")):
            if target in {"self._desired", "container"}:
                assert typed, f"{path.name}: {method} has a query that names no type"
                desired.setdefault(path.stem, []).append(method)
            else:
                others.add(target)
    # Anything else a repository queries is another container.
    assert others == {"self._sync", "self._observed", "self._states", "self._container"}
    assert desired == {
        "cosmos": ["_query", "_flush_audit_outbox"],
        "cosmos_cost_centers": ["list_directory_operations", "member_removal_recorded"],
        "cosmos_entitlements": ["list_review_items"],
        "cosmos_environments": ["count_resources_by_environment"],
        "cosmos_notifications": [
            "_list",
            "list_inbox",
            "list_inbox",
            "get_backlog",
            "list_deliveries",
            "list_delivery_attempts",
        ],
        "cosmos_pricing": ["has_catalog_activation"],
    }


def test_notifications_have_only_the_types_and_references_they_had() -> None:
    """An earlier version can't read a notification with a new type or reference: one that's queued
    stops its worker, and one in an inbox stops that page loading. Model adoption (ADR 0058) uses
    these and adds none. If you add one for something else, say so in ``docs/upgrades.md``.
    """

    assert {item.value for item in NotificationEventType} == {
        *("request.submitted", "request.pendingReview", "request.approved", "request.denied"),
        *("request.withdrawn", "grant.created", "grant.changed", "grant.revoked"),
        *("access.ready", "access.applyFailed"),
        *("operation.publishFailed", "operation.applyFailed", "operation.syncFailed"),
        *("operation.recoveryRequired", "operation.readinessFinding"),
        *("operation.telemetryUnavailable", "operation.telemetryStale"),
        *("operation.budgetGateFailed", "operation.recovered"),
        *("usage.quotaApproaching", "usage.quotaReached", "usage.summary"),
        *("budget.threshold", "budget.blocked", "budget.unblocked"),
        *("integration.failed", "integration.recovered"),
        *("notification.deliveryFailed", "notification.deliveryRecovered"),
        *("notification.workerUnhealthy", "operation.modelDetected"),
        *("operation.onboardingStaged", "operation.onboardingApplied"),
        *("operation.onboardingFailed", "operation.onboardingNeedsAttention"),
    }
    assert set(NotificationSubject.model_fields) == {
        *("resource", "request_id", "request_kind", "review_kind", "entitlement_id"),
        *("budget_id", "cost_center_id", "incident_id", "gateway_id", "run_id", "endpoint_id"),
        *("publication_id", "publication_target", "endpoint_kind", "grant_subject"),
        *("grant_subject_object_id", "integration", "catalog_event_id"),
    }


# -- the routes ----------------------------------------------------------------------------------


def client(*roles: str) -> TestClient:
    settings = Settings(
        _env_file=None,
        environment="test",
        auth_mode="local",
        repository_backend="memory",
        tenant_id=TENANT,
        local_roles=list(roles),
    )
    return TestClient(create_app(settings))


def test_the_routes_round_trip_and_refuse_a_stale_save() -> None:
    route = "/api/v1/model-classes"
    with client("Admin", "User") as admin:
        start = ok(admin.get(route))
        body = {"revision": start["revision"], "classes": start["classes"][:2], "assignments": []}
        saved = ok(admin.put(route, json=body))
        assert [item["key"] for item in saved["classes"]] == ["frontier", "standard"]
        assert ok(admin.get(route)) == saved
        assert admin.put(route, json=body).status_code == 409
        gone = {
            "resource": {"kind": "modelApi", "id": "gone"},
            "classKey": "frontier",
            "modelCreatedAt": MADE.isoformat(),
        }
        unknown = {**body, "revision": saved["revision"], "assignments": [gone]}
        refused = admin.put(route, json=unknown)
        assert refused.status_code == 422 and "unknownModel" in refused.text
        assert ok(admin.get(route)) == saved


def test_only_an_administrator_reads_or_changes_classes() -> None:
    with client("User") as person:
        assert person.get("/api/v1/model-classes").status_code == 403
        update = {"revision": None, "classes": [], "assignments": []}
        assert person.put("/api/v1/model-classes", json=update).status_code == 403
