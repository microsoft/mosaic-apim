"""Approving a held model: one save, checked again first, and only what was shown. ADR 0058."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest
from mosaic_api.cost_centers import (
    CostCenter,
    CostCenterLimit,
    CostCenterLimitsUpdate,
    CostCenterResourceAccess,
    CostCenterUpdate,
    PersonLimits,
    PooledQuota,
    exact_resource_key,
    limits_version,
    resource_access_version,
)
from mosaic_api.domain import EntitlementResource, ModelAccessSettings, Publication
from mosaic_api.errors import ConflictError, UpstreamError
from mosaic_api.model_adoption import Adoption, AdoptionApproval, AdoptionDismissal
from mosaic_api.notifications import NotificationDelivery, NotificationEvent
from mosaic_api.repositories.base import LeaseLostError
from mosaic_api.repositories.memory_model_adoption import InMemoryModelAdoptionRepository
from mosaic_api.services import adoption_worker
from mosaic_api.services.adoption_review import APPROVAL_TRIES
from mosaic_api.services.adoption_worker import CENTERS_A_RUN
from mosaic_api.services.cost_centers import stored_cost_center
from mosaic_api.services.notification_email import _notification_path
from mosaic_api.services.notifications import notification_summary, notification_title
from mosaic_api.services.teams import _subject_path
from test_adoption_worker import DAY, Bench, _add, bench, held
from test_cost_centers import ok
from test_entra_cost_center_runtime import CENTER, audit
from test_governed_lifecycle import ACTOR, TENANT
from test_model_access_repositories import lease_fence
from test_model_adoption import GENERAL, NOW, ROUTES, client, rule

__all__ = ["bench"]


async def approve(bench: Bench, add: Adoption, digest: str | None = None) -> Adoption:
    return await bench.review.approve(
        ACTOR, add.id, AdoptionApproval(expected_digest=digest or add.digest)
    )


async def refused(bench: Bench, add: Adoption, digest: str | None = None) -> dict[str, Any]:
    with pytest.raises(ConflictError) as error:
        await approve(bench, add, digest)
    return error.value.details


async def center(bench: Bench, center_id: str = CENTER) -> CostCenter:
    found = await bench.cost_center_records.get_cost_center(TENANT, center_id)
    assert found is not None
    return found


async def held_in(bench: Bench, center_id: str, **changes: Any) -> Adoption:
    await bench.rules_for(center_id, rule(**changes))
    await bench.publish(1)
    await bench.classify("small")
    await bench.worker.run()
    [add] = await bench.adds()
    return add


async def automatic(bench: Bench) -> Adoption:
    await bench.switch(True, automatic_access_allowed=True)
    return await held_in(bench, CENTER, access="automatic")


async def automatic_in(bench: Bench, number: int) -> Adoption:
    """The same for another model, among others that wait."""

    await bench.rules_for(CENTER, rule(access="automatic"))
    model = await bench.publish(number, bench.now + DAY)
    await bench.classify("small")
    await bench.worker.run()
    return next(
        item for item in await bench.adds()
        if item.resource.id == model and item.cost_center_id == CENTER
    )


async def grants(bench: Bench) -> list[Any]:
    return [
        item
        for item in await bench.entitlements.list_entitlements(TENANT)
        if item.resource.id == "model-1"
    ]


def before_each_save(bench: Bench, change: Callable[[], Any], times: int = 99) -> list[int]:
    """Do something between what an approval read and what it writes."""

    commit, calls = bench.store.commit_add, [0]

    async def late(*args: Any) -> None:
        calls[0] += 1
        if calls[0] <= times:
            await change()
        await commit(*args)

    bench.store.commit_add = late  # type: ignore[method-assign]
    return calls


async def nothing_changed(bench: Bench, add: Adoption, before: CostCenter) -> None:
    assert await center(bench, before.id) == before
    assert (await bench.review.get(ACTOR, add.id)).status == "held"
    assert bench.center_audits() == [] and len(bench.notices()) == 1
    assert "modelAdoption.approved" not in {item["action"] for item in bench.audits()}


# -- what it writes ------------------------------------------------------------------------------


async def test_approving_adds_the_access_and_the_limit_in_one_save(bench: Bench) -> None:
    add = await held(bench)
    other = CostCenterLimit(
        resource=EntitlementResource(kind="modelApi", id=bench.model_id),
        person=PersonLimits(calls_per_minute=5),
    )
    await bench.change_center(limits=[other], description="As it was")
    before = await center(bench)
    bench.now += DAY
    done = await approve(bench, add)
    after = await center(bench)
    assert [(item.resource, item.mode) for item in after.resource_access] == [
        (add.resource, "requestOnly")
    ]
    assert after.limits == [
        other, CostCenterLimit(resource=add.resource, pool=PooledQuota(monthly_tokens=1000)),
    ]
    # Everything else is as it was.
    changed = {"limits", "resource_access", "updated_at", "etag"}
    assert after.model_dump(exclude=changed) == before.model_dump(exclude=changed)

    stored = await bench.review.get(ACTOR, add.id)
    for item in (done, stored):
        assert (item.status, item.decided_by, item.decided_as, item.decided_at) == (
            "added", ACTOR.object_id, "administrator", bench.now,
        )
        assert item.access_synced is None and not item.automatic
        assert item.history[-1].action == "approved"
    [entry] = bench.center_audits()
    assert (entry["resourceId"], entry["actorObjectId"]) == (CENTER, ACTOR.object_id)
    assert entry["details"] == {
        "adoptionId": add.id, "modelApiId": add.resource.id, "access": "requestOnly",
    }
    assert bench.audits()[-1]["action"] == "modelAdoption.approved"
    # Nobody has access until they ask for it.
    assert await grants(bench) == []
    assert (await refused(bench, add))["reason"] == "notHeld"


@pytest.mark.parametrize("saved", [False, True])
async def test_in_general_only_the_limit_is_added(bench: Bench, saved: bool) -> None:
    add = await held_in(bench, GENERAL, access=None)
    if saved:
        await stored_cost_center(bench.cost_center_records, ACTOR, GENERAL)
    assert (await bench.cost_center_records.get_cost_center(TENANT, GENERAL) is not None) == saved
    done = await approve(bench, add)
    after = await center(bench, GENERAL)
    assert after.resource_access == [] and [item.resource for item in after.limits] == [
        add.resource
    ]
    assert done.status == "added" and done.access_synced is None and await grants(bench) == []


async def test_an_approval_is_one_transaction_that_ends_with_the_lease(bench: Bench) -> None:
    if isinstance(bench.store, InMemoryModelAdoptionRepository):
        pytest.skip("Only Cosmos DB has transactions")
    add = await held(bench)
    batches = bench.cosmos.containers["desired"].batches
    before = len(batches)
    await approve(bench, add)
    [batch] = [
        operations
        for _, operations in batches[before:]
        if any(item[1][0] == CENTER for item in operations)
    ]
    kinds = [
        (item[0], (item[1][1] if item[0] == "replace" else item[1][0]).get("entityType"))
        for item in batch
    ]
    assert kinds == [
        ("replace", "costCenter"),
        ("replace", "modelAdoption"),
        ("create", "auditEvent"),
        ("create", "auditEvent"),
        ("create", "notificationEvent"),
        ("replace", "scopeLease"),
    ]
    # Each replace names the version that was read.
    assert all(item[2]["if_match_etag"] for item in batch if item[0] == "replace")


# -- only what was shown -------------------------------------------------------------------------


async def test_what_changed_since_it_was_shown_has_to_be_looked_at_again(bench: Bench) -> None:
    add = await held(bench)
    before = await center(bench)
    priced = bench.rules.priced

    async def dearer(tenant_id: str, models: Any) -> Any:
        return [replace(item, input_price=9.0) for item in await priced(tenant_id, models)]

    bench.rules.priced = dearer  # type: ignore[method-assign]
    details = await refused(bench, add)
    assert details["reason"] == "adoptionChanged" and details["digest"] != add.digest
    now = await bench.review.get(ACTOR, add.id)
    assert (now.digest, now.input_price, now.history[-1].action) == (
        details["digest"], 9.0, "checked",
    )
    await nothing_changed(bench, add, before)
    # An old answer doesn't work twice, and the new one does.
    assert (await refused(bench, add))["reason"] == "adoptionChanged"
    assert (await approve(bench, now)).status == "added"


async def test_a_tightened_bound_stops_an_approval_until_it_is_loosened(bench: Bench) -> None:
    add = await held(bench)
    before = await center(bench)
    await bench.switch(True, max_pooled_monthly_tokens=500)
    details = await refused(bench, add)
    assert details["reason"] == "blocked"
    now = await bench.review.get(ACTOR, add.id)
    assert now.status == "blocked"
    # Knowing its digest doesn't help.
    assert (await refused(bench, now))["reason"] == "blocked"
    assert await center(bench) == before
    await bench.switch(True)
    checked = await bench.review.check(ACTOR, add.id)
    assert (await approve(bench, checked)).status == "added"


async def test_what_had_nothing_to_copy_is_blocked_until_a_limit_comes_back(
    bench: Bench,
) -> None:
    source = EntitlementResource(kind="modelApi", id=bench.model_id)
    add = await held_in(bench, CENTER, limits={"kind": "copy", "resource": source.model_dump()})
    assert (add.status, add.person, add.pool) == ("blocked", None, None)
    assert "nothingToCopy" in {item.code for item in add.checks}
    # Nothing was restored, so the reason is the same.
    still = await bench.review.check(ACTOR, add.id)
    assert (still.status, still.pool, still.checks) == ("blocked", None, add.checks)
    # What comes back has to fit the bounds, like any other limit.
    await bench.switch(True, max_pooled_monthly_tokens=800)
    much = PooledQuota(monthly_tokens=900)
    await bench.change_center(limits=[CostCenterLimit(resource=source, pool=much)])
    high = await bench.review.check(ACTOR, add.id)
    assert (high.status, high.pool) == ("blocked", much)
    assert [item.code for item in high.checks if item.result == "block"] == ["limitTooHigh"]


async def test_lowering_a_copied_limit_that_was_too_high_unblocks_the_model(bench: Bench) -> None:
    source = EntitlementResource(kind="modelApi", id=bench.model_id)
    much, less = PooledQuota(monthly_tokens=900), PooledQuota(monthly_tokens=700)
    await bench.switch(True, max_pooled_monthly_tokens=800)
    await bench.change_center(limits=[CostCenterLimit(resource=source, pool=much)])
    add = await held_in(bench, CENTER, limits={"kind": "copy", "resource": source.model_dump()})
    assert (add.status, add.pool) == ("blocked", much)
    await bench.change_center(limits=[CostCenterLimit(resource=source, pool=less)])
    # Approving what was shown before adds nothing, and saves what there is to approve now.
    assert (await refused(bench, add))["reason"] == "adoptionChanged"
    now = await bench.review.get(ACTOR, add.id)
    assert (now.status, now.pool) == ("held", less)
    assert (await bench.review.check(ACTOR, add.id)).digest == now.digest
    assert (await approve(bench, now)).pool == less


async def test_limits_that_were_shown_stay_when_something_else_blocks_the_model(
    bench: Bench,
) -> None:
    source = EntitlementResource(kind="modelApi", id=bench.model_id)
    shown, later = PooledQuota(monthly_tokens=700), PooledQuota(monthly_tokens=600)
    await bench.change_center(limits=[CostCenterLimit(resource=source, pool=shown)])
    add = await held_in(bench, CENTER, limits={"kind": "copy", "resource": source.model_dump()})
    assert (add.status, add.pool) == ("held", shown)
    await bench.classify()
    assert (await bench.review.check(ACTOR, add.id)).status == "blocked"
    await bench.change_center(limits=[CostCenterLimit(resource=source, pool=later)])
    assert (await bench.review.check(ACTOR, add.id)).pool == shown
    await bench.classify("small")
    now = await bench.review.check(ACTOR, add.id)
    assert (now.status, now.pool, now.digest) == ("held", shown, add.digest)


async def test_a_limit_that_came_back_is_the_one_that_is_shown_and_added(bench: Bench) -> None:
    source = EntitlementResource(kind="modelApi", id=bench.model_id)
    add = await held_in(bench, CENTER, limits={"kind": "copy", "resource": source.model_dump()})
    first, later = PooledQuota(monthly_tokens=700), PooledQuota(monthly_tokens=900)
    await bench.change_center(limits=[CostCenterLimit(resource=source, pool=first)])
    checked = await bench.review.check(ACTOR, add.id)
    assert (checked.status, checked.pool) == ("held", first) and checked.digest != add.digest
    # Once it has limits they stay as they were shown, whatever the other model gets.
    await bench.change_center(limits=[CostCenterLimit(resource=source, pool=later)])
    assert (await approve(bench, checked)).status == "added"
    assert {item.resource.id: item.pool for item in (await center(bench)).limits} == {
        source.id: later, add.resource.id: first,
    }


@pytest.mark.parametrize("mode", ["hold", "add"])
async def test_a_model_whose_class_was_taken_away_is_not_approved_until_it_has_it_back(
    bench: Bench, mode: str
) -> None:
    add = await held_in(bench, CENTER, mode=mode)
    before = await center(bench)
    await bench.classify()
    assert (await refused(bench, add))["reason"] == "blocked"
    now = await bench.review.get(ACTOR, add.id)
    assert (now.status, now.class_key) == ("blocked", "")
    assert [item.code for item in now.checks if item.result == "block"] == ["classChanged"]
    assert await center(bench) == before and bench.center_audits() == []
    await bench.classify("small")
    checked = await bench.review.check(ACTOR, add.id)
    assert (await approve(bench, checked)).status == "added"


@pytest.mark.parametrize("why", ["changed", "off", "removed", "another"])
@pytest.mark.parametrize("checked", [False, True])
async def test_a_rule_that_changed_since_has_to_be_seen_and_then_blocks_nothing(
    bench: Bench, why: str, checked: bool
) -> None:
    add = await held(bench)
    if why == "removed":
        policy = await bench.store.get_policy(TENANT, CENTER)
        assert policy is not None
        await bench.remove(policy)
    elif why == "another":
        await bench.rules_for(CENTER, rule(name="First", access="automatic"), rule())
    else:
        await bench.rules_for(
            CENTER,
            rule() if why == "off" else rule(mode="add"),
            enabled=why != "off",
        )
    before = await center(bench)
    if checked:
        await bench.review.check(ACTOR, add.id)
    # What they saw is from before the change, so nothing is added yet.
    details = await refused(bench, add)
    now = await bench.review.get(ACTOR, add.id)
    assert details == {"reason": "adoptionChanged", "digest": now.digest}
    assert now.digest != add.digest
    await nothing_changed(bench, add, before)
    [note] = [item for item in now.checks if item.code in {"ruleChanged", "ruleOff"}]
    assert note.code == ("ruleOff" if why in {"off", "removed"} else "ruleChanged")
    assert note.result == "hold" and "after this was proposed" in note.message
    # Once they've seen it, it stops nothing.
    done = await approve(bench, now)
    # The rule as it was.
    assert done.status == "added" and done.rule == add.rule
    assert (await center(bench)).access_mode_for(add.resource) == "requestOnly"


async def test_a_change_to_another_rule_is_not_mentioned(bench: Bench) -> None:
    add = await held(bench)
    await bench.rules_for(CENTER, rule(name="Big ones", classes=["frontier"]), rule())
    done = await approve(bench, add)
    assert done.status == "added"
    assert not {item.code for item in done.checks} & {"ruleChanged", "ruleOff"}


@pytest.mark.parametrize("why", ["byHand", "modelReplaced", "centerGone"])
async def test_an_add_that_has_lost_its_point_is_not_approved(bench: Bench, why: str) -> None:
    add = await held(bench)
    if why == "byHand":
        await bench.change_center(
            limits=[CostCenterLimit(resource=add.resource, pool=PooledQuota(monthly_calls=5))]
        )
    elif why == "modelReplaced":
        await bench.made(add.resource.id, bench.now + DAY)
    else:
        bench.drop_center(CENTER)
    before = await bench.cost_center_records.get_cost_center(TENANT, CENTER)
    assert (await refused(bench, add))["reason"] == "superseded"
    assert (await bench.review.get(ACTOR, add.id)).status == "superseded"
    assert await bench.cost_center_records.get_cost_center(TENANT, CENTER) == before
    assert bench.center_audits() == []


async def test_with_the_switch_off_nothing_is_approved(bench: Bench) -> None:
    add = await held(bench)
    before = await center(bench)
    await bench.switch(False)
    assert (await refused(bench, add))["reason"] == "off"
    await nothing_changed(bench, add, before)
    assert (await bench.review.dismiss(ACTOR, add.id, AdoptionDismissal())).status == "dismissed"


# -- while others are saving ---------------------------------------------------------------------


async def test_an_edit_during_the_approval_is_kept(bench: Bench) -> None:
    add = await held(bench)

    async def edit() -> None:
        await bench.change_center(description="Edited meanwhile")

    calls = before_each_save(bench, edit, times=1)
    assert (await approve(bench, add)).status == "added"
    after = await center(bench)
    assert calls == [2] and after.description == "Edited meanwhile"
    assert after.access_mode_for(add.resource) == "requestOnly"
    assert len(bench.center_audits()) == 1


async def test_limits_saved_during_an_approval_do_not_take_its_limit_away(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A limits save writes the whole list, so it has to be the list it was checked against."""

    other = EntitlementResource(kind="modelApi", id=bench.model_id)
    add = await held(bench)
    service = bench.cost_centers._entitlements
    checks = service.require_resource_limit_policies
    approved = False

    async def approved_meanwhile(*args: Any) -> None:
        nonlocal approved
        if not approved:
            approved = True
            await approve(bench, add)
        await checks(*args)

    monkeypatch.setattr(service, "require_resource_limit_policies", approved_meanwhile)
    mine = CostCenterLimitsUpdate(
        limits=[CostCenterLimit(resource=other, pool=PooledQuota(monthly_tokens=50))]
    )
    with pytest.raises(ConflictError, match="changed; reload it"):
        await bench.cost_centers.set_limits(ACTOR, CENTER, mine)
    after = await center(bench)
    assert [item.resource for item in after.limits] == [add.resource]
    assert after.access_mode_for(add.resource) == "requestOnly"


async def test_a_page_opened_before_an_approval_cannot_undo_it(bench: Bench) -> None:
    add = await held(bench)
    opened = await center(bench)
    await approve(bench, add)
    approved = await center(bench)
    with pytest.raises(ConflictError) as limits:
        await bench.cost_centers.set_limits(
            ACTOR,
            CENTER,
            CostCenterLimitsUpdate(limits=[], expected_version=limits_version(opened)),
        )
    with pytest.raises(ConflictError) as access:
        await bench.cost_centers.update_cost_center(
            ACTOR,
            CENTER,
            CostCenterUpdate(
                resource_access=[], expected_resource_access_version=resource_access_version(opened)
            ),
        )
    assert [item.value.details["reason"] for item in (limits, access)] == [
        "limitsChanged", "resourceAccessChanged",
    ]
    assert await center(bench) == approved


async def test_an_edit_that_adds_the_model_wins(bench: Bench) -> None:
    add = await held(bench)
    mine = CostCenterLimit(resource=add.resource, pool=PooledQuota(monthly_calls=5))

    async def edit() -> None:
        await bench.change_center(limits=[mine])

    before_each_save(bench, edit, times=1)
    assert (await refused(bench, add))["reason"] == "superseded"
    after = await center(bench)
    assert after.limits == [mine] and after.resource_access == []


async def test_a_cost_center_that_never_stands_still_is_left_alone(bench: Bench) -> None:
    add = await held(bench)
    edits = iter(range(99))

    async def edit() -> None:
        await bench.change_center(description=f"Edit {next(edits)}")

    calls = before_each_save(bench, edit)
    assert (await refused(bench, add))["reason"] == "costCenterChanged"
    assert calls == [APPROVAL_TRIES] == [3]
    after = await center(bench)
    assert after.limits == [] and after.description == "Edit 2"
    await nothing_changed(bench, add, after)


async def test_a_dismissal_during_the_approval_wins(bench: Bench) -> None:
    add = await held(bench)
    before = await center(bench)

    async def dismiss() -> None:
        await bench.review.dismiss(ACTOR, add.id, AdoptionDismissal())

    before_each_save(bench, dismiss, times=1)
    assert await refused(bench, add) == {"reason": "notHeld", "status": "dismissed"}
    assert await center(bench) == before and bench.center_audits() == []


async def test_two_approvals_at_once_add_it_once(bench: Bench) -> None:
    add = await held(bench)
    results = await asyncio.gather(
        approve(bench, add), approve(bench, add), return_exceptions=True
    )
    assert [isinstance(item, Adoption) for item in results].count(True) == 1
    [error] = [item for item in results if isinstance(item, ConflictError)]
    assert error.details["reason"] == "notHeld"
    assert len((await center(bench)).limits) == len(bench.center_audits()) == 1


async def test_an_approval_whose_lease_is_gone_writes_nothing(bench: Bench) -> None:
    """The bounds could have changed since it checked them."""

    add = await held(bench)
    before = await center(bench)

    async def let_go() -> None:
        # Whoever holds it, the way a lease that ran out is taken over.
        if isinstance(bench.store, InMemoryModelAdoptionRepository):
            bench.gateways.scope_leases.clear()
        else:
            items = bench.cosmos.containers["desired"].items
            for key in [key for key, it in items.items() if it["entityType"] == "scopeLease"]:
                del items[key]

    calls = before_each_save(bench, let_go)
    with pytest.raises(ConflictError, match="Try again"):
        await approve(bench, add)
    # It isn't a changed record, so it isn't tried again by itself.
    assert calls == [1]
    await nothing_changed(bench, add, before)


async def test_no_bound_is_saved_between_the_checks_and_the_write(bench: Bench) -> None:
    add = await held(bench)
    saves: list[asyncio.Task[Any]] = []
    order: list[str] = []

    async def save_bounds() -> None:
        async def save() -> None:
            await bench.bound(enabled=True)
            order.append("bounds")

        saves.append(asyncio.create_task(save()))
        await asyncio.sleep(0.05)
        order.append("add")

    before_each_save(bench, save_bounds)
    assert (await approve(bench, add)).status == "added"
    await asyncio.gather(*saves)
    assert order == ["add", "bounds"]


@pytest.mark.parametrize("part", ["center", "adoption", "notice", "lease"])
async def test_a_refused_save_leaves_none_of_it(bench: Bench, part: str) -> None:
    add = await held(bench)
    commit = bench.store.commit_add
    args: list[Any] = []

    async def stop(*given: Any) -> None:
        args.extend(given)
        raise RuntimeError("stop here")

    bench.store.commit_add = stop  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await approve(bench, add)
    before = await center(bench)
    # The approval let go of the lease, which is what the last case is about.
    if part != "lease":
        args[5] = await lease_fence(bench.gateways, tenant=TENANT)
    if part == "center":
        args[0] = args[0].model_copy(update={"etag": "older"})
    if part == "adoption":
        args[1] = args[1].model_copy(update={"etag": "older"})
    if part == "notice":
        args[4] = args[4].model_copy(update={"id": bench.notices()[0]["id"]})
    with pytest.raises((ConflictError, LeaseLostError)):
        await commit(*args)
    await nothing_changed(bench, add, before)
    if part == "lease":
        return
    args[0], args[1] = await center_with(bench, args[0]), await adoption_with(bench, args[1])
    args[4] = args[4].model_copy(update={"id": "its-own"})
    # And it was only that part.
    await commit(*args)
    assert (await bench.review.get(ACTOR, add.id)).status == "added"


async def center_with(bench: Bench, changed: CostCenter) -> CostCenter:
    return changed.model_copy(update={"etag": (await center(bench)).etag})


async def adoption_with(bench: Bench, changed: Adoption) -> Adoption:
    return changed.model_copy(update={"etag": (await bench.review.get(ACTOR, changed.id)).etag})


# -- the group's grant ---------------------------------------------------------------------------


async def test_automatic_access_makes_exactly_the_groups_grant(bench: Bench) -> None:
    add = await automatic(bench)
    methods = ("PUT", "PATCH", "DELETE", "POST")
    writes = [list(bench.apim.write_paths(method)) for method in methods]
    before = {item.id for item in await bench.entitlements.list_entitlements(TENANT)}
    done = await approve(bench, add)
    assert done.access_synced is True
    [grant] = await grants(bench)
    assert (grant.managed_by, grant.cost_center_id, grant.enabled) == (
        "costCenterAutomatic", CENTER, True,
    )
    assert grant.subject.kind == "securityGroup"
    everyone = {item.id for item in await bench.entitlements.list_entitlements(TENANT)}
    assert everyone - before == {grant.id}
    # Someone still applies it to the gateway.
    assert [list(bench.apim.write_paths(method)) for method in methods] == writes
    assert bench.audits()[-1]["action"] == "modelAdoption.accessFinished"


async def test_a_grant_that_fails_is_made_by_the_next_run(bench: Bench) -> None:
    add = await automatic(bench)
    sync, failing = bench.grants.sync_cost_center_access, True
    calls: list[str] = []

    async def unsure(actor: Any, center_id: str) -> Any:
        calls.append(actor.object_id)
        if failing:
            raise UpstreamError("The directory is away")
        return await sync(actor, center_id)

    bench.grants.sync_cost_center_access = unsure  # type: ignore[method-assign]
    done = await approve(bench, add)
    # The add is saved, and says what's missing.
    assert (done.status, done.access_synced) == ("added", False)
    assert (await center(bench)).access_mode_for(add.resource) == "automatic"
    with pytest.raises(RuntimeError, match="1 cost centers"):
        await bench.worker.run()
    # Turning the switch off doesn't take back what a person approved.
    await bench.switch(False, automatic_access_allowed=True)
    failing = False
    await bench.worker.run()
    assert (await bench.review.get(ACTOR, add.id)).access_synced is True
    [grant] = await grants(bench)
    assert grant.enabled
    await bench.worker.run()
    assert calls == [ACTOR.object_id, "system:model-adoption", "system:model-adoption"]


async def test_a_grant_that_fails_does_not_stop_new_models(bench: Bench) -> None:
    add = await automatic(bench)

    async def failing(*_: Any) -> Any:
        raise UpstreamError("The directory is away")

    bench.grants.sync_cost_center_access = failing  # type: ignore[method-assign]
    await approve(bench, add)
    await bench.publish(2)
    await bench.classify("small")
    with pytest.raises(RuntimeError, match="0 new models"):
        await bench.worker.run()
    assert len(await bench.events()) == 2


async def without_a_grant(bench: Bench, add: Adoption) -> Any:
    """Approve it while the directory is away. Gives back the sync, as it was."""

    sync = bench.grants.sync_cost_center_access

    async def away(*_: Any) -> Any:
        raise UpstreamError("The directory is away")

    bench.grants.sync_cost_center_access = away  # type: ignore[method-assign]
    assert (await approve(bench, add)).access_synced is False
    bench.grants.sync_cost_center_access = sync  # type: ignore[method-assign]
    return sync


async def test_a_grant_is_done_only_when_it_is_there(bench: Bench) -> None:
    """The sync leaves out a model that can't be used at the moment, and doesn't say so."""

    add = await automatic(bench)
    await without_a_grant(bench, add)
    model = await bench.gateways.get_model_api(TENANT, add.resource.id)
    assert model is not None and model.publication_id is not None
    publication = await bench.gateways.get_publication(TENANT, model.publication_id)
    assert publication is not None
    await bench.gateways.record_publication_state(
        publication.model_copy(update={"governed_access": None})
    )
    before = len(bench.audits())
    await bench.worker.run()
    assert (await bench.review.get(ACTOR, add.id)).access_synced is False
    assert await grants(bench) == [] and len(bench.audits()) == before
    # It can be used again, and the next run makes the grant.
    await bench.gateways.record_publication_state(publication)
    await bench.worker.run()
    assert (await bench.review.get(ACTOR, add.id)).access_synced is True
    [grant] = await grants(bench)
    assert grant.enabled


@pytest.mark.parametrize("why", ["notAutomatic", "modelGone", "modelReplaced", "centerGone"])
async def test_a_grant_nobody_will_need_ends_without_one(bench: Bench, why: str) -> None:
    add = await automatic(bench)
    await without_a_grant(bench, add)
    if why == "notAutomatic":
        await bench.change_center(
            resource_access=[CostCenterResourceAccess(resource=add.resource, mode="requestOnly")]
        )
    elif why == "modelGone":
        del bench.gateways.model_apis[add.resource.id]
    elif why == "modelReplaced":
        await bench.made(add.resource.id, bench.now + DAY)
    else:
        bench.drop_center(CENTER)
    called = count_syncs(bench)
    await bench.worker.run()
    # Access that was taken away is synced once more, in case its grant is still on.
    assert called == ([CENTER] if why == "notAutomatic" else [])
    now = await bench.review.get(ACTOR, add.id)
    assert (now.status, now.access_synced, now.history[-1].action) == (
        "added", None, "accessNotNeeded",
    )
    assert now.history[-1].note and await grants(bench) == []
    assert await bench.store.list_unfinished(TENANT) == []


async def request_only(bench: Bench, add: Adoption) -> None:
    await bench.change_center(
        resource_access=[CostCenterResourceAccess(resource=add.resource, mode="requestOnly")]
    )


async def test_a_grant_left_on_after_its_access_was_taken_away_is_turned_off(bench: Bench) -> None:
    """The approval made it, and then failed. An edit took it away, and its sync failed too."""

    add = await automatic(bench)
    sync = bench.grants.sync_cost_center_access

    async def made_then_lost(*args: Any) -> Any:
        await sync(*args)
        raise UpstreamError("The answer was lost")

    bench.grants.sync_cost_center_access = made_then_lost  # type: ignore[method-assign]
    assert (await approve(bench, add)).access_synced is False
    await request_only(bench, add)
    tried = await failing_syncs(bench)
    with pytest.raises(RuntimeError, match="1 cost centers"):
        await bench.worker.run()
    # Not ended while the grant may still be on.
    assert tried == [CENTER] and (await bench.review.get(ACTOR, add.id)).access_synced is False
    [grant] = await grants(bench)
    assert grant.enabled
    bench.grants.sync_cost_center_access = sync  # type: ignore[method-assign]
    await bench.worker.run()
    assert (await bench.review.get(ACTOR, add.id)).access_synced is None
    [grant] = await grants(bench)
    assert not grant.enabled


async def test_access_that_is_taken_away_while_its_grant_is_made_is_not_done(bench: Bench) -> None:
    """The edit's own sync failed, so the grant is still on, and someone has to turn it off."""

    add = await automatic(bench)
    sync = await without_a_grant(bench, add)

    async def taken_away(*args: Any) -> Any:
        found = await sync(*args)
        await request_only(bench, add)
        return found

    bench.grants.sync_cost_center_access = taken_away  # type: ignore[method-assign]
    await bench.worker.run()
    assert (await bench.review.get(ACTOR, add.id)).access_synced is False
    [grant] = await grants(bench)
    assert grant.enabled
    bench.grants.sync_cost_center_access = sync  # type: ignore[method-assign]
    await bench.worker.run()
    assert (await bench.review.get(ACTOR, add.id)).access_synced is None
    [grant] = await grants(bench)
    assert not grant.enabled


async def test_access_that_is_given_back_meanwhile_is_still_to_come(bench: Bench) -> None:
    add = await automatic(bench)
    sync = await without_a_grant(bench, add)
    wanted = (await center(bench)).resource_access
    await request_only(bench, add)

    async def given_back(*args: Any) -> Any:
        found = await sync(*args)
        await bench.change_center(resource_access=wanted)
        return found

    bench.grants.sync_cost_center_access = given_back  # type: ignore[method-assign]
    await bench.worker.run()
    assert (await bench.review.get(ACTOR, add.id)).access_synced is False
    bench.grants.sync_cost_center_access = sync  # type: ignore[method-assign]
    await bench.worker.run()
    assert (await bench.review.get(ACTOR, add.id)).access_synced is True


def count_syncs(bench: Bench) -> list[str]:
    """The cost centers whose access is synced from now on."""

    sync, called = bench.grants.sync_cost_center_access, list[str]()

    async def counted(actor: Any, center_id: str) -> Any:
        called.append(center_id)
        return await sync(actor, center_id)

    bench.grants.sync_cost_center_access = counted  # type: ignore[method-assign]
    return called


async def leave(bench: Bench, model_id: str, **changes: Any) -> Publication:
    """Change the model's publication, and give back how it was."""

    model = await bench.gateways.get_model_api(TENANT, model_id)
    assert model is not None and model.publication_id is not None
    before = await bench.gateways.get_publication(TENANT, model.publication_id)
    assert before is not None
    await bench.gateways.record_publication_state(before.model_copy(update=changes))
    return before


UNUSABLE: dict[str, dict[str, Any]] = {
    "noSettings": {"governed_access": None},
    "keysOnly": {"governed_access": ModelAccessSettings(keys_enabled=True, entra_enabled=False)},
    "unpublished": {"resources": [], "unpublished_at": NOW},
}


@pytest.mark.parametrize("why", ["fine", "groupNotVerified", *UNUSABLE])
async def test_asking_first_and_the_sync_agree(bench: Bench, why: str) -> None:
    add = await automatic(bench)
    await without_a_grant(bench, add)
    if why in UNUSABLE:
        await leave(bench, add.resource.id, **UNUSABLE[why])
    if why == "groupNotVerified":
        found = await center(bench)
        assert found.entra_binding is not None
        await bench.change_center(
            entra_binding=found.entra_binding.model_copy(
                update={"verification_state": "failed", "verified_at": None}
            )
        )
    blocked = await bench.grants.automatic_access_blocked(
        await center(bench), add.resource, bench.grants.governed_records(TENANT)
    )
    made = await bench.grants.make_automatic_access(ACTOR, CENTER)
    assert (blocked is None) == (why == "fine")
    assert (exact_resource_key(add.resource) in made) == (why == "fine")


@pytest.mark.parametrize("why", list(UNUSABLE))
async def test_waiting_for_a_model_costs_no_sync_and_is_no_failure(bench: Bench, why: str) -> None:
    add = await automatic(bench)
    await without_a_grant(bench, add)
    before = await leave(bench, add.resource.id, **UNUSABLE[why])
    called = count_syncs(bench)
    for _ in range(10):
        await bench.worker.run()
    assert called == [] and (await bench.review.get(ACTOR, add.id)).access_synced is False
    await bench.gateways.record_publication_state(before)
    await bench.worker.run()
    assert called == [CENTER] and (await bench.review.get(ACTOR, add.id)).access_synced is True


async def test_a_grant_for_another_group_is_not_this_ones(bench: Bench) -> None:
    add = await automatic(bench)
    await without_a_grant(bench, add)
    sync = bench.grants.sync_cost_center_access

    async def group_changes(actor: Any, center_id: str) -> Any:
        found = await sync(actor, center_id)
        before = await center(bench)
        assert before.entra_binding is not None
        # Straight into the store: another group was verified the moment the sync was done.
        bench.put_center(
            before.model_copy(
                update={
                    "entra_binding": before.entra_binding.model_copy(
                        update={"group_object_id": "77777777-7777-4777-8777-777777777777"}
                    )
                }
            )
        )
        return found

    bench.grants.sync_cost_center_access = group_changes  # type: ignore[method-assign]
    await bench.worker.run()
    assert (await bench.review.get(ACTOR, add.id)).access_synced is False


async def waiting_centers(bench: Bench, count: int, models: int = 1) -> None:
    """Cost centers like Research, each with approved models and no grant yet."""

    for number in range(1, models + 1):
        await bench.publish(number)
    found = [await bench.gateways.get_model_api(TENANT, f"model-{n + 1}") for n in range(models)]
    like = await center(bench)
    for number in range(count):
        resources = [{"kind": "modelApi", "id": model.id} for model in found if model]
        bench.put_center(
            like.model_copy(
                update={
                    "id": f"center-{number:02}",
                    "resource_access": [
                        CostCenterResourceAccess.model_validate(
                            {"resource": item, "mode": "automatic"}
                        )
                        for item in resources
                    ],
                }
            )
        )
        await bench.store.record(
            [
                _add(
                    number * models + at, status="added", access="automatic", access_synced=False,
                    cost_center_id=f"center-{number:02}", resource=resources[at],
                    model_created_at=model.created_at,
                )
                for at, model in enumerate(found) if model
            ],
            audit(),
        )


@pytest.mark.parametrize("state", [{"enabled": False}, {"revocation": "under way"}])
async def test_a_grant_that_is_off_or_being_revoked_is_not_made(
    bench: Bench, state: dict[str, Any]
) -> None:
    add = await automatic(bench)
    sync = await without_a_grant(bench, add)

    async def not_in_force(*args: Any) -> Any:
        return [item.model_copy(update=state) for item in await sync(*args)]

    bench.grants.sync_cost_center_access = not_in_force  # type: ignore[method-assign]
    await bench.worker.run()
    assert (await bench.review.get(ACTOR, add.id)).access_synced is False


async def test_grants_that_wait_do_not_hold_up_one_that_can_be_made(bench: Bench) -> None:
    """More of them than a run may try, and all older."""

    await waiting_centers(bench, CENTERS_A_RUN + 5)
    await leave(bench, "model-1", governed_access=None)
    await bench.switch(True, automatic_access_allowed=True)
    add = await automatic_in(bench, 2)
    await without_a_grant(bench, add)
    called = count_syncs(bench)
    await bench.worker.run()
    assert called == [CENTER] and (await bench.review.get(ACTOR, add.id)).access_synced is True


async def test_one_sync_makes_every_grant_of_a_cost_center(bench: Bench) -> None:
    await waiting_centers(bench, 1, models=5)
    called = count_syncs(bench)
    await bench.worker.run()
    assert called == ["center-00"]
    assert [item.access_synced for item in await bench.adds()] == [True] * 5


async def failing_syncs(bench: Bench, then: Callable[[], None] = lambda: None) -> list[str]:
    tried: list[str] = []

    async def failing(_actor: Any, center_id: str) -> Any:
        tried.append(center_id)
        then()
        raise UpstreamError("The directory is away")

    bench.grants.sync_cost_center_access = failing  # type: ignore[method-assign]
    return tried


async def test_failing_grants_leave_room_for_new_models_and_take_turns(bench: Bench) -> None:
    await waiting_centers(bench, 25)
    await bench.classify("small")
    tried = await failing_syncs(bench)
    names = [f"center-{number:02}" for number in range(25)]
    with pytest.raises(RuntimeError, match="20 cost centers"):
        await bench.worker.run()
    # The oldest first, and the new model still got its turn.
    assert tried == names[:CENTERS_A_RUN] and len(await bench.events()) == 1
    tried.clear()
    with pytest.raises(RuntimeError):
        await bench.worker.run()
    # Those it hadn't come to, then those that failed longest ago.
    assert tried == [*names[20:], *names[:15]]
    tried.clear()
    with pytest.raises(RuntimeError):
        await bench.worker.run()
    assert tried == [*names[15:], *names[:10]]


async def test_slow_grants_leave_time_for_new_models(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    await waiting_centers(bench, 5)
    await bench.classify("small")
    clock = [0.0]
    monkeypatch.setattr(adoption_worker, "monotonic", lambda: clock[0])
    tried = await failing_syncs(bench, lambda: clock.append(clock.pop() + 60))
    with pytest.raises(RuntimeError, match="2 cost centers"):
        await bench.worker.run()
    # Nothing is started after 100 seconds. The one that was under way then was finished.
    assert len(tried) == 2 and len(await bench.events()) == 1


async def test_a_cost_center_that_used_up_a_run_goes_last_in_the_next(bench: Bench) -> None:
    """The scheduler stops a run that takes too long, and then nothing after that is noted."""

    await waiting_centers(bench, 2)
    sync, tried = bench.grants.sync_cost_center_access, list[str]()

    async def hangs(actor: Any, center_id: str) -> Any:
        tried.append(center_id)
        if center_id == "center-00":
            await asyncio.Event().wait()
        return await sync(actor, center_id)

    bench.grants.sync_cost_center_access = hangs  # type: ignore[method-assign]
    for _ in range(2):
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.5):
                await bench.worker.run()
    assert tried == ["center-00", "center-01", "center-00"]


async def test_a_sync_is_never_cut_short_by_the_worker(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It holds a publication's lock, which never expires. Cut short, it could leave it behind."""

    await waiting_centers(bench, 1)
    monkeypatch.setattr(adoption_worker, "GRANTS_WITHIN_SECONDS", 0.05)
    sync = bench.grants.sync_cost_center_access

    async def slow(*args: Any) -> Any:
        await asyncio.sleep(0.2)
        return await sync(*args)

    bench.grants.sync_cost_center_access = slow  # type: ignore[method-assign]
    await bench.worker.run()
    assert [item.access_synced for item in await bench.adds()] == [True]


async def test_the_list_of_what_waits_starts_with_the_oldest(bench: Bench) -> None:
    for start in range(0, 520, 40):
        await bench.store.record(
            [_add(n, status="added", access_synced=False) for n in range(start, start + 40)],
            audit(),
        )
    found = await bench.store.list_unfinished(TENANT)
    assert len(found) == 500 and [item.id for item in found[:2]] == ["add-000", "add-001"]


async def test_turning_it_off_while_grants_are_made_holds_nothing_new(bench: Bench) -> None:
    add = await automatic(bench)
    sync = await without_a_grant(bench, add)
    await bench.publish(2)
    await bench.classify("small")

    async def turned_off(*args: Any) -> Any:
        await bench.switch(False, automatic_access_allowed=True)
        return await sync(*args)

    bench.grants.sync_cost_center_access = turned_off  # type: ignore[method-assign]
    await bench.worker.run()
    assert (await bench.review.get(ACTOR, add.id)).access_synced is True
    assert len(await bench.events()) == 1


async def test_a_cost_center_that_is_gone_needs_no_grant(bench: Bench) -> None:
    await bench.store.record(
        [_add(1, status="added", access="automatic", access_synced=False, cost_center_id="gone")],
        audit(),
    )
    await bench.worker.run()
    [add] = await bench.adds()
    assert add.access_synced is None
    assert await bench.store.list_unfinished(TENANT) == []


async def test_the_worker_and_the_approval_can_both_finish_the_grant(bench: Bench) -> None:
    add = await automatic(bench)
    sync = bench.grants.sync_cost_center_access
    inside = False

    async def both(actor: Any, center_id: str) -> Any:
        nonlocal inside
        if not inside:
            inside = True
            await bench.worker.run()
        return await sync(actor, center_id)

    bench.grants.sync_cost_center_access = both  # type: ignore[method-assign]
    assert (await approve(bench, add)).access_synced is True
    assert len(await grants(bench)) == 1
    assert [item["action"] for item in bench.audits()].count("modelAdoption.accessFinished") == 1


async def test_the_worker_can_finish_first_while_the_approval_is_saving(bench: Bench) -> None:
    add = await automatic(bench)
    record, first = bench.store.record, True

    async def late(*args: Any) -> None:
        nonlocal first
        if first:
            first = False
            await bench.worker.run()
        await record(*args)

    bench.store.record = late  # type: ignore[method-assign]
    finish, answers = bench.review.finish_access, list[Any]()

    async def seen(*args: Any) -> bool:
        try:
            answers.append(await finish(*args))
        except ConflictError as error:
            answers.append(error)
            raise
        return cast(bool, answers[-1])

    bench.review.finish_access = seen  # type: ignore[method-assign]
    assert (await approve(bench, add)).access_synced is True
    # Neither of them reports a failure for what the other has done.
    assert answers == [True, True]
    assert [item["action"] for item in bench.audits()].count("modelAdoption.accessFinished") == 1


# -- the notice ----------------------------------------------------------------------------------


@pytest.mark.parametrize("access", ["automatic", "requestOnly", None])
async def test_the_notice_says_what_was_added_and_what_is_left(
    bench: Bench, access: str | None
) -> None:
    if access == "automatic":
        add = await automatic(bench)
    else:
        add = await held_in(bench, CENTER if access else GENERAL, access=access)
    await approve(bench, add)
    [notice] = [
        item
        for item in bench.notices()
        if item["eventType"] == "grant.created" and item["origin"] == "modelAdoption"
    ]
    subject = {name: item for name, item in notice["subject"].items() if item is not None}
    assert set(subject) == {"resource", "costCenterId", "integration"}
    assert notice["audience"]["includeAdministrators"] is True
    event = NotificationEvent.model_validate(
        {name: item for name, item in notice.items() if not name.startswith("_")}
    )
    assert notification_title(event) == "MOSAIC: Model 001 was added to a cost center"
    page = f"/cost-centers/{add.cost_center_id}?tab=newModels"
    delivery = cast(NotificationDelivery, SimpleNamespace(persona="admin"))
    assert _subject_path(event, "admin") == _notification_path(delivery, event) == page
    summary = notification_summary(event)
    assert summary.startswith(f"Model 001 was added to {add.cost_center_name}")
    assert ("apply are still required" in summary) == (access == "automatic")


# -- the routes ----------------------------------------------------------------------------------


def test_the_route_needs_what_the_person_saw_and_answers_with_the_reason() -> None:
    with client("Admin", "User") as admin:
        store = cast(Any, admin.app).state.model_adoption_repository
        asyncio.run(store.record([_add(1)], audit()))
        path = f"{ROUTES}/adoptions/add-001/approve"
        assert admin.post(path, json={}).status_code == 422
        off = admin.post(path, json={"expectedDigest": "digest"})
        assert off.status_code == 409 and off.json()["details"]["reason"] == "off"
        ok(admin.put(f"{ROUTES}/settings", json={
            "expectedRevision": 0, "bounds": {}, "enabled": True,
        }))
        gone = admin.post(path, json={"expectedDigest": "digest"})
        assert gone.status_code == 409 and gone.json()["details"]["reason"] == "superseded"
        assert ok(admin.get(f"{ROUTES}/adoptions/add-001"))["status"] == "superseded"
