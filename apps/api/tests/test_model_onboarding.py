"""Onboarding end to end: found, matched, planned, approved or automatic, deployed, published."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from itertools import product
from typing import cast

import httpx
import pytest
from azure.core.credentials_async import AsyncTokenCredential
from conftest import FakeCredential
from mosaic_api.clouds import AzureCloud, cloud_profile
from mosaic_api.domain import (
    EndpointAuthMode,
    ModelEndpoint,
    ModelProvider,
    PublicationStatus,
    publication_id,
    utc_now,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.integrations.aoai.client import CognitiveServicesClient
from mosaic_api.integrations.aoai.lifecycle_source import AzureAccountLifecycleSource
from mosaic_api.integrations.apim.client import ArmClient
from mosaic_api.model_onboarding import ONBOARDING_SYSTEM_ACTOR, WATCHED_PATHS
from onboarding_estate import (
    ADMIN,
    NEW,
    REAL_DATE,
    START,
    TENANT,
    OnboardingEstate,
    catalog_model,
    set_real_date,
)

NAME = "gpt-4.1-2025-04-14"


@pytest.fixture
async def estate(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[OnboardingEstate]:
    set_real_date(monkeypatch, REAL_DATE)
    built = OnboardingEstate()
    await built.setup()
    yield built
    await built.aclose()


# -- what counts as new ---------------------------------------------------------------------------


async def test_baseline_is_silent_and_each_new_thing_is_one_event(estate: OnboardingEstate) -> None:
    assert await estate.views() == []
    assert estate.notified() == []

    await estate.release(catalog_model(**NEW), catalog_model("gpt-4o", "2025-01-01"))
    found = {item.event.model.model_version: item for item in await estate.views()}
    assert found["2025-04-14"].event.kind == "newModel"
    assert found["2025-01-01"].event.kind == "newVersion"
    assert {item.outcome for item in found.values()} == {"reported"}
    assert found["2025-04-14"].event.location == "eastus2"
    assert found["2025-04-14"].event.sku_names == ["GlobalStandard"]
    # One notification for the read, not one for each model.
    assert estate.notified() == ["operation.modelDetected"]

    # Reading again, and restarting, finds nothing more.
    await estate.discover()
    estate.onboarding = estate.onboarding_service()
    await estate.run_pass()
    assert len(await estate.views()) == 2
    assert estate.notified() == ["operation.modelDetected"]


async def test_a_listed_version_gaining_a_deployment_type_is_an_event(
    estate: OnboardingEstate,
) -> None:
    estate.azure.models = [
        catalog_model("gpt-4o", "2024-11-20", skus=("GlobalStandard", "DataZoneStandard"))
    ]
    await estate.discover()
    (view,) = await estate.views()
    assert (view.event.kind, view.event.added_sku_name) == (
        "newDeploymentType",
        "DataZoneStandard",
    )
    await estate.discover()
    assert len(await estate.views()) == 1


async def test_events_lost_between_a_read_and_a_restart_are_caught_up(
    estate: OnboardingEstate,
) -> None:
    estate.lifecycle._listeners.clear()
    await estate.release(catalog_model(**NEW))
    assert await estate.views() == []
    estate.onboarding = estate.onboarding_service()
    await estate.run_pass()
    assert [item.event.kind for item in await estate.views()] == ["newModel"]


async def test_the_watcher_is_off_until_turned_on_and_reads_once_per_interval(
    estate: OnboardingEstate,
) -> None:
    estate.azure.models.append(catalog_model(**NEW))
    estate.clock.move(hours=25)
    estate.azure.requests.clear()
    await estate.run_pass()
    assert estate.azure.requests == []
    assert (await estate.onboarding.status(ADMIN)).settings.watch_enabled is False

    await estate.automate(watch=True)
    await estate.run_pass()
    (view,) = await estate.views()
    assert view.event.detected_by == "schedule"
    reads = len(estate.azure.requests)
    estate.clock.move(hours=23)
    await estate.run_pass()
    assert len(estate.azure.requests) == reads
    estate.clock.move(hours=2)
    await estate.run_pass()
    assert len(estate.azure.requests) > reads


# -- asking first ---------------------------------------------------------------------------------


async def test_a_policy_prepares_a_plan_and_one_click_deploys_and_publishes(
    estate: OnboardingEstate,
) -> None:
    before = estate.existing()
    await estate.save_policy(exposure=estate.publish_exposure())
    await estate.release(catalog_model(**NEW))
    await estate.run_pass()
    view = await estate.view()
    assert view.outcome == "staged" and view.plan is not None
    assert estate.azure.writes == []
    resolution = view.plan.resolution
    assert resolution.configuration is not None
    assert resolution.configuration.deployment_name == NAME
    assert resolution.configuration.capacity == 40
    assert resolution.configuration.version_upgrade_option == "NoAutoUpgrade"
    assert resolution.price.input_per_million is not None
    assert [step.kind for step in view.plan.steps] == ["deploy", "publish"]
    assert estate.notified() == ["operation.modelDetected", "operation.onboardingStaged"]

    done = await estate.approve()
    assert done.outcome == "applied", done.plan and done.plan.reason
    assert done.plan is not None and not done.plan.automatic
    assert done.plan.decided_by == ADMIN.object_id
    assert [item["name"] for item in estate.azure.writes] == [NAME]
    assert estate.existing() == before
    publication = await estate.publishing.get_publication(
        ADMIN, publication_id(TENANT, estate.gateway_id, estate.endpoint_id, NAME)
    )
    assert publication.status == PublicationStatus.PUBLISHED
    assert publication.enforcement is not None
    assert publication.enforcement.tokens_per_minute == 12_000
    assert estate.notified()[-1] == "operation.onboardingApplied"
    assert {
        "modelCatalog.detected",
        "modelOnboardingPlan.prepared",
        "modelOnboardingPlan.approved",
        "modelOnboardingPlan.stepSucceeded",
        "modelOnboardingPlan.applied",
    } <= set(estate.audited())

    # Nothing more happens to a finished plan.
    with pytest.raises(ConflictError):
        await estate.approve()
    await estate.run_pass()
    assert len(estate.azure.writes) == 1


@pytest.mark.parametrize("change", ["quota", "price", "environment"])
async def test_a_stale_plan_never_applies(estate: OnboardingEstate, change: str) -> None:
    await estate.save_policy()
    await estate.release(catalog_model(**NEW))
    await estate.run_pass()
    view = await estate.view()
    assert view.plan is not None
    reviewed = view.plan.resolution.digest
    if change == "quota":
        estate.azure.usages[0]["currentValue"] = 90
    elif change == "price":
        estate.azure.models[-1]["skus"][0]["name"] = "GlobalStandard"
        estate.clock.move(days=-3000)
    else:
        await estate.classify("production")
    with pytest.raises(ConflictError, match="changed since"):
        await estate.onboarding.approve(ADMIN, view.event.id, reviewed)
    assert estate.azure.writes == []
    again = await estate.view()
    assert again.outcome == "staged" and again.plan is not None
    assert again.plan.resolution.digest != reviewed
    # The updated plan is what an approval now runs.
    assert (await estate.approve()).outcome == "applied"


async def test_approval_is_refused_while_something_blocks_the_plan(
    estate: OnboardingEstate,
) -> None:
    await estate.save_policy()
    await estate.release(catalog_model(**NEW))
    await estate.run_pass()
    estate.azure.permissions = [{"actions": ["*/read"], "notActions": []}]
    view = await estate.view()
    assert view.plan is not None
    with pytest.raises(ConflictError):
        await estate.onboarding.approve(ADMIN, view.event.id, view.plan.resolution.digest)
    assert estate.azure.writes == []
    assert (await estate.view()).outcome == "staged"


async def test_dismiss_refresh_and_deployed_by_hand(estate: OnboardingEstate) -> None:
    await estate.save_policy()
    await estate.release(catalog_model(**NEW))
    await estate.run_pass()
    view = await estate.view()
    assert (await estate.onboarding.dismiss(ADMIN, view.event.id)).outcome == "dismissed"
    await estate.run_pass()
    assert (await estate.view()).outcome == "dismissed"
    assert (await estate.onboarding.refresh(ADMIN, view.event.id)).outcome == "staged"

    estate.azure.deployments.append(
        {
            "name": "by-hand",
            "sku": {"name": "GlobalStandard", "capacity": 1},
            "properties": {
                "model": {"format": "OpenAI", **NEW},
                "provisioningState": "Succeeded",
            },
        }
    )
    await estate.discover()
    await estate.run_pass()
    superseded = await estate.view()
    assert superseded.outcome == "superseded"
    assert superseded.plan is not None and "by-hand" in (superseded.plan.reason or "")


async def test_no_policy_only_reports_and_a_seen_model_stays_seen(
    estate: OnboardingEstate,
) -> None:
    await estate.release(catalog_model(**NEW))
    await estate.run_pass()
    view = await estate.view()
    assert view.outcome == "reported"
    await estate.onboarding.acknowledge(ADMIN, view.event.id)
    await estate.save_policy()
    await estate.run_pass()
    assert (await estate.view()).outcome == "acknowledged"


# -- automatic ------------------------------------------------------------------------------------


async def automatic(estate: OnboardingEstate, **guardrails: object) -> None:
    await estate.save_policy(
        name="Automatic",
        mode="autoApply",
        exposure=estate.publish_exposure(),
        guardrails={"minimumAgeHours": 0, **guardrails},
    )


async def test_an_automatic_policy_deploys_and_publishes_without_asking(
    estate: OnboardingEstate,
) -> None:
    before = estate.existing()
    await automatic(estate)
    await estate.automate()
    await estate.release(catalog_model(**NEW))
    estate.clock.move(days=1)
    await estate.run_pass()
    await estate.run_pass()
    done = await estate.view()
    assert done.outcome == "applied", done.plan and done.plan.reason
    assert done.plan is not None and done.plan.automatic
    assert done.plan.decided_by == ONBOARDING_SYSTEM_ACTOR
    assert [item["name"] for item in estate.azure.writes] == [NAME]
    assert estate.existing() == before
    assert estate.notified()[-1] == "operation.onboardingApplied"
    applied = [
        item
        for item in estate.repository.audit_events.values()
        if item.action == "modelOnboardingPlan.applied"
    ]
    assert applied[0].actor_object_id == ONBOARDING_SYSTEM_ACTOR
    assert applied[0].details["automatic"] is True


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("automationOff", "turned off"),
        ("production", "doesn't allow production"),
        ("unclassified", "no environment"),
        ("inputPrice", "over the policy's"),
        ("noPrice", "no price"),
        ("ambiguous", "More than one automatic policy"),
        ("noQuota", "None of the policy's deployment types"),
        ("readOnly", "Read-only"),
    ],
)
async def test_outside_its_limits_an_automatic_policy_asks(
    estate: OnboardingEstate, case: str, expected: str
) -> None:
    model = catalog_model(**NEW)
    if case == "noPrice":
        model = catalog_model("gpt-4-unpriced", "1")
    await automatic(estate, **({"maxInputPrice": 0.01} if case == "inputPrice" else {}))
    if case == "ambiguous":
        await automatic(estate)
        policies = await estate.onboarding.list_policies(ADMIN)
        assert len(policies) == 2
    if case != "automationOff":
        await estate.automate()
    if case in {"production", "unclassified"}:
        await estate.classify("production" if case == "production" else None)
    if case == "noQuota":
        estate.azure.usages[0]["currentValue"] = 100
    if case == "readOnly":
        from mosaic_api.domain import ModelEndpointUpdate

        await estate.endpoint_service.update(
            ADMIN, estate.endpoint_id, ModelEndpointUpdate(management_mode="observe")
        )
    await estate.release(model)
    estate.clock.move(days=1)
    await estate.run_pass()
    await estate.run_pass()
    view = await estate.view(model["name"])
    assert view.outcome == "staged" and view.plan is not None
    assert expected in (view.plan.reason or "")
    assert estate.azure.writes == []
    assert estate.notified()[-1] == "operation.onboardingStaged"
    # Handed to a person, it stays with a person even once the limit would pass.
    await estate.automate() if case == "automationOff" else None
    await estate.run_pass()
    assert (await estate.view(model["name"])).outcome == "staged"
    assert estate.azure.writes == []


async def test_production_needs_the_policys_opt_in(estate: OnboardingEstate) -> None:
    await estate.classify("production")
    await automatic(estate, productionOptIn=True)
    await estate.automate()
    await estate.release(catalog_model(**NEW))
    estate.clock.move(days=1)
    await estate.run_pass()
    assert (await estate.view()).outcome == "applied"


@pytest.mark.parametrize("today", [datetime(2026, 1, 3, 4, tzinfo=UTC), REAL_DATE])
async def test_the_real_date_never_decides_what_a_policy_does(
    monkeypatch: pytest.MonkeyPatch, today: datetime
) -> None:
    """Both are Saturdays: one long before the estate's Tuesday, one weeks after it."""

    set_real_date(monkeypatch, today)
    assert timedelta(0) <= utc_now() - today < timedelta(hours=1)
    estate = OnboardingEstate()
    try:
        await estate.setup()
        await automatic(estate)
        await estate.automate()
        await estate.release(catalog_model(**NEW))
        found = (await estate.view()).event.detected_at
        assert START < found <= estate.clock()
        estate.clock.move(days=1)
        await estate.run_pass()
        done = await estate.view()
        assert done.outcome == "applied", done.plan and done.plan.reason
        assert [item["name"] for item in estate.azure.writes] == [NAME]
    finally:
        await estate.aclose()


async def test_it_waits_for_its_age_and_hours_then_runs(estate: OnboardingEstate) -> None:
    await automatic(
        estate,
        minimumAgeHours=24,
        schedule={
            "timeZone": "America/New_York",
            "windows": [{"daysOfWeek": [0, 1, 2, 3, 4], "startTime": "09:00", "endTime": "17:00"}],
        },
    )
    await estate.automate()
    # Found on a Friday, it's a day old on Saturday, so it waits for Monday at nine in New York.
    estate.clock.move(days=3)
    await estate.release(catalog_model(**NEW))
    await estate.run_pass()
    view = await estate.view()
    assert view.outcome == "waiting" and view.plan is not None
    start = view.plan.not_before
    assert start == datetime(2026, 12, 28, 14, tzinfo=UTC)
    assert estate.azure.writes == []
    # A waiting plan needs nobody, so nobody is told.
    assert "operation.onboardingStaged" not in estate.notified()

    estate.clock.now = start
    estate.clock.move(minutes=-1)
    await estate.run_pass()
    assert (await estate.view()).outcome == "waiting"
    estate.clock.move(minutes=2)
    await estate.run_pass()
    assert (await estate.view()).outcome == "applied"


async def test_the_thirty_day_limit_and_one_at_a_time(estate: OnboardingEstate) -> None:
    await automatic(estate, maxAutomaticDeployments=1)
    await estate.automate()
    await estate.release(catalog_model(**NEW), catalog_model("gpt-4o-mini", "2024-07-18"))
    estate.clock.move(days=1)
    for _ in range(3):
        await estate.run_pass()
    outcomes = sorted(item.outcome for item in await estate.views())
    assert outcomes == ["applied", "staged"]
    assert len(estate.azure.writes) == 1


async def test_a_turned_off_policy_never_starts_a_waiting_plan(estate: OnboardingEstate) -> None:
    await automatic(estate, minimumAgeHours=48)
    await estate.automate()
    await estate.release(catalog_model(**NEW))
    await estate.run_pass()
    (policy,) = await estate.onboarding.list_policies(ADMIN)
    await estate.onboarding.save_policy(
        ADMIN,
        estate.policy(
            name=policy.name, mode="autoApply", enabled=False, expectedRevision=policy.revision
        ),
        policy.id,
    )
    estate.clock.move(days=5)
    await estate.run_pass()
    view = await estate.view()
    assert view.outcome == "staged" and view.plan is not None
    assert "turned off" in (view.plan.reason or "")
    assert estate.azure.writes == []


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("stageForApproval", "Newer also covers this model, and it asks first."),
        ("autoApply", "More than one automatic policy covers this model: Automatic, Newer."),
    ],
)
async def test_a_policy_turned_on_later_stops_a_waiting_plan(
    estate: OnboardingEstate, mode: str, expected: str
) -> None:
    await automatic(estate, minimumAgeHours=48)
    await estate.automate()
    await estate.release(catalog_model(**NEW))
    await estate.run_pass()
    assert (await estate.view()).outcome == "waiting"
    await estate.save_policy(name="Newer", mode=mode)
    estate.clock.move(days=5)
    await estate.run_pass()
    view = await estate.view()
    assert view.outcome == "staged" and view.plan is not None
    assert view.plan.reason == expected
    assert estate.azure.writes == []


@pytest.mark.parametrize("status", ["Preview", "Deprecating", None])
async def test_a_version_that_stops_being_generally_available_is_not_deployed_unasked(
    estate: OnboardingEstate, status: str | None
) -> None:
    await automatic(estate, minimumAgeHours=48)
    await estate.automate()
    await estate.release(catalog_model(**NEW))
    await estate.run_pass()
    estate.azure.models[-1]["lifecycleStatus"] = status
    estate.clock.move(days=5)
    await estate.run_pass()
    view = await estate.view()
    assert view.outcome == "staged" and view.plan is not None
    assert "The catalog lists this version" in (view.plan.reason or "")
    assert estate.azure.writes == []


async def test_a_policy_that_includes_previews_still_deploys_one(estate: OnboardingEstate) -> None:
    await estate.save_policy(
        mode="autoApply",
        match={"namePatterns": ["gpt-4*"], "includePreview": True},
        guardrails={"minimumAgeHours": 0},
    )
    await estate.automate()
    await estate.release(catalog_model(**NEW, lifecycleStatus="Preview"))
    estate.clock.move(days=1)
    await estate.run_pass()
    assert (await estate.view()).outcome == "applied"


@pytest.mark.parametrize("previews", [False, True])
async def test_an_approval_never_misses_a_lifecycle_change(
    estate: OnboardingEstate, previews: bool
) -> None:
    await estate.save_policy(match={"namePatterns": ["gpt-4*"], "includePreview": previews})
    await estate.release(catalog_model(**NEW))
    await estate.run_pass()
    view = await estate.view()
    assert view.plan is not None
    estate.azure.models[-1]["lifecycleStatus"] = "Preview"
    with pytest.raises(ConflictError, match="Something changed"):
        await estate.onboarding.approve(ADMIN, view.event.id, view.plan.resolution.digest)
    assert estate.azure.writes == []
    # Having read that, a person may still go ahead.
    assert (await estate.approve()).outcome == "applied"


async def test_an_unfinished_plan_is_not_forgotten_when_newer_models_fill_the_list(
    estate: OnboardingEstate, monkeypatch: pytest.MonkeyPatch
) -> None:
    await automatic(estate, minimumAgeHours=48)
    await estate.automate()
    await estate.release(catalog_model(**NEW))
    await estate.run_pass()
    waiting = await estate.view()
    assert waiting.outcome == "waiting"
    await estate.release(catalog_model("o4-mini", "2025-04-16"))
    monkeypatch.setattr("mosaic_api.repositories.memory_model_onboarding.MAX_LISTED_EVENTS", 1)
    assert len(await estate.repository.list_events(TENANT)) == 1
    assert [item.event.model.model_name for item in await estate.views()] == ["o4-mini", "gpt-4.1"]
    estate.clock.move(days=5)
    await estate.run_pass()
    done = await estate.onboarding.get_event(ADMIN, waiting.event.id)
    assert done.outcome == "applied"


async def test_automation_needs_an_always_running_host() -> None:
    estate = OnboardingEstate(hosting_verified=False)
    await estate.setup()
    try:
        with pytest.raises(ConflictError, match="always running"):
            await estate.automate()
        assert (await estate.onboarding.settings(TENANT)).automation_enabled is False
    finally:
        await estate.aclose()


# -- which endpoints this covers ------------------------------------------------------------------


class UnnamedSource(AzureAccountLifecycleSource):
    """What another provider adds: it reads the same endpoints, under a name nobody listed."""

    kind = "somethingNew"


@pytest.mark.parametrize("path", ["government", "somethingNew"])
async def test_an_unnamed_path_is_read_by_hand_and_nothing_follows(
    estate: OnboardingEstate, path: str
) -> None:
    """A new source or cloud must be added to ``WATCHED_PATHS`` before anything uses it."""

    cloud: AzureCloud = "government" if path == "government" else "commercial"
    endpoint = await estate.endpoints.get_endpoint(TENANT, estate.endpoint_id)
    assert endpoint is not None
    policy = await estate.save_policy()
    estate.endpoints.endpoints[endpoint.id] = endpoint.model_copy(
        update={
            "azure_cloud": cloud,
            "azure_connection_id": "connection-one" if cloud == "government" else None,
        }
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(estate.azure.handler)) as http:
        arm = ArmClient(
            cast(AsyncTokenCredential, FakeCredential()),
            client=http,
            base_url=cloud_profile(cloud).arm_endpoint,
        )
        source = AzureAccountLifecycleSource if path == "government" else UnnamedSource

        async def connected(*_: object) -> None:
            return None

        estate.lifecycle._sources = (
            source(lambda item: CognitiveServicesClient(arm, item), connected),
        )
        # An administrator's read works, and finds a new model that the policy matches.
        await estate.discover()
        await estate.release(catalog_model(**NEW))
        proposals = await estate.lifecycle.list_proposals(ADMIN, estate.endpoint_id)
        assert "new" in {item.change for item in proposals.items}

        await estate.automate(watch=True)
        estate.clock.move(days=2)
        estate.azure.requests.clear()
        await estate.run_pass()
        assert estate.azure.requests == []
        assert estate.azure.writes == []
        assert await estate.views() == []
        assert estate.notified() == []
        assert (await estate.onboarding.status(ADMIN)).supported_endpoints == 0
        assert (await estate.onboarding.choices(ADMIN)).endpoints == []
        with pytest.raises(ValidationError, match="covers only endpoints"):
            await estate.onboarding.save_policy(
                ADMIN, estate.policy(expectedRevision=policy.revision), policy.id
            )


async def test_only_commercial_accounts_with_a_resource_id_are_watched(
    estate: OnboardingEstate,
) -> None:
    """Widening a source that is already named must not widen what is watched either."""

    account = await estate.endpoints.get_endpoint(TENANT, estate.endpoint_id)
    assert account is not None

    def watched(endpoint: ModelEndpoint) -> bool:
        return estate.lifecycle.path(endpoint) in WATCHED_PATHS

    found = {
        (provider, cloud, auth, bool(resource))
        for provider, cloud, auth, resource in product(
            ModelProvider,
            ("commercial", "government"),
            EndpointAuthMode,
            (account.azure_resource_id, None),
        )
        if watched(
            account.model_copy(
                update={
                    "provider": provider,
                    "azure_cloud": cloud,
                    "auth_mode": auth,
                    "azure_resource_id": resource,
                }
            )
        )
    }
    assert found == {
        (provider, "commercial", EndpointAuthMode.MANAGED_IDENTITY, True)
        for provider in (ModelProvider.AZURE_OPENAI, ModelProvider.AZURE_AI_FOUNDRY)
    }


# -- policies -------------------------------------------------------------------------------------


async def test_policies_need_confirmation_current_revisions_and_known_endpoints(
    estate: OnboardingEstate,
) -> None:
    with pytest.raises(ValidationError, match="Confirm"):
        await estate.save_policy(enableConfirmed=False)
    with pytest.raises(ValidationError, match="covers only endpoints"):
        await estate.save_policy(endpointIds=["missing"])
    policy = await estate.save_policy()
    with pytest.raises(ConflictError):
        await estate.onboarding.save_policy(ADMIN, estate.policy(expectedRevision=9), policy.id)
    with pytest.raises(ConflictError):
        await estate.onboarding.delete_policy(ADMIN, policy.id, 9)
    await estate.onboarding.delete_policy(ADMIN, policy.id, policy.revision)
    assert await estate.onboarding.list_policies(ADMIN) == []


async def test_preview_says_what_would_happen_and_changes_nothing(
    estate: OnboardingEstate,
) -> None:
    await estate.release(catalog_model(**NEW), catalog_model("o4-mini", "2025-04-16"))
    await estate.automate()
    estate.clock.move(days=2)
    preview = await estate.onboarding.preview(
        ADMIN, estate.policy(mode="autoApply", guardrails={"minimumAgeHours": 0})
    )
    outcomes = {item.model.model_name: item.outcome for item in preview.items}
    assert outcomes == {"gpt-4.1": "wouldDeploy", "o4-mini": "notCovered"}
    assert estate.azure.writes == []
    assert {item.outcome for item in await estate.views()} == {"reported"}
    asked = await estate.onboarding.preview(ADMIN, estate.policy())
    assert {item.outcome for item in asked.items} == {"wouldPrepare", "notCovered"}


async def test_preview_counts_the_thirty_day_limit_as_execution_does(
    estate: OnboardingEstate,
) -> None:
    await automatic(estate, maxAutomaticDeployments=2)
    await estate.automate()
    await estate.release(catalog_model(**NEW))
    estate.clock.move(days=1)
    await estate.run_pass()
    assert (await estate.view()).outcome == "applied"
    (policy,) = await estate.onboarding.list_policies(ADMIN)
    # Stopped here, so the next two stay open for the preview to judge.
    await estate.stop_automation()
    await estate.release(catalog_model("gpt-4o-mini", "2024-07-18"))
    await estate.release(catalog_model("gpt-4.1-mini", "2025-04-14"))
    await estate.automate()

    async def outcomes(policy_id: str | None) -> dict[str, str]:
        found = await estate.onboarding.preview(ADMIN, policy, policy_id)
        return {item.model.model_name: item.outcome for item in found.items}

    # One is left of two, and the model found first gets it.
    assert await outcomes(policy.id) == {
        "gpt-4o-mini": "wouldDeploy",
        "gpt-4.1-mini": "wouldPrepare",
    }
    # Without its identity it's a new policy, which the saved one overlaps.
    assert set((await outcomes(None)).values()) == {"wouldPrepare"}
