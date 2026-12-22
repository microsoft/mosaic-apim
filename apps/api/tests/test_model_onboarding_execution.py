"""What a plan does when something goes wrong, and that it never writes twice."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from mosaic_api.domain import ModelAccessSettings
from mosaic_api.errors import ConflictError, UpstreamError
from mosaic_api.model_deployments import DeploymentRecoveryRequest
from mosaic_api.model_onboarding import OnboardingSettingsUpdate, PlanStatus
from mosaic_api.model_pools import ModelPoolCreate, ModelPoolUpdate, PoolMemberSpec, PoolModelSpec
from mosaic_api.services.model_pools import has_unapplied_changes
from onboarding_estate import ADMIN, NEW, OnboardingEstate, catalog_model

NAME = "gpt-4.1-2025-04-14"


@pytest.fixture
async def estate() -> AsyncIterator[OnboardingEstate]:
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


async def test_a_pool_update_from_a_stale_read_is_refused(estate: OnboardingEstate) -> None:
    pool_id = await pool(estate)
    with pytest.raises(ConflictError, match="changed after it was read"):
        await estate.pools.update(
            ADMIN, pool_id, ModelPoolUpdate(max_retries=1), expected_intent="something else"
        )


# -- turning automation off -----------------------------------------------------------------------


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
                settings = await estate.onboarding.settings(plan.tenant_id)
                await estate.onboarding.update_settings(
                    ADMIN,
                    OnboardingSettingsUpdate(
                        expected_revision=settings.revision,
                        watch_enabled=False,
                        automation_enabled=False,
                    ),
                )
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
