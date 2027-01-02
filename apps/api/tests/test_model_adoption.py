"""Saving and previewing cost centers' rules for new models, and the switches. See ADR 0058."""

import asyncio
import json
from collections import Counter
from collections.abc import AsyncIterator
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from azure.cosmos.aio import CosmosClient
from fastapi.testclient import TestClient
from mosaic_api.budgets import Budget, budget_id
from mosaic_api.config import Settings
from mosaic_api.cost_centers import (
    CostCenterLimit,
    CostCenterLimitsUpdate,
    CostCenterResourceAccess,
)
from mosaic_api.domain import EntitlementResource, general_cost_center_id
from mosaic_api.environments import EnvironmentCatalog
from mosaic_api.errors import ConflictError, NotFoundError, ValidationError
from mosaic_api.main import create_app
from mosaic_api.model_adoption import (
    MAX_CENTER_BOUNDS,
    MAX_COUNT,
    AdoptionPolicy,
    AdoptionPolicyPreviewRequest,
    AdoptionPolicySave,
    AdoptionPolicyView,
    AdoptionPreview,
    AdoptionSettings,
    AdoptionSettingsUpdate,
    CenterBounds,
    adoption_policy_id,
    adoption_settings_id,
)
from mosaic_api.model_classes import ModelClassSettingsUpdate
from mosaic_api.repositories import (
    InMemoryBudgetRepository,
    InMemoryEnvironmentRepository,
    InMemoryGatewayRepository,
    InMemoryMcpEndpointRepository,
    InMemoryPricingRepository,
)
from mosaic_api.repositories.base import LeaseLostError
from mosaic_api.repositories.cosmos_model_adoption import CosmosModelAdoptionRepository
from mosaic_api.repositories.memory_model_adoption import InMemoryModelAdoptionRepository
from mosaic_api.repositories.model_adoption import ModelAdoptionRepository
from mosaic_api.services import model_access
from mosaic_api.services.cost_centers import stored_cost_center
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_access import ScopeBusyError
from mosaic_api.services.model_adoption import (
    MAX_PREVIEWED,
    ModelAdoptionService,
    _bounds_changed,
)
from mosaic_api.services.model_classes import ADOPTION_SCOPE, ModelClassService
from mosaic_api.services.pricing import PricingService
from pydantic import ValidationError as ModelValidationError
from test_cost_centers import ok
from test_entra_cost_center_runtime import CENTER, Estate, audit
from test_governed_lifecycle import ACTOR, TENANT
from test_model_access_repositories import Cosmos, gateway_repository, lease_fence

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
        self.pricing = PricingService(
            InMemoryPricingRepository(),
            endpoint_repository=self.endpoints,
            gateway_repository=self.gateways,
            clock=lambda: NOW,
        )
        self.rules = ModelAdoptionService(
            adoption,
            centers=self.cost_center_records,
            classes=self.classes,
            gateways=self.gateways,
            environments=self.environments,
            budgets=self.budgets,
            pricing=self.pricing,
            entitlements=self.grants,
            always_running=True,
            clock=lambda: NOW,
        )

    async def another_model(self, number: int, endpoint: str | None = None) -> None:
        """One more published model, like the estate's own."""

        model = await self.gateways.get_model_api(TENANT, self.model_id)
        publication = await self.gateways.get_publication(TENANT, self.publication_id)
        assert model is not None and publication is not None
        copy = publication.model_copy(
            update={
                "id": f"publication-{number}",
                "model_api_id": f"model-{number}",
                "model_endpoint_id": endpoint or publication.model_endpoint_id,
            }
        )
        await self.gateways.save_publication(copy, audit())
        await self.gateways.save_model_api(
            model.model_copy(
                update={
                    "id": f"model-{number}",
                    "publication_id": copy.id,
                    "display_name": f"Model {number:03}",
                }
            ),
            audit(),
        )

    async def classify(self, key: str | None = None) -> None:
        """Give every published model the class, or none."""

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
                        for model in await self.gateways.list_model_apis(TENANT)
                        if key is not None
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
    ) -> AdoptionPolicyView:
        return await self.rules.save_policy(
            ACTOR, center, AdoptionPolicySave.model_validate({"rules": list(rules), **values})
        )

    async def preview(
        self, *rules: dict[str, Any], center: str = CENTER, enabled: bool = True, **values: Any
    ) -> AdoptionPreview:
        return await self.rules.preview(
            ACTOR,
            center,
            AdoptionPolicyPreviewRequest.model_validate(
                {"rules": list(rules), "enabled": enabled, **values}
            ),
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


@pytest.mark.parametrize("switch", ["automation_enabled", "contacts_may_write"])
@pytest.mark.parametrize("enabled", [False, True])
async def test_the_other_two_switches_cannot_be_turned_on_yet(
    desk: Desk, switch: str, enabled: bool
) -> None:
    with pytest.raises(ConflictError) as refused:
        await desk.bound(**{switch: True, "enabled": enabled})
    assert refused.value.details["reason"] == "notBuilt"
    settings = await desk.rules.settings(ACTOR)
    assert settings.revision == 0 and settings.started_at is None


async def test_turning_it_on_is_when_new_begins(desk: Desk) -> None:
    times = iter(NOW + timedelta(hours=hour) for hour in range(9))
    desk.rules._clock = lambda: next(times)
    first = await desk.bound(enabled=True)
    assert first.enabled and first.started_at == NOW
    # Saving bounds while it's on doesn't move it.
    kept = await desk.bound(enabled=True)
    assert kept.started_at == NOW and kept.updated_at != NOW
    off = await desk.bound(enabled=False)
    assert not off.enabled and off.started_at == NOW
    again = await desk.bound(enabled=True)
    assert again.started_at == NOW + timedelta(hours=3)
    assert isinstance(desk.adoption, InMemoryModelAdoptionRepository)
    entries = [item.details for item in desk.adoption.audit_events.values()]
    assert [item["enabled"] for item in entries] == [True, True, False, True]
    assert entries[-1]["startedAt"] == again.started_at.isoformat()


async def test_a_switch_whose_lease_is_gone_is_not_turned_on(desk: Desk) -> None:
    save = desk.adoption.save

    async def late(record: Any, entry: Any, fence: Any) -> Any:
        fence.leases.clear()
        return await save(record, entry, fence)

    desk.adoption.save = late  # type: ignore[method-assign]
    with pytest.raises(ConflictError, match="Try again"):
        await desk.bound(enabled=True)
    assert (await desk.rules.settings(ACTOR)).started_at is None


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
            await desk.rules.delete_policy(ACTOR, CENTER, policy.version)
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
    second = await desk.save(rule(mode="add"), expected_version=first.version)
    assert second.revision == 2 and second.created_at == first.created_at
    for stale in (None, first.version):
        with pytest.raises(ConflictError) as refused:
            await desk.save(rule(), expected_version=stale)
        assert refused.value.details["reason"] == "adoptionPolicyChanged"
    assert await desk.rules.list_policies(ACTOR) == [second]
    with pytest.raises(ConflictError) as refused:
        await desk.rules.delete_policy(ACTOR, CENTER, first.version)
    assert refused.value.details["reason"] == "adoptionPolicyChanged"
    await desk.rules.delete_policy(ACTOR, CENTER, second.version)
    assert await desk.rules.list_policies(ACTOR) == []


async def test_a_version_from_before_a_removal_never_works_on_the_rules_after_it(
    desk: Desk,
) -> None:
    await desk.bound()
    old = await desk.save(rule())
    await desk.rules.delete_policy(ACTOR, CENTER, old.version)
    new = await desk.save(rule(mode="add"))
    # Both are the first save of their rules, so the count of saves can't tell them apart.
    assert old.revision == new.revision == 1 and old.version != new.version
    with pytest.raises(ConflictError):
        await desk.save(rule(), expected_version=old.version)
    with pytest.raises(ConflictError):
        await desk.rules.delete_policy(ACTOR, CENTER, old.version)
    assert await desk.rules.get_policy(ACTOR, CENTER) == new


async def test_a_save_answers_with_what_it_saved_and_not_with_what_came_next(desk: Desk) -> None:
    store = desk.adoption
    commit = store.save

    async def then_another(record: Any, entry: Any, fence: Any) -> Any:
        saved = await commit(record, entry, fence)
        await commit(saved.model_copy(update={"revision": 99}), audit(), fence)
        return saved

    store.save = then_another  # type: ignore[method-assign]
    settings = await desk.bound()
    policy = await desk.save(rule())
    assert (settings.revision, policy.revision) == (1, 1)
    # Its version is the one it saved, so the next save over it is refused.
    assert policy.version != (await desk.rules.get_policy(ACTOR, CENTER)).version


async def test_the_stores_refusal_says_the_same_as_the_services(desk: Desk) -> None:
    await desk.bound()
    policy = await desk.save(rule())

    async def taken(*_: Any) -> Any:
        raise ConflictError("Someone was faster")

    desk.adoption.save = taken  # type: ignore[method-assign]
    desk.adoption.delete_policy = taken  # type: ignore[method-assign]
    for attempt, reason in (
        (desk.bound(), "adoptionSettingsChanged"),
        (desk.save(rule(), expected_version=policy.version), "adoptionPolicyChanged"),
        (desk.rules.delete_policy(ACTOR, CENTER, policy.version), "adoptionPolicyChanged"),
    ):
        with pytest.raises(ConflictError) as refused:
            await attempt
        assert refused.value.details == {"reason": reason}


async def test_a_write_that_lost_its_lease_says_to_try_again_and_not_to_reload(desk: Desk) -> None:
    """The record didn't change, so what the person has in front of them is still right."""

    await desk.bound()
    policy = await desk.save(rule())

    async def too_late(*_: Any) -> Any:
        raise LeaseLostError

    desk.adoption.save = too_late  # type: ignore[method-assign]
    desk.adoption.delete_policy = too_late  # type: ignore[method-assign]
    for attempt in (
        desk.bound(),
        desk.save(rule(), expected_version=policy.version),
        desk.rules.delete_policy(ACTOR, CENTER, policy.version),
    ):
        with pytest.raises(ConflictError, match="before changing anything more") as lost:
            await attempt
        assert lost.value.details == {"scope": ADOPTION_SCOPE}


async def test_every_save_and_removal_waits_for_the_one_lease(desk: Desk) -> None:
    await desk.bound()
    policy = await desk.save(rule())
    current = await desk.classes.get(ACTOR)
    classes = ModelClassSettingsUpdate(
        revision=current.revision, classes=current.classes, assignments=[]
    )
    await desk.gateways.acquire_scope_lease(TENANT, ADOPTION_SCOPE, "another", lease_seconds=60)
    for attempt in (
        desk.bound(),
        desk.save(rule(), expected_version=policy.version),
        desk.rules.delete_policy(ACTOR, CENTER, policy.version),
        desk.classes.save(ACTOR, classes),
    ):
        with pytest.raises(ScopeBusyError):
            await attempt
    assert await desk.rules.list_policies(ACTOR) == [policy]


async def test_no_write_outlasts_its_lease(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    await desk.bound()
    policy = await desk.save(rule())

    async def stalls(*_: Any) -> Any:
        await asyncio.sleep(60)

    monkeypatch.setattr(model_access, "LEASED_WRITE_SECONDS", 0.05)
    desk.adoption.save = stalls  # type: ignore[method-assign]
    desk.adoption.delete_policy = stalls  # type: ignore[method-assign]
    for attempt in (
        desk.bound(),
        desk.save(rule(), expected_version=policy.version),
        desk.rules.delete_policy(ACTOR, CENTER, policy.version),
    ):
        with pytest.raises(ConflictError, match="took too long"):
            await attempt


async def test_settings_past_todays_limits_can_be_read_and_corrected(desk: Desk) -> None:
    """The limits were lowered once already. A record from before has to load to be fixed."""

    huge = {**BOUNDS, "max_pooled_monthly_tokens": MAX_COUNT * 10}
    centers = [
        {"cost_center_id": CENTER},
        *({"cost_center_id": f"center-{index}"} for index in range(MAX_CENTER_BOUNDS)),
    ]
    stored = {"id": adoption_settings_id(TENANT), "tenant_id": TENANT, "revision": 7}
    await desk.adoption.save(
        AdoptionSettings.model_validate({**stored, "bounds": huge, "center_bounds": centers}),
        audit(),
        await lease_fence(desk.gateways, tenant=TENANT),
    )
    await desk.gateways.release_scope_lease(TENANT, ADOPTION_SCOPE, "writer")
    read = await desk.rules.settings(ACTOR)
    assert read.revision == 7 and read.bounds.max_pooled_monthly_tokens == MAX_COUNT * 10
    for values in ({"bounds": huge}, {"bounds": BOUNDS, "center_bounds": centers}):
        with pytest.raises(ModelValidationError, match=r"[Aa]t most"):
            AdoptionSettingsUpdate.model_validate({"expected_revision": 7, **values})
    assert (await desk.bound()).revision == 8


async def test_a_class_cannot_be_removed_while_bounds_that_name_it_are_being_saved(
    desk: Desk,
) -> None:
    """The save has found the class and hasn't written yet. The removal has to wait for it.

    Rules need no case of their own: they can only name a class that the bounds already do.
    """

    commit = desk.adoption.save
    checked, go = asyncio.Event(), asyncio.Event()

    async def paused(record: Any, entry: Any, fence: Any) -> Any:
        checked.set()
        await go.wait()
        return await commit(record, entry, fence)

    desk.adoption.save = paused  # type: ignore[method-assign]
    save = asyncio.create_task(desk.bound())
    await checked.wait()
    current = await desk.classes.get(ACTOR)
    removal = asyncio.create_task(
        desk.classes.save(
            ACTOR,
            ModelClassSettingsUpdate(
                revision=current.revision,
                classes=[item for item in current.classes if item.key != "small"],
                assignments=[],
            ),
        )
    )
    await asyncio.sleep(0.05)
    go.set()
    await save
    with pytest.raises(ConflictError) as refused:
        await removal
    assert refused.value.details["reason"] == "classInRules"


async def test_a_suggested_class_that_bounds_name_survives_the_first_save_of_classes(
    desk: Desk,
) -> None:
    """Nobody has saved classes, so the bounds name one of those everyone is shown."""

    await desk.bound()
    with pytest.raises(ConflictError) as refused:
        await desk.classes.save(
            ACTOR,
            ModelClassSettingsUpdate.model_validate(
                {
                    "revision": None,
                    "classes": [{"key": "tiny", "label": "Tiny"}],
                    "assignments": [],
                }
            ),
        )
    assert refused.value.details == {"reason": "classInRules", "classes": ["frontier", "small"]}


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


@pytest.mark.parametrize("copied", [False, True])
async def test_a_quota_of_calls_is_refused_where_the_monthly_cost_is_limited(
    desk: Desk, copied: bool
) -> None:
    """It would be saved, and then blocked every time."""

    await desk.bound(bounds={**BOUNDS, "max_pooled_monthly_tokens": None, "max_monthly_cost": 5})
    calls = {"monthly_calls": 5}
    usual = EntitlementResource(kind="modelApi", id="usual")
    await desk.change_center(limits=[CostCenterLimit(resource=usual, pool=calls)])
    limits = {"kind": "copy", "resource": usual} if copied else {"kind": "explicit", "pool": calls}
    with pytest.raises(ValidationError) as refused:
        await desk.save(rule(limits=limits))
    assert "pooled quota of tokens" in str(refused.value.details["problems"])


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
    first = await desk.save(rule(name="Private words"))
    second = await desk.save(
        rule(name="Private words", mode="add"), expected_version=first.version
    )
    await desk.rules.delete_policy(ACTOR, CENTER, second.version)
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
    assert entries[0].details["bounds"]["maxPooledMonthlyTokens"] == {"from": None, "to": 1000}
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


async def test_an_audit_entry_holds_only_the_bounds_that_changed(desk: Desk) -> None:
    mine, general = {"cost_center_id": CENTER, "max_adds": 1}, {"cost_center_id": GENERAL}
    await desk.bound(center_bounds=[mine, general])
    await desk.bound(
        bounds={**BOUNDS, "max_pooled_monthly_tokens": 900},
        center_bounds=[{**mine, "max_adds": 2}, general],
    )
    await desk.bound(
        bounds={**BOUNDS, "max_pooled_monthly_tokens": 900}, center_bounds=[general]
    )
    assert isinstance(desk.adoption, InMemoryModelAdoptionRepository)
    _, changed, removed = (item.details for item in desk.adoption.audit_events.values())
    assert changed["bounds"] == {"maxPooledMonthlyTokens": {"from": 1000, "to": 900}}
    assert changed["centerBounds"] == [
        {"costCenterId": CENTER, "change": "changed", "fields": {"maxAdds": {"from": 1, "to": 2}}}
    ]
    assert "bounds" not in removed
    assert [(item["costCenterId"], item["change"]) for item in removed["centerBounds"]] == [
        (CENTER, "removed")
    ]


def test_the_largest_change_of_bounds_fits_one_transaction() -> None:
    """Cosmos takes 2 MB for one transaction, which holds the record and its audit entry."""

    def largest(number: int, most: str) -> AdoptionSettings:
        bounds: dict[str, Any] = {
            name: number == 1
            for name in (
                *("automatic_access_allowed", "production_allowed"),
                *("pooled_quota_required", "budget_required"),
            )
        }
        for name in CenterBounds.model_fields:
            if name.startswith("max_"):
                bounds[name] = 10**14 + number
        bounds |= {
            "max_adds": number,
            **{
                name: 1234567.123456 + number
                for name in ("max_input_price", "max_output_price", "max_monthly_cost")
            },
            "classes": [
                {"class_key": f"c{index:02}".ljust(32, "x"), "most": most} for index in range(20)
            ],
        }
        return AdoptionSettings.model_validate(
            {
                "id": adoption_settings_id(TENANT),
                "tenant_id": TENANT,
                "bounds": bounds,
                "center_bounds": [
                    {"cost_center_id": f"costCenter_{index:064}", **bounds}
                    for index in range(MAX_CENTER_BOUNDS)
                ],
            }
        )

    before, after = largest(0, "hold"), largest(1, "add")
    record = json.dumps(after.model_dump(mode="json", by_alias=True))
    entry = json.dumps(_bounds_changed(before, after))
    assert len(record.encode()) + len(entry.encode()) < 1_800_000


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


async def test_a_model_replaced_between_the_two_reads_has_no_class(desk: Desk) -> None:
    """The classes were read for the old model, and the models after it was replaced."""

    await desk.classify("small")
    await desk.bound()
    read_before = await desk.classes.get(ACTOR)
    assert read_before.assignments

    async def earlier(_actor: Actor) -> Any:
        return read_before

    model = await desk.gateways.get_model_api(TENANT, desk.model_id)
    assert model is not None
    await desk.gateways.save_model_api(
        model.model_copy(update={"created_at": model.created_at + timedelta(seconds=1)}), audit()
    )
    desk.classes.get = earlier  # type: ignore[method-assign]
    preview = await desk.preview(rule(mode="add"))
    assert preview.items == [] and preview.unclassified_models == 1


async def test_the_preview_counts_what_the_cost_center_already_has(desk: Desk) -> None:
    """By hand, the whole list is checked, so one setting that no longer works stops the next."""

    await desk.classify("small")
    await desk.bound()
    [item] = (await desk.preview(rule())).items
    assert item.when_on.outcome == "hold"
    gone = EntitlementResource(kind="modelApi", id="gone")
    await desk.change_center(
        resource_access=[CostCenterResourceAccess(resource=gone, mode="requestOnly")]
    )
    [item] = (await desk.preview(rule())).items
    assert item.when_on.outcome == "blocked"
    assert "notPossible" in {check.code for check in item.when_on.checks}


async def test_a_limit_on_something_gone_stops_the_next_model_too(desk: Desk) -> None:
    """By hand, limits are saved as one list, and one that names nothing is refused."""

    await desk.classify("small")
    await desk.bound()
    gone = CostCenterLimit(
        resource=EntitlementResource(kind="modelApi", id="gone"), pool={"monthly_calls": 5}
    )
    for center in (CENTER, GENERAL):
        await stored_cost_center(desk.cost_center_records, ACTOR, center)
        current = await desk.cost_center_records.get_cost_center(TENANT, center)
        assert current is not None
        await desk.cost_center_records.save_cost_center(
            current.model_copy(update={"limits": [gone]}), audit()
        )
        access = None if center == GENERAL else "requestOnly"
        [item] = (await desk.preview(rule(access=access), center=center)).items
        assert item.when_on.outcome == "blocked"
        messages = [check.message for check in item.when_on.checks if check.code == "notPossible"]
        assert len(messages) == 1 and "a limit on a model that MOSAIC no longer has" in messages[0]
        assert current.name in messages[0] and "Its ID is gone." in messages[0]
        with pytest.raises(ValidationError):
            await desk.cost_centers.set_limits(
                ACTOR, center, CostCenterLimitsUpdate(limits=[gone])
            )


async def test_every_limit_on_something_gone_is_named(desk: Desk) -> None:
    """Fixing one at a time would take a check for each."""

    await desk.classify("small")
    await desk.bound()
    gone = [
        EntitlementResource(kind="modelApi", id="old-model"),
        EntitlementResource(kind="poolModel", id="old-member", scope_id="old-pool"),
        EntitlementResource(kind="mcpServer", id="old-server"),
    ]
    await desk.change_center(
        limits=[CostCenterLimit(resource=item, pool={"monthly_calls": 5}) for item in gone]
    )
    [item] = (await desk.preview(rule())).items
    messages = [check.message for check in item.when_on.checks if check.code == "notPossible"]
    named = [
        next((found.id for found in gone if f"Its ID is {found.id}." in message), None)
        for message in messages
    ]
    assert [item for item in named if item] == ["old-model", "old-member", "old-server"]
    assert "a model in the pool old-pool that" in messages[1]
    assert "a limit on an MCP server that" in messages[2]
    many = [
        CostCenterLimit(
            resource=EntitlementResource(kind="modelApi", id=f"old-{number}"),
            pool={"monthly_calls": 5},
        )
        for number in range(13)
    ]
    await desk.change_center(limits=many)
    [item] = (await desk.preview(rule())).items
    messages = [check.message for check in item.when_on.checks if check.code == "notPossible"]
    assert "3 more of its limits are like that." in messages
    assert len([text for text in messages if "Its ID is old-" in text]) == 10


async def test_prices_are_read_only_for_the_models_shown(desk: Desk) -> None:
    for number in range(MAX_PREVIEWED + 1):
        await desk.another_model(number, endpoint=f"endpoint-{number}")
    await desk.classify("small")
    await desk.bound()
    price = desk.pricing.pricer
    asked: list[set[str]] = []

    async def noted(tenant_id: str, endpoint_ids: Any = None) -> Any:
        asked.append(set(endpoint_ids))
        return await price(tenant_id, endpoint_ids)

    desk.pricing.pricer = noted  # type: ignore[method-assign]
    await desk.preview(rule(), resource={"kind": "modelApi", "id": "model-7"})
    first = await desk.preview(rule())
    await desk.preview(rule(), skip=first.next_skip)
    assert asked[0] == {"endpoint-7"}
    assert [len(item) for item in asked[1:]] == [MAX_PREVIEWED, 2]
    # Past the last one there's nothing to price.
    assert (await desk.preview(rule(), skip=1000)).items == [] and len(asked) == 3


async def test_every_classified_model_can_be_previewed(desk: Desk) -> None:
    for number in range(MAX_PREVIEWED + 1):
        await desk.another_model(number)
    await desk.classify("small")
    await desk.bound()
    reads: Counter[str] = Counter()
    for name in ("list_model_apis", "list_publications", "list_gateways", "list_model_pools"):

        def counted(name: str = name) -> Any:
            read = getattr(desk.gateways, name)

            async def once(*args: Any, **values: Any) -> Any:
                reads[name] += 1
                return await read(*args, **values)

            return once

        setattr(desk.gateways, name, counted())
    first = await desk.preview(rule())
    assert len(first.items) == MAX_PREVIEWED and first.next_skip == MAX_PREVIEWED
    # The classes read the models once for themselves. Nothing is read again for each model.
    assert reads == {
        "list_model_apis": 2, "list_model_pools": 1, "list_publications": 1, "list_gateways": 1,
    }
    rest = await desk.preview(rule(), skip=first.next_skip)
    assert len(rest.items) == 2 and rest.next_skip is None
    seen = {item.resource.id for item in (*first.items, *rest.items)}
    assert len(seen) == MAX_PREVIEWED + 2

    [one] = (await desk.preview(rule(), resource={"kind": "modelApi", "id": "model-50"})).items
    assert one.resource.id == "model-50"
    with pytest.raises(ValidationError) as refused:
        await desk.preview(rule(), resource={"kind": "modelApi", "id": "gone"})
    assert refused.value.details["reason"] == "unknownModel"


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
    fence = await lease_fence(
        InMemoryGatewayRepository() if backend == "memory" else gateway_repository(cosmos),
        tenant=TENANT,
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
    first = await records.save(settings, audit(), fence)
    assert first.etag and first == await records.get_settings(TENANT)
    with pytest.raises(ConflictError):
        await records.save(settings, audit(), fence)
    created = await records.save(policy, audit(), fence)
    with pytest.raises(ConflictError):
        await records.save(policy, audit(), fence)
    read = await records.get_policy(TENANT, CENTER)
    # A save says which version it made, so nobody has to read it back.
    assert read is not None and read.etag and read == created and read.rules == policy.rules
    replaced = await records.save(read.model_copy(update={"enabled": True}), audit(), fence)
    with pytest.raises(ConflictError):
        await records.save(read, audit(), fence)
    with pytest.raises(ConflictError):
        await records.delete_policy(read, audit(), fence)
    latest = await records.get_policy(TENANT, CENTER)
    assert latest is not None and latest.enabled and latest == replaced
    assert await records.list_policies(TENANT) == [latest]
    assert await records.list_policies("other") == []
    stored = await records.get_settings(TENANT)
    assert stored is not None and stored.model_copy(update={"etag": None}) == settings
    if backend == "cosmos":
        documents = cosmos.containers["desired"].items.values()
        assert {item["entityType"] for item in documents} == {
            "modelAdoptionSettings",
            "costCenterAdoptionPolicy",
            "scopeLease",
        }
        # The parts still to come need these, and can't add them later without breaking a rollback.
        [saved] = [it for it in documents if it["entityType"] == "modelAdoptionSettings"]
        assert {"enabled", "automationEnabled", "contactsMayWrite", "startedAt"} <= saved.keys()
        [saved] = [it for it in documents if it["entityType"] == "costCenterAdoptionPolicy"]
        assert {"savedBy", "savedAs", "savedAt", "revision"} <= saved.keys()
    await records.delete_policy(latest, audit(), fence)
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
        turned_on = {**update, "expectedRevision": 1, "automationEnabled": True}
        assert admin.put(f"{ROUTES}/settings", json=turned_on).status_code == 409

        policy = f"{ROUTES}/policies/{GENERAL}"
        assert admin.get(policy).status_code == 404
        saved = ok(admin.put(policy, json={"rules": rules}))
        assert ok(admin.get(policy)) == saved
        assert ok(admin.get(f"{ROUTES}/policies")) == [saved]
        preview = ok(admin.post(f"{policy}/preview", json={"rules": rules}))
        assert preview == {"items": [], "unclassifiedModels": 0, "nextSkip": None}
        stale = admin.delete(policy, params={"expected_version": "another"})
        assert stale.status_code == 409
        version = {"expected_version": saved["version"]}
        assert admin.delete(policy, params=version).status_code == 204
        assert ok(admin.get(f"{ROUTES}/policies")) == []


def test_only_an_administrator_reaches_any_of_them() -> None:
    body: dict[str, Any] = {"rules": [], "expectedRevision": 0, "expectedVersion": "1"}
    with client("User") as person:
        for method, path in (
            ("GET", "/settings"),
            ("PUT", "/settings"),
            ("GET", "/policies"),
            ("GET", f"/policies/{GENERAL}"),
            ("PUT", f"/policies/{GENERAL}"),
            ("DELETE", f"/policies/{GENERAL}?expected_version=1"),
            ("POST", f"/policies/{GENERAL}/preview"),
        ):
            assert person.request(method, f"{ROUTES}{path}", json=body).status_code == 403, path
