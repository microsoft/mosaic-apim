"""Saving and previewing cost centers' rules for new models. Nothing runs them. ADR 0058."""

from collections.abc import AsyncIterator
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from azure.cosmos.aio import CosmosClient
from fastapi.testclient import TestClient
from mosaic_api.budgets import Budget, budget_id
from mosaic_api.config import Settings
from mosaic_api.cost_centers import CostCenterLimit
from mosaic_api.domain import EntitlementResource, general_cost_center_id
from mosaic_api.environments import EnvironmentCatalog
from mosaic_api.errors import ConflictError, NotFoundError, ValidationError
from mosaic_api.main import create_app
from mosaic_api.model_adoption import (
    AdoptionPolicy,
    AdoptionPolicyPreviewRequest,
    AdoptionPolicySave,
    AdoptionPreview,
    AdoptionSettings,
    AdoptionSettingsUpdate,
    adoption_policy_id,
    adoption_settings_id,
)
from mosaic_api.model_classes import ModelClassSettingsUpdate
from mosaic_api.repositories import (
    InMemoryBudgetRepository,
    InMemoryEnvironmentRepository,
    InMemoryMcpEndpointRepository,
    InMemoryPricingRepository,
)
from mosaic_api.repositories.cosmos_model_adoption import CosmosModelAdoptionRepository
from mosaic_api.repositories.memory_model_adoption import InMemoryModelAdoptionRepository
from mosaic_api.repositories.model_adoption import ModelAdoptionRepository
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_adoption import ModelAdoptionService
from mosaic_api.services.model_classes import ModelClassService
from mosaic_api.services.pricing import PricingService
from pydantic import ValidationError as ModelValidationError
from test_cost_centers import ok
from test_entra_cost_center_runtime import CENTER, Estate, audit
from test_governed_lifecycle import ACTOR, TENANT
from test_model_access_repositories import Cosmos

NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)
GENERAL = general_cost_center_id(TENANT)
POOL = {"kind": "explicit", "pool": {"monthly_tokens": 1000}}
BOUNDS = {
    "classes": [{"class_key": "small", "most": "add"}, {"class_key": "frontier", "most": "hold"}],
    "max_pooled_monthly_tokens": 1000,
    "budget_required": False,
}


def rule(**values: Any) -> dict[str, Any]:
    return {
        "name": "Small ones",
        "classes": ["small"],
        "access": "requestOnly",
        "limits": POOL,
        **values,
    }


class Desk(Estate):
    """The estate's published model, not yet in the Research cost center, with everything a
    preview reads."""

    def open(self, adoption: ModelAdoptionRepository) -> None:
        self.adoption = adoption
        self.budgets = InMemoryBudgetRepository()
        self.environments = InMemoryEnvironmentRepository(
            gateway_repository=self.gateways,
            endpoint_repository=self.endpoints,
            mcp_repository=InMemoryMcpEndpointRepository(),
        )
        self.classes = ModelClassService(
            self.cost_center_records,
            gateway_repository=self.gateways,
            adoption_repository=adoption,
        )
        self.rules = ModelAdoptionService(
            adoption,
            centers=self.cost_center_records,
            classes=self.classes,
            gateways=self.gateways,
            environments=self.environments,
            budgets=self.budgets,
            pricing=PricingService(
                InMemoryPricingRepository(),
                endpoint_repository=self.endpoints,
                gateway_repository=self.gateways,
                clock=lambda: NOW,
            ),
            entitlements=self.grants,
            always_running=True,
            clock=lambda: NOW,
        )

    async def classify(self, key: str) -> None:
        model = await self.gateways.get_model_api(TENANT, self.model_id)
        assert model is not None
        current = await self.classes.get(ACTOR)
        await self.classes.save(
            ACTOR,
            ModelClassSettingsUpdate.model_validate(
                {
                    "revision": current.revision,
                    "classes": [item.model_dump() for item in current.classes],
                    "assignments": [
                        {
                            "resource": {"kind": "modelApi", "id": model.id},
                            "class_key": key,
                            "model_created_at": model.created_at,
                        }
                    ],
                }
            ),
        )

    async def bound(self, **values: Any) -> AdoptionSettings:
        revision = (await self.rules.settings(ACTOR)).revision
        return await self.rules.update_settings(
            ACTOR,
            AdoptionSettingsUpdate.model_validate(
                {"expected_revision": revision, "bounds": BOUNDS, **values}
            ),
        )

    async def save(
        self, *rules: dict[str, Any], center: str = CENTER, **values: Any
    ) -> AdoptionPolicy:
        return await self.rules.save_policy(
            ACTOR, center, AdoptionPolicySave.model_validate({"rules": list(rules), **values})
        )

    async def preview(
        self, *rules: dict[str, Any], center: str = CENTER, enabled: bool = True
    ) -> AdoptionPreview:
        return await self.rules.preview(
            ACTOR,
            center,
            AdoptionPolicyPreviewRequest.model_validate({"rules": list(rules), "enabled": enabled}),
        )


@pytest.fixture
async def desk() -> AsyncIterator[Desk]:
    built = Desk()
    await built.setup_all()
    await built.center()
    await built.change_center(resource_access=[], limits=[])
    built.open(InMemoryModelAdoptionRepository())
    yield built
    await built.mcps.aclose()
    await built.pools.aclose()
    await built.close()


# -- switches and bounds -------------------------------------------------------------------------


@pytest.mark.parametrize("switch", ["enabled", "automation_enabled", "contacts_may_write"])
async def test_no_switch_can_be_turned_on_yet(desk: Desk, switch: str) -> None:
    with pytest.raises(ConflictError) as refused:
        await desk.bound(**{switch: True})
    assert refused.value.details["reason"] == "notBuilt"
    settings = await desk.rules.settings(ACTOR)
    assert settings.revision == 0 and settings.started_at is None


async def test_own_bounds_that_are_looser_are_refused_when_saved(desk: Desk) -> None:
    own = {"cost_center_id": CENTER, "max_pooled_monthly_tokens": 1001}
    with pytest.raises(ValidationError) as refused:
        await desk.bound(center_bounds=[own])
    assert refused.value.details == {
        "reason": "looserThanTenant",
        "costCenterId": CENTER,
        "fields": ["max_pooled_monthly_tokens"],
    }
    saved = await desk.bound(center_bounds=[{**own, "max_pooled_monthly_tokens": 900}])
    assert saved.revision == 1

    # Tightening the tenant's bounds below them is never refused, and counts at once.
    tighter = await desk.bound(
        bounds={**BOUNDS, "max_pooled_monthly_tokens": 500},
        center_bounds=[item.model_dump() for item in saved.center_bounds],
    )
    assert tighter.center_bounds == saved.center_bounds
    await desk.classify("small")
    [item] = (await desk.preview(rule(mode="add"))).items
    assert item.when_on.outcome == "blocked"
    assert "The most is 500." in " ".join(check.message for check in item.when_on.checks)


async def test_bounds_name_only_what_exists(desk: Desk) -> None:
    for values, reason in (
        ({"bounds": {"classes": [{"class_key": "tiny", "most": "hold"}]}}, "unknownClass"),
        ({"center_bounds": [{"cost_center_id": "gone"}]}, "unknownCostCenter"),
    ):
        with pytest.raises(ValidationError) as refused:
            await desk.bound(**values)
        assert refused.value.details["reason"] == reason


async def test_a_class_that_bounds_or_rules_name_cannot_be_removed(desk: Desk) -> None:
    async def remove() -> None:
        current = await desk.classes.get(ACTOR)
        await desk.classes.save(
            ACTOR,
            ModelClassSettingsUpdate(
                revision=current.revision,
                classes=[item for item in current.classes if item.key != "small"],
                assignments=[],
            ),
        )

    await desk.classify("small")
    saved = await desk.bound()
    policy = await desk.save(rule())
    # Take it off the model first, so that only the rules and bounds still name it.
    current = await desk.classes.get(ACTOR)
    await desk.classes.save(
        ACTOR,
        ModelClassSettingsUpdate(
            revision=current.revision, classes=current.classes, assignments=[]
        ),
    )
    for _ in range(2):
        with pytest.raises(ConflictError) as refused:
            await remove()
        assert refused.value.details == {"reason": "classInRules", "classes": ["small"]}
        # The rules go, and the bounds still name it.
        if policy is not None:
            await desk.rules.delete_policy(ACTOR, CENTER, policy.revision)
            policy = None  # type: ignore[assignment]
    await desk.bound(bounds={**saved.bounds.model_dump(), "classes": []})
    await remove()


# -- a cost center's rules -----------------------------------------------------------------------


async def test_rules_are_saved_read_changed_and_removed(desk: Desk) -> None:
    await desk.bound()
    with pytest.raises(NotFoundError):
        await desk.rules.get_policy(ACTOR, CENTER)
    first = await desk.save(rule())
    assert (first.revision, first.enabled, first.saved_as) == (1, False, "administrator")
    assert first.saved_by == ACTOR.object_id and first.saved_at == NOW
    second = await desk.save(rule(mode="add"), expected_revision=1)
    assert second.revision == 2 and second.created_at == first.created_at
    for stale in (None, 1):
        with pytest.raises(ConflictError) as refused:
            await desk.save(rule(), expected_revision=stale)
        assert refused.value.details["reason"] == "adoptionPolicyChanged"
    assert [item.id for item in await desk.rules.list_policies(ACTOR)] == [second.id]
    with pytest.raises(ConflictError):
        await desk.rules.delete_policy(ACTOR, CENTER, 1)
    await desk.rules.delete_policy(ACTOR, CENTER, 2)
    assert await desk.rules.list_policies(ACTOR) == []


async def test_turning_rules_on_needs_a_confirmation(desk: Desk) -> None:
    await desk.bound()
    with pytest.raises(ValidationError) as refused:
        await desk.save(rule(), enabled=True)
    assert refused.value.details["reason"] == "confirmationRequired"
    assert (await desk.save(rule(), enabled=True, enable_confirmed=True)).enabled


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"limits": {"kind": "explicit", "pool": {"monthly_tokens": 1001}}}, "The most is 1,000."),
        ({"access": "automatic"}, "Automatic"),
        ({"classes": ["standard"]}, "standard models"),
        ({"classes": ["frontier"], "mode": "add"}, "hold every frontier model"),
        (
            {"limits": {"kind": "copy", "resource": {"kind": "modelApi", "id": "none"}}},
            "copies another model's limits",
        ),
    ],
)
async def test_rules_outside_the_bounds_are_refused(
    desk: Desk, changes: dict[str, Any], message: str
) -> None:
    await desk.bound()
    with pytest.raises(ValidationError) as refused:
        await desk.save(rule(**changes))
    assert refused.value.details["reason"] == "outsideBounds"
    assert message in str(refused.value.details["problems"])
    assert await desk.rules.list_policies(ACTOR) == []


async def test_with_the_bounds_nobody_has_set_no_rule_can_be_saved(desk: Desk) -> None:
    with pytest.raises(ValidationError) as refused:
        await desk.save(rule())
    assert refused.value.details["reason"] == "outsideBounds"


async def test_only_general_has_rules_without_an_access_mode(desk: Desk) -> None:
    await desk.bound()
    for center, access in ((CENTER, None), (GENERAL, "requestOnly")):
        with pytest.raises(ValidationError) as refused:
            await desk.save(rule(access=access), center=center)
        assert refused.value.details["reason"] == "ruleAccess"
    assert (await desk.save(rule(access=None), center=GENERAL)).cost_center_id == GENERAL


async def test_rules_name_only_classes_that_exist(desk: Desk) -> None:
    await desk.bound()
    with pytest.raises(ValidationError) as refused:
        await desk.save(rule(classes=["tiny"]))
    assert refused.value.details["reason"] == "unknownClass"


@pytest.mark.parametrize(
    ("rules", "message"),
    [
        ([rule(), rule(name="SMALL ONES")], "its own name"),
        ([rule(name=" ")], "printable"),
        ([rule(classes=[])], "at least 1"),
        ([rule(limits={"kind": "explicit"})], "Set per-person limits"),
        (
            [rule(limits={"kind": "copy", "resource": {"kind": "mcpServer", "id": "m"}})],
            "exact model",
        ),
        ([rule(name=f"r{index}") for index in range(21)], "at most 20"),
    ],
)
def test_what_a_rule_may_not_be(rules: list[dict[str, Any]], message: str) -> None:
    with pytest.raises(ModelValidationError, match=message):
        AdoptionPolicySave.model_validate({"rules": rules})


async def test_another_tenant_sees_nothing_of_this_one(desk: Desk) -> None:
    await desk.bound()
    await desk.save(rule())
    stranger = Actor(tenant_id="other", object_id="admin-2")
    assert await desk.rules.list_policies(stranger) == []
    assert (await desk.rules.settings(stranger)).revision == 0
    with pytest.raises(NotFoundError):
        await desk.rules.get_policy(stranger, CENTER)


async def test_a_deleted_cost_center_leaves_no_rules_or_bounds_behind(desk: Desk) -> None:
    await desk.bound(center_bounds=[{"cost_center_id": CENTER, "max_adds": 1}])
    await desk.save(rule())
    center = await desk.cost_center_records.get_cost_center(TENANT, CENTER)
    assert center is not None
    await desk.cost_center_records.delete_cost_center(center, audit())
    assert await desk.rules.list_policies(ACTOR) == []
    assert (await desk.rules.settings(ACTOR)).center_bounds == []


async def test_every_save_is_audited_without_the_names_people_typed(desk: Desk) -> None:
    await desk.bound()
    await desk.save(rule(name="Private words"))
    await desk.save(rule(name="Private words", mode="add"), expected_revision=1)
    await desk.rules.delete_policy(ACTOR, CENTER, 2)
    assert isinstance(desk.adoption, InMemoryModelAdoptionRepository)
    entries = list(desk.adoption.audit_events.values())
    assert [item.action for item in entries] == [
        "modelAdoption.settingsUpdated",
        "modelAdoptionPolicy.created",
        "modelAdoptionPolicy.updated",
        "modelAdoptionPolicy.removed",
    ]
    assert {item.resource_type for item in entries} == {"modelAdoption"}
    assert {item.actor_object_id for item in entries} == {ACTOR.object_id}
    assert entries[0].details["bounds"]["to"]["maxPooledMonthlyTokens"] == 1000
    assert entries[1].details == {
        "costCenterId": CENTER,
        "revision": 1,
        "enabled": False,
        "savedAs": "administrator",
        "boundsRevision": 1,
        "rules": [
            {
                "classes": ["small"],
                "providers": [],
                "mode": "hold",
                "access": "requestOnly",
                "limits": {"kind": "explicit", "pool": {"monthlyTokens": 1000}},
            }
        ],
    }
    assert "Private words" not in str(entries)


# -- the preview ---------------------------------------------------------------------------------


async def test_the_preview_says_nothing_would_happen_while_it_is_off(desk: Desk) -> None:
    await desk.classify("small")
    await desk.bound()
    [item] = (await desk.preview(rule(mode="add"))).items
    assert item.decision.outcome == "nothing"
    assert "is off" in (item.decision.reason or "")
    # What it's for: seeing what the rules would do before anyone turns them on.
    assert item.rule == "Small ones" and item.when_on.outcome == "hold"
    assert item.pool is not None and item.pool.monthly_tokens == 1000


async def test_the_preview_reads_the_price_budget_and_environment_of_the_moment(
    desk: Desk,
) -> None:
    await desk.classify("small")
    await desk.bound(bounds={**BOUNDS, "budget_required": True})

    async def codes() -> set[str]:
        [item] = (await desk.preview(rule(mode="add"))).items
        return {check.code for check in item.when_on.checks}

    # The gateway has no environment, and the cost center no budget. The price list has a price.
    assert await codes() == {"environmentUnknown", "budgetMissing"}
    await desk.budgets.save_budget(
        Budget(
            id=budget_id(TENANT, CENTER), tenant_id=TENANT, cost_center_id=CENTER, amount=10
        ),
        audit(),
    )
    catalog = EnvironmentCatalog.new(TENANT)
    keys = {item.production: item.key for item in catalog.environments}
    gateway = await desk.gateways.get_gateway(TENANT, desk.gateway_id)
    assert gateway is not None
    await desk.gateways.save_gateway(
        gateway.model_copy(update={"environment": keys[True]}), audit()
    )
    assert await codes() == {"production"}
    await desk.gateways.save_gateway(
        gateway.model_copy(update={"environment": keys[False]}), audit()
    )
    assert await codes() == set()
    [item] = (await desk.preview(rule(mode="add"))).items
    assert item.when_on.outcome == "add" and item.decision.outcome == "nothing"


async def test_the_preview_runs_the_checks_a_change_by_hand_would(desk: Desk) -> None:
    """Automatic access needs callers' Entra tokens, which this publication no longer takes."""

    await desk.classify("small")
    await desk.bound(bounds={**BOUNDS, "automatic_access_allowed": True})
    publication = await desk.gateways.get_publication(TENANT, desk.publication_id)
    assert publication is not None and publication.governed_access is not None
    settings = publication.governed_access.model_copy(
        update={"entra_enabled": False, "keys_enabled": True}
    )
    await desk.gateways.save_publication(
        publication.model_copy(update={"governed_access": settings}), audit()
    )
    [item] = (await desk.preview(rule(access="automatic"))).items
    assert item.when_on.outcome == "blocked"
    assert "Entra tokens" in " ".join(check.message for check in item.when_on.checks)


async def test_the_preview_leaves_a_model_the_cost_center_has(desk: Desk) -> None:
    await desk.classify("small")
    await desk.bound()
    await desk.change_center(
        limits=[
            CostCenterLimit(
                resource=EntitlementResource(kind="modelApi", id=desk.model_id),
                pool={"monthly_calls": 5},
            )
        ]
    )
    [item] = (await desk.preview(rule())).items
    assert item.when_on.outcome == "nothing"
    assert "already has settings" in (item.when_on.reason or "")


async def test_a_model_without_a_class_is_only_counted(desk: Desk) -> None:
    await desk.bound()
    preview = await desk.preview(rule())
    assert preview.items == [] and preview.unclassified_models == 1


async def test_the_preview_changes_nothing(desk: Desk) -> None:
    await desk.classify("small")
    await desk.bound(bounds={**BOUNDS, "automatic_access_allowed": True})
    stores = (
        desk.adoption,
        desk.cost_center_records,
        desk.gateways,
        desk.entitlements,
        desk.directory,
        desk.budgets,
        desk.endpoints,
    )

    def everything() -> list[dict[str, Any]]:
        return [
            deepcopy({name: item for name, item in vars(store).items() if isinstance(item, dict)})
            for store in stores
        ]

    before = everything()
    methods = ("PUT", "PATCH", "DELETE", "POST")
    writes = [list(desk.apim.write_paths(method)) for method in methods]
    for access in ("requestOnly", "automatic"):
        assert (await desk.preview(rule(mode="add", access=access))).items
    assert everything() == before
    assert [list(desk.apim.write_paths(method)) for method in methods] == writes


# -- the stores ----------------------------------------------------------------------------------


@pytest.mark.parametrize("backend", ["memory", "cosmos"])
async def test_each_record_is_saved_only_over_the_version_that_was_read(backend: str) -> None:
    cosmos = Cosmos()
    records: ModelAdoptionRepository = (
        InMemoryModelAdoptionRepository()
        if backend == "memory"
        else CosmosModelAdoptionRepository(cast(CosmosClient, cosmos), "db", "desired", "audit")
    )
    settings = AdoptionSettings(id=adoption_settings_id(TENANT), tenant_id=TENANT)
    policy = AdoptionPolicy(
        id=adoption_policy_id(TENANT, CENTER),
        tenant_id=TENANT,
        cost_center_id=CENTER,
        saved_by="admin",
        saved_at=NOW,
        rules=[rule()],
    )
    assert await records.get_settings(TENANT) is None
    assert await records.get_policy(TENANT, CENTER) is None
    for record in (settings, policy):
        await records.save(record, audit())
        with pytest.raises(ConflictError):
            await records.save(record, audit())
    read = await records.get_policy(TENANT, CENTER)
    assert read is not None and read.etag and read.rules == policy.rules
    await records.save(read.model_copy(update={"enabled": True}), audit())
    with pytest.raises(ConflictError):
        await records.save(read, audit())
    with pytest.raises(ConflictError):
        await records.delete_policy(read, audit())
    latest = await records.get_policy(TENANT, CENTER)
    assert latest is not None and latest.enabled
    assert await records.list_policies(TENANT) == [latest]
    assert await records.list_policies("other") == []
    stored = await records.get_settings(TENANT)
    assert stored is not None and stored.model_copy(update={"etag": None}) == settings
    if backend == "cosmos":
        documents = cosmos.containers["desired"].items.values()
        assert {item["entityType"] for item in documents} == {
            "modelAdoptionSettings",
            "costCenterAdoptionPolicy",
        }
        # The parts still to come need these, and can't add them later without breaking a rollback.
        [saved] = [it for it in documents if it["entityType"] == "modelAdoptionSettings"]
        assert {"enabled", "automationEnabled", "contactsMayWrite", "startedAt"} <= saved.keys()
        [saved] = [it for it in documents if it["entityType"] == "costCenterAdoptionPolicy"]
        assert {"savedBy", "savedAs", "savedAt", "revision"} <= saved.keys()
    await records.delete_policy(latest, audit())
    assert await records.get_policy(TENANT, CENTER) is None


# -- the routes ----------------------------------------------------------------------------------

ROUTES = "/api/v1/model-adoption"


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


def test_the_routes_save_preview_and_remove_rules() -> None:
    rules = [
        {"name": "Small", "classes": ["small"], "limits": {"kind": "explicit", "pool": {
            "monthlyTokens": 1000}}}
    ]
    with client("Admin", "User") as admin:
        start = ok(admin.get(f"{ROUTES}/settings"))
        assert (start["enabled"], start["automationEnabled"], start["contactsMayWrite"]) == (
            False, False, False,
        )
        update = {
            "expectedRevision": 0,
            "bounds": {"classes": [{"classKey": "small", "most": "hold"}]},
        }
        assert ok(admin.put(f"{ROUTES}/settings", json=update))["revision"] == 1
        assert admin.put(f"{ROUTES}/settings", json=update).status_code == 409
        turned_on = {**update, "expectedRevision": 1, "enabled": True}
        assert admin.put(f"{ROUTES}/settings", json=turned_on).status_code == 409

        policy = f"{ROUTES}/policies/{GENERAL}"
        assert admin.get(policy).status_code == 404
        saved = ok(admin.put(policy, json={"rules": rules}))
        assert ok(admin.get(policy)) == saved
        assert ok(admin.get(f"{ROUTES}/policies")) == [saved]
        preview = ok(admin.post(f"{policy}/preview", json={"rules": rules}))
        assert preview == {"items": [], "unclassifiedModels": 0, "truncated": False}
        assert admin.delete(policy, params={"expected_revision": 1}).status_code == 204
        assert ok(admin.get(f"{ROUTES}/policies")) == []


def test_only_an_administrator_reaches_any_of_them() -> None:
    body: dict[str, Any] = {"rules": [], "expectedRevision": 0}
    with client("User") as person:
        for method, path in (
            ("GET", "/settings"),
            ("PUT", "/settings"),
            ("GET", "/policies"),
            ("GET", f"/policies/{GENERAL}"),
            ("PUT", f"/policies/{GENERAL}"),
            ("DELETE", f"/policies/{GENERAL}?expected_revision=1"),
            ("POST", f"/policies/{GENERAL}/preview"),
        ):
            assert person.request(method, f"{ROUTES}{path}", json=body).status_code == 403, path
