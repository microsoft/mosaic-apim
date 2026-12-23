"""What a plan does when something goes wrong, and that it never writes twice."""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from mosaic_api.domain import ModelAccessSettings, PublishedResource
from mosaic_api.errors import ConflictError, UpstreamError
from mosaic_api.model_deployments import DeploymentRecoveryRequest
from mosaic_api.model_onboarding import PlanStatus
from mosaic_api.model_pools import ModelPoolCreate, ModelPoolUpdate, PoolMemberSpec, PoolModelSpec
from mosaic_api.services.model_pools import (
    has_unapplied_changes,
    intent_digest,
    model_specs,
)
from onboarding_estate import (
    ADMIN,
    NEW,
    REAL_DATE,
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


async def staged(estate: OnboardingEstate, **policy: Any) -> None:
    await estate.save_policy(**policy)
    await estate.release(catalog_model(**NEW))
    await estate.run_pass()
    assert (await estate.view()).outcome == "staged"


# -- the deployment -------------------------------------------------------------------------------


async def test_a_refused_deployment_fails_with_azures_reason(estate: OnboardingEstate) -> None:
    await staged(estate)
    estate.azure.write_status = 400
    view = await estate.approve()
    assert view.outcome == "failed" and view.plan is not None
    assert "Marketplace" in (view.plan.reason or "")
    assert len(estate.azure.writes) == 1
    assert estate.notified()[-1] == "operation.onboardingFailed"
    # Starting over is a person's choice, and a new reviewed plan.
    with pytest.raises(ConflictError):
        await estate.onboarding.resume(ADMIN, view.event.id)
    await estate.run_pass()
    assert len(estate.azure.writes) == 1
    estate.azure.write_status = 201
    assert (await estate.onboarding.refresh(ADMIN, view.event.id)).outcome == "staged"
    assert (await estate.approve()).outcome == "applied"


async def test_an_unconfirmed_deployment_is_never_created_again(estate: OnboardingEstate) -> None:
    await staged(estate, exposure=estate.publish_exposure())
    estate.azure.timeout_after_write = True
    view = await estate.approve()
    assert view.outcome == "needsAttention" and view.plan is not None
    assert "won't create it again" in (view.plan.reason or "")
    assert len(estate.azure.writes) == 1
    for _ in range(2):
        await estate.run_pass()
    assert (await estate.view()).outcome == "needsAttention"
    assert len(estate.azure.writes) == 1

    # An administrator reconciles it in Deployment history, and the plan picks up from there.
    step = view.plan.step("deploy")
    assert step is not None and step.run_id is not None
    estate.azure.accepted_reads = 0
    await estate.deployments.reconcile(
        ADMIN,
        estate.endpoint_id,
        step.run_id,
        DeploymentRecoveryRequest(confirm_worker_stopped=True, confirm_no_pending_operation=True),
    )
    await estate.run_pass()
    assert (await estate.view()).outcome == "applied"
    assert len(estate.azure.writes) == 1


async def test_a_deployment_refused_before_its_write_goes_back_to_a_person(
    estate: OnboardingEstate,
) -> None:
    await staged(estate)
    view = await estate.view()
    assert view.plan is not None
    plan = estate.deployments.plan

    async def busy(*_args: Any, **_kwargs: Any) -> Any:
        raise ConflictError("An Azure deployment is active or unconfirmed.")

    estate.deployments.plan = busy  # type: ignore[method-assign]
    returned = await estate.approve()
    assert returned.outcome == "staged" and returned.plan is not None
    assert "active or unconfirmed" in (returned.plan.reason or "")
    assert returned.plan.decided_by is None
    assert estate.azure.writes == []
    estate.deployments.plan = plan  # type: ignore[method-assign]
    assert (await estate.approve()).outcome == "applied"


@pytest.mark.parametrize("stop_after", range(1, 9))
async def test_a_restart_at_any_step_finishes_with_one_write(
    estate: OnboardingEstate, stop_after: int
) -> None:
    """Stop the runner after each number of saved steps, restart, and let the next pass finish."""

    await staged(estate, exposure=estate.publish_exposure())
    view = await estate.view()
    assert view.plan is not None
    runner = estate.onboarding._runner
    advance, count = runner.advance, 0

    async def limited(plan: Any) -> bool:
        nonlocal count
        if count >= stop_after:
            raise RuntimeError("The API stopped")
        moved = await advance(plan)
        count += moved
        return bool(moved)

    runner.advance = limited
    await estate.onboarding.approve(ADMIN, view.event.id, view.plan.resolution.digest)
    await estate.settle()
    estate.onboarding = estate.onboarding_service()
    await estate.run_pass()
    done = await estate.view()
    assert done.outcome == "applied", done.plan and done.plan.reason
    assert [item["name"] for item in estate.azure.writes] == [NAME]


# -- publishing -----------------------------------------------------------------------------------


async def test_a_failed_publication_leaves_the_deployment_and_can_continue(
    estate: OnboardingEstate,
) -> None:
    await staged(estate, exposure=estate.publish_exposure())
    apply = estate.publishing.apply

    async def refused(*_args: Any, **_kwargs: Any) -> Any:
        raise ConflictError("The gateway is busy.")

    estate.publishing.apply = refused  # type: ignore[method-assign]
    view = await estate.approve()
    assert view.outcome == "failed" and view.plan is not None
    assert "is deployed, but publishing it stopped" in (view.plan.reason or "")
    with pytest.raises(ConflictError):
        await estate.onboarding.refresh(ADMIN, view.event.id)

    estate.publishing.apply = apply  # type: ignore[method-assign]
    await estate.onboarding.resume(ADMIN, view.event.id)
    await estate.settle()
    assert (await estate.view()).outcome == "applied"
    assert len(estate.azure.writes) == 1


async def test_a_publish_whose_run_was_not_recorded_is_found_or_asked_about(
    estate: OnboardingEstate,
) -> None:
    await staged(estate, exposure=estate.publish_exposure())
    apply, sent = estate.publishing.apply, []

    async def lost(*args: Any, **kwargs: Any) -> Any:
        sent.append(await apply(*args, **kwargs))
        raise RuntimeError("The API stopped before it saved the run")

    estate.publishing.apply = lost  # type: ignore[method-assign]
    view = await estate.approve()
    assert view.outcome == "applying"
    await estate.publishing.wait_for_idle()
    estate.publishing.apply = apply  # type: ignore[method-assign]
    await estate.run_pass()
    done = await estate.view()
    assert done.outcome == "applied" and done.plan is not None
    step = done.plan.step("publish")
    assert step is not None and step.run_id == sent[0].id
    assert len(sent) == 1


async def test_an_unread_deployment_is_refreshed_once_then_asks(estate: OnboardingEstate) -> None:
    await staged(estate, exposure=estate.publish_exposure())

    async def unreadable(*_args: Any, **_kwargs: Any) -> Any:
        raise UpstreamError("Azure timed out")

    sync = estate.endpoint_service.sync_now
    estate.endpoint_service.sync_now = unreadable  # type: ignore[method-assign]
    view = await estate.approve()
    assert view.outcome == "needsAttention" and view.plan is not None
    assert "can't read it back" in (view.plan.reason or "")
    estate.endpoint_service.sync_now = sync  # type: ignore[method-assign]
    await estate.onboarding.resume(ADMIN, view.event.id)
    await estate.settle()
    assert (await estate.view()).outcome == "applied"
    assert len(estate.azure.writes) == 1


@pytest.mark.parametrize("mode", ["stageForApproval", "autoApply"])
async def test_a_publication_that_would_have_no_limit_is_left_to_a_person(
    estate: OnboardingEstate, mode: str
) -> None:
    candidates = estate.publishing.publishable_models

    async def unlimited(*args: Any, **kwargs: Any) -> Any:
        return [
            item.model_copy(update={"token_limits_supported": False})
            for item in await candidates(*args, **kwargs)
        ]

    estate.publishing.publishable_models = unlimited  # type: ignore[method-assign]
    if mode == "autoApply":
        await automatic(estate, exposure=estate.publish_exposure())
        await estate.run_pass()
        view = await estate.view()
    else:
        await staged(estate, exposure=estate.publish_exposure())
        view = await estate.approve()
    assert view.outcome == "failed" and view.plan is not None
    assert "can't apply the plan's token limit" in (view.plan.reason or "")
    assert len(estate.azure.writes) == 1
    assert await estate.publishing.list_publications(ADMIN) == []


async def test_a_publication_someone_started_with_other_limits_is_not_finished(
    estate: OnboardingEstate,
) -> None:
    await staged(estate, exposure=estate.publish_exposure())
    create = estate.publishing.create

    async def other(actor: Any, request: Any) -> Any:
        generous = request.enforcement.model_copy(update={"tokens_per_minute": 900_000})
        made = await create(actor, request.model_copy(update={"enforcement": generous}))
        part = PublishedResource(kind="api", name=made.api_name, resource_id="/apis/started")
        await estate.gateways.record_publication_state(
            made.model_copy(update={"resources": [part]})
        )
        raise ConflictError("This model already has a publication on this gateway.")

    estate.publishing.create = other  # type: ignore[method-assign]
    view = await estate.approve()
    assert view.outcome == "failed"
    await estate.onboarding.resume(ADMIN, view.event.id)
    await estate.settle()
    view = await estate.view()
    assert view.outcome == "failed" and view.plan is not None
    assert "different limits or access" in (view.plan.reason or "")
    assert estate.publishing._tasks == set()


# -- dismissing -----------------------------------------------------------------------------------


async def test_a_plan_dismissed_after_deploying_can_still_be_finished(
    estate: OnboardingEstate,
) -> None:
    await staged(estate, exposure=estate.publish_exposure())
    apply = estate.publishing.apply

    async def refused(*_args: Any, **_kwargs: Any) -> Any:
        raise ConflictError("The gateway is busy.")

    estate.publishing.apply = refused  # type: ignore[method-assign]
    view = await estate.approve()
    assert (await estate.onboarding.dismiss(ADMIN, view.event.id)).outcome == "dismissed"
    with pytest.raises(ConflictError, match="Continue the plan"):
        await estate.onboarding.refresh(ADMIN, view.event.id)
    await estate.run_pass()
    assert (await estate.view()).outcome == "dismissed"
    estate.publishing.apply = apply  # type: ignore[method-assign]
    await estate.onboarding.resume(ADMIN, view.event.id)
    await estate.settle()
    assert (await estate.view()).outcome == "applied"
    assert len(estate.azure.writes) == 1


async def test_a_plan_dismissed_after_a_refused_deployment_can_be_prepared_again(
    estate: OnboardingEstate,
) -> None:
    await staged(estate)
    estate.azure.write_status = 400
    view = await estate.approve()
    await estate.onboarding.dismiss(ADMIN, view.event.id)
    with pytest.raises(ConflictError):
        await estate.onboarding.resume(ADMIN, view.event.id)
    assert (await estate.onboarding.refresh(ADMIN, view.event.id)).outcome == "staged"


# -- pools ----------------------------------------------------------------------------------------


async def pool(estate: OnboardingEstate, *, mixed: bool = True) -> str:
    """A published, governed pool that serves gpt-4o."""

    created = await estate.pools.create(
        ADMIN,
        ModelPoolCreate(
            gateway_id=estate.gateway_id,
            display_name="Chat pool",
            models=[
                PoolModelSpec(
                    public_name="chat",
                    allow_mixed_versions=mixed,
                    members=[
                        PoolMemberSpec(
                            model_endpoint_id=estate.endpoint_id, deployment_name="gpt-4o-prod"
                        )
                    ],
                )
            ],
        ),
    )
    await estate.pools.update(
        ADMIN,
        created.id,
        ModelPoolUpdate(
            governed_access=ModelAccessSettings(keys_enabled=True, entra_enabled=False)
        ),
    )
    plan = await estate.pools.plan(ADMIN, created.id)
    await estate.pools.apply(ADMIN, created.id, plan.id)
    await estate.pools.wait_for_idle()
    applied = await estate.pools.get_pool(ADMIN, created.id)
    assert applied.has_applied_api() and not has_unapplied_changes(applied)
    return created.id


def joins(pool_id: str) -> dict[str, Any]:
    return {"kind": "pool", "pool": {"poolId": pool_id}}


async def test_a_new_version_joins_its_pool_model_drained(estate: OnboardingEstate) -> None:
    pool_id = await pool(estate)
    await estate.save_policy(
        mode="autoApply",
        exposure=joins(pool_id),
        guardrails={"minimumAgeHours": 0},
    )
    await estate.automate()
    await estate.release(catalog_model("gpt-4o", "2024-08-06"))
    estate.clock.move(days=1)
    await estate.run_pass()
    view = await estate.view("gpt-4o")
    assert view.outcome == "applied", view.plan and view.plan.reason
    changed = await estate.pools.get_pool(ADMIN, pool_id)
    (model,) = changed.models
    assert [(item.deployment_name, item.drained) for item in model.members] == [
        ("gpt-4o-prod", False),
        ("gpt-4o-2024-08-06", True),
    ]
    assert not has_unapplied_changes(changed)


async def test_a_new_model_joins_as_its_own_pool_model(estate: OnboardingEstate) -> None:
    pool_id = await pool(estate)
    await staged(estate, exposure=joins(pool_id))
    view = await estate.approve()
    assert view.outcome == "applied", view.plan and view.plan.reason
    changed = await estate.pools.get_pool(ADMIN, pool_id)
    assert [item.public_name for item in changed.models] == ["chat", NAME]
    assert not changed.models[1].members[0].drained


async def test_a_pool_with_someone_elses_changes_is_left_alone(estate: OnboardingEstate) -> None:
    pool_id = await pool(estate)
    await staged(estate, exposure=joins(pool_id))
    view = await estate.view()
    assert view.plan is not None
    await estate.pools.update(ADMIN, pool_id, ModelPoolUpdate(max_retries=1))
    with pytest.raises(ConflictError, match="nobody has applied"):
        await estate.onboarding.approve(ADMIN, view.event.id, view.plan.resolution.digest)
    assert estate.azure.writes == []
    assert len((await estate.pools.get_pool(ADMIN, pool_id)).models) == 1


async def test_pool_changed_between_saving_and_applying_is_not_shipped(
    estate: OnboardingEstate,
) -> None:
    pool_id = await pool(estate)
    await staged(estate, exposure=joins(pool_id))
    plan = estate.pools.plan

    async def raced(*args: Any, **kwargs: Any) -> Any:
        reviewed = await plan(*args, **kwargs)
        await estate.pools.update(ADMIN, pool_id, ModelPoolUpdate(max_retries=1))
        return reviewed

    estate.pools.plan = raced  # type: ignore[method-assign]
    view = await estate.approve()
    assert view.outcome == "needsAttention" and view.plan is not None
    assert "someone changed the pool" in (view.plan.reason or "")
    assert has_unapplied_changes(await estate.pools.get_pool(ADMIN, pool_id))


@pytest.mark.parametrize(
    "change", [{"listed": False}, {"display_name": "Chat"}, {"allow_mixed_versions": False}]
)
async def test_a_concurrent_change_to_the_pools_models_is_never_undone(
    estate: OnboardingEstate, change: dict[str, Any]
) -> None:
    """None of these reach the gateway, so only the authored fields show that they changed."""

    pool_id = await pool(estate)
    await staged(estate, exposure=joins(pool_id))
    update = estate.pools.update

    async def raced(*args: Any, **kwargs: Any) -> Any:
        estate.pools.update = update  # type: ignore[method-assign]
        current = await estate.pools.get_pool(ADMIN, pool_id)
        (spec,) = model_specs(current)
        changed = await update(
            ADMIN, pool_id, ModelPoolUpdate(models=[spec.model_copy(update=change)])
        )
        assert intent_digest(changed) == intent_digest(current)
        return await update(*args, **kwargs)

    estate.pools.update = raced  # type: ignore[method-assign]
    view = await estate.approve()
    assert view.outcome == "failed" and view.plan is not None
    assert "changed after it was read" in (view.plan.reason or "")

    await estate.onboarding.resume(ADMIN, view.event.id)
    await estate.settle()
    assert (await estate.view()).outcome == "applied"
    chat, added = (await estate.pools.get_pool(ADMIN, pool_id)).models
    assert all(getattr(chat, key) == value for key, value in change.items())
    assert added.public_name == NAME


# -- turning automation off -----------------------------------------------------------------------


async def automatic(estate: OnboardingEstate, **policy: Any) -> None:
    """An automatic policy whose wait is over, for a model nothing has deployed yet."""

    guardrails = {"minimumAgeHours": 0, **policy.pop("guardrails", {})}
    await estate.save_policy(mode="autoApply", guardrails=guardrails, **policy)
    await estate.automate()
    await estate.release(catalog_model(**NEW))
    estate.clock.move(days=1)


async def test_turning_it_off_while_azure_is_being_checked_stops_the_write(
    estate: OnboardingEstate,
) -> None:
    await automatic(estate)
    validate, calls = estate.deployments._validate, 0

    async def suspended(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        found = await validate(*args, **kwargs)
        calls += 1
        if calls == 3:  # Planning, applying, and the last check inside the deployment's own task.
            await estate.stop_automation()
        return found

    estate.deployments._validate = suspended  # type: ignore[method-assign]
    await estate.run_pass()
    view = await estate.view()
    assert calls == 3 and estate.azure.writes == []
    assert view.outcome == "staged" and view.plan is not None
    assert view.plan.reason == "Automatic deployment was turned off."
    (run,) = await estate.deployments.list_runs(ADMIN, estate.endpoint_id)
    assert run.status == "failed" and not run.write_attempted
    # The account isn't left locked, so a person can go ahead.
    assert (await estate.approve()).outcome == "applied"
    assert len(estate.azure.writes) == 1


async def test_turning_it_off_while_the_gateway_is_being_checked_stops_the_publication(
    estate: OnboardingEstate,
) -> None:
    await automatic(estate, exposure=estate.publish_exposure())
    snapshot = estate.publishing._access_snapshot

    async def suspended(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("boundary") == "apply":
            await estate.stop_automation()
        return await snapshot(*args, **kwargs)

    estate.publishing._access_snapshot = suspended  # type: ignore[method-assign]
    await estate.run_pass()
    estate.publishing._access_snapshot = snapshot  # type: ignore[method-assign]
    view = await estate.view()
    assert view.outcome == "needsAttention" and view.plan is not None
    assert "not published. Automatic deployment was turned off." in (view.plan.reason or "")
    assert estate.apim.writes == []
    await estate.onboarding.resume(ADMIN, view.event.id)
    await estate.settle()
    assert (await estate.view()).outcome == "applied"


async def interrupted(estate: OnboardingEstate) -> None:
    """Start the automatic plan, and stop the API before it sends the deployment."""

    runner = estate.onboarding._runner
    advance = runner.advance

    async def limited(plan: Any) -> bool:
        if plan.step("deploy").reviewed_plan_id is not None:
            raise RuntimeError("The API stopped")
        return bool(await advance(plan))

    runner.advance = limited
    await estate.run_pass()
    assert (await estate.view()).outcome == "applying" and estate.azure.writes == []
    estate.onboarding = estate.onboarding_service()


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("hours", "outside the hours"),
        ("price", "no price"),
        ("production", "doesn't allow production"),
        ("asks", "Ask first also covers this model"),
        ("preview", "doesn't include previews"),
    ],
)
async def test_a_restarted_automatic_plan_meets_every_limit_again(
    estate: OnboardingEstate, change: str, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = {"daysOfWeek": [2], "startTime": "09:00", "endTime": "17:00"}
    await automatic(
        estate, guardrails={"schedule": {"timeZone": "America/New_York", "windows": [window]}}
    )
    await interrupted(estate)
    if change == "hours":
        estate.clock.move(hours=12)
    elif change == "price":

        async def unpriced(*_args: Any, **_kwargs: Any) -> None:
            return None

        monkeypatch.setattr(estate.pricing, "quote", unpriced)
    elif change == "production":
        await estate.classify("production")
    elif change == "asks":
        await estate.save_policy(name="Ask first")
    else:
        estate.azure.models[-1]["lifecycleStatus"] = "Preview"
    await estate.run_pass()
    view = await estate.view()
    assert estate.azure.writes == []
    assert view.outcome == "staged" and view.plan is not None
    assert reason in (view.plan.reason or ""), view.plan.reason


async def test_a_restarted_automatic_plan_still_within_its_limits_deploys_once(
    estate: OnboardingEstate,
) -> None:
    await automatic(estate, guardrails={"maxAutomaticDeployments": 1})
    await interrupted(estate)
    await estate.run_pass()
    assert (await estate.view()).outcome == "applied"
    assert [item["name"] for item in estate.azure.writes] == [NAME]


async def test_a_deployment_already_sent_is_followed_whatever_the_limits_say_now(
    estate: OnboardingEstate,
) -> None:
    """The run was made, but the API stopped before the plan recorded it."""

    await automatic(estate)
    apply = estate.deployments.apply

    async def lost(*args: Any, **kwargs: Any) -> Any:
        await apply(*args, **kwargs)
        raise RuntimeError("The API stopped before it saved the run")

    estate.deployments.apply = lost  # type: ignore[method-assign]
    await estate.run_pass()
    estate.deployments.apply = apply  # type: ignore[method-assign]
    await asyncio.gather(*estate.deployments._tasks)
    assert (await estate.view()).outcome == "applying" and len(estate.azure.writes) == 1
    await estate.stop_automation()
    await estate.run_pass()
    assert (await estate.view()).outcome == "applied"
    assert len(estate.azure.writes) == 1


@pytest.mark.parametrize("stop", ["automation", "policy"])
@pytest.mark.parametrize("after", ["review", "deploy"])
async def test_turning_it_off_stops_the_next_write(
    estate: OnboardingEstate, stop: str, after: str
) -> None:
    await estate.save_policy(
        mode="autoApply", exposure=estate.publish_exposure(), guardrails={"minimumAgeHours": 0}
    )
    await estate.automate()
    await estate.release(catalog_model(**NEW))
    estate.clock.move(days=1)
    runner = estate.onboarding._runner
    advance = runner.advance

    async def watched(plan: Any) -> bool:
        deploy = plan.step("deploy")
        ready = deploy.reviewed_plan_id is not None and deploy.run_id is None
        if (ready if after == "review" else deploy.status == "succeeded") and not off:
            off.append(True)
            if stop == "automation":
                await estate.stop_automation()
            else:
                (policy,) = await estate.onboarding.list_policies(ADMIN)
                await estate.onboarding.delete_policy(ADMIN, policy.id, policy.revision)
        return bool(await advance(plan))

    off: list[bool] = []
    runner.advance = watched
    await estate.run_pass()
    view = await estate.view()
    assert off and view.plan is not None
    if after == "review":
        assert view.outcome == "staged" and estate.azure.writes == []
    else:
        assert view.outcome == "needsAttention" and len(estate.azure.writes) == 1
        assert "not published" in (view.plan.reason or "")
        # A person can finish what automation started.
        await estate.onboarding.resume(ADMIN, view.event.id)
        await estate.settle()
        assert (await estate.view()).outcome == "applied"
        assert len(estate.azure.writes) == 1


# -- one worker at a time -------------------------------------------------------------------------


async def test_only_one_worker_runs_a_plan(estate: OnboardingEstate) -> None:
    await staged(estate)
    view = await estate.view()
    assert view.plan is not None
    scope = f"modelOnboardingPlan:{view.plan.id}"
    await estate.gateways.acquire_scope_lease(
        view.plan.tenant_id, scope, "another-worker", lease_seconds=60
    )
    held = await estate.approve()
    assert held.outcome == PlanStatus.APPLYING
    assert estate.azure.writes == []
    await estate.gateways.release_scope_lease(view.plan.tenant_id, scope, "another-worker")
    await estate.run_pass()
    assert (await estate.view()).outcome == "applied"
    assert len(estate.azure.writes) == 1
