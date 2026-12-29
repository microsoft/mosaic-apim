"""What the retire page says while something holds a publication's lock (ADR 0053).

A run gives up the lock as its last act. If its process died before that, the lock refuses every
change until an operator recovers the run, whatever the publication shows. So the page has to show
the run as unfinished and offer nothing. Beside "unpublishing" it also says that the wait is over,
or that a proof run shows the gateway refuses everyone, so that's only sent while it's so.

A lock can also be held without a run: by a save or a plan for a moment, or by an apply or an
unpublish that died before its run was saved. Nothing is offered then either. Every gateway,
service and person here is fictional.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any

import mosaic_api.services.gateways as gateways_module
import pytest
from mosaic_api.domain import (
    PublishRun,
    PublishRunStatus,
    SelfHostedGoneCreate,
    SelfHostedRetirement,
    SelfHostedRetirementPublication,
    new_id,
    utc_now,
)
from mosaic_api.errors import ConflictError, UpstreamAuthorizationError, ValidationError
from mosaic_api.services.model_access import publication_lock
from mosaic_api.services.self_hosted import serves_callers
from test_self_hosted_fence import (
    Local,
    LocalMcp,
    LocalModel,
    clock,
    dies,
    edge,
    local,
    mcp,
    unrecorded,
)
from test_self_hosted_gone import STATEMENT, Clock, count_call, refused
from test_self_hosted_mcp_publishing import verified as mcp_verified
from test_self_hosted_unended_run import (
    DAY,
    apim_of,
    dies_before_its_end,
    gateway,
    report_gone,
    retirement,
    stored,
)

__all__ = ["clock", "edge", "local", "mcp"]
LOCKED = "Interrupted runs require explicit recovery"


async def fails(*_args: object, **_kwargs: object) -> None:
    raise ConflictError("The removal failed.")


async def killed_unpublish(
    local: Local, monkeypatch: pytest.MonkeyPatch, *, at: str, removal: Any = None
) -> PublishRun:
    """Start an unpublish whose process is killed at the named step. It still holds the lock."""

    with monkeypatch.context() as patched:
        patched.setattr(local.service, "_interrupted", unrecorded)
        if removal is not None:
            patched.setattr(local.service, "_remove", removal)
        patched.setattr(local.service, at, dies)
        run = await local.unpublish()
    assert await lock_holder(local) == run.id
    return run


# Where an unpublish's process can die. Each leaves the lock with the run.
WHERE: dict[str, dict[str, Any]] = {
    "beforeItsResult": {"at": "_remove"},
    "beforeItsEnd": {"at": "_finish_run", "removal": fails},
    "beforeTheLock": {"at": "_release_run", "removal": fails},
    "afterRemovingEverything": {"at": "_release_run"},
}


async def lock_holder(local: Local) -> str | None:
    holder: str | None = await local.service._repository.get_publication_lock(
        local.actor.tenant_id, local.publication_id
    )
    return holder


async def withdraw(local: Local) -> None:
    await local.gateways.withdraw_self_hosted_gone(local.actor, *local.where)


async def called(local: Local, at: datetime) -> None:
    """Count a call to the publication, however long ago it was made."""

    rollups = local.edge.rollups if isinstance(local, LocalModel) else local.mcp.rollups
    await count_call(rollups, await gateway(local), (await stored(local)).api_name, at)


async def add_second(local: Local) -> str:
    """Publish something else on the same gateway that nobody may call yet."""

    if isinstance(local, LocalModel):
        second = await local.edge.add_second_publication()
        await local.edge.apply_closed(second)
        return second.id
    assert isinstance(local, LocalMcp)
    harness = local.mcp.harness
    harness.endpoint_id = await harness.add_endpoint("second-mcp")
    return await local.mcp.publish()


async def unpublish(local: Local, publication_id: str) -> PublishRun:
    if isinstance(local, LocalModel):
        return await local.edge.unpublish(publication_id)
    assert isinstance(local, LocalMcp)
    return await local.mcp.unpublish(publication_id)


async def assert_unfinished(
    local: Local, run: PublishRun, state: str
) -> tuple[SelfHostedRetirement, SelfHostedRetirementPublication]:
    """The row says that the run hasn't finished and since when, and offers nothing."""

    shown, row = await retirement(local)
    assert (row.state, row.run_started_at) == (state, run.started_at)
    assert not row.can_unpublish and not row.can_remove and not row.record_only
    assert row.blocked_reason is None and row.blocked_message is None
    return shown, row


@pytest.mark.parametrize("gone", [False, True], ids=["proven", "reported"])
async def test_an_unpublish_that_removed_everything_is_unfinished_until_its_recovered(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, gone: bool
) -> None:
    """It saved its success, and nothing is left in API Management. The lock keeps the record."""

    await local.publish()
    clock.advance(minutes=1)
    await local.record(await local.measure())
    run = await killed_unpublish(local, monkeypatch, at="_finish_run")
    assert (await stored(local)).resources == [] and run.completed_at is None
    shown, _ = await assert_unfinished(local, run, "unpublishing")
    assert shown.gateway_in_apim, "a report needs to know whether the gateway is still there"
    with pytest.raises(ConflictError, match=LOCKED):
        await local.service.delete(local.actor, local.publication_id)

    clock.advance(minutes=20)
    if gone:
        await report_gone(local)
        shown, _ = await assert_unfinished(local, run, "unpublishing")
        assert shown.ready_at is None and shown.voided is None
    else:
        await local.record(await local.measure())
    await local.recover(run.id)
    _, row = await retirement(local)
    assert (row.state, row.run_started_at, row.record_only) == ("notPublished", None, True)
    assert row.can_remove
    await local.service.delete(local.actor, local.publication_id)


async def test_what_that_unpublish_left_doesnt_move_the_time_of_the_gateways_others(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing of it is left to wait for, so the others' time stays as it is and is still shown."""

    await local.publish()
    clock.advance(minutes=1)
    await local.record(await local.measure())
    first = local.publication_id
    clock.advance(minutes=1)
    second = await add_second(local)
    local.publication_id = first
    clock.advance(minutes=1)
    run = await killed_unpublish(local, monkeypatch, at="_finish_run")
    closed_at = (await local.service.get_publication(local.actor, second)).last_applied_at
    await report_gone(local)
    clock.advance(hours=2)
    shown, _ = await assert_unfinished(local, run, "unpublishing")
    assert shown.ready_at == closed_at + DAY
    rows = {row.publication_id: row for row in shown.publications}
    assert (rows[second].since, rows[second].blocked_reason) == (closed_at, "goneWaiting")

    clock.advance(hours=22)
    rows = {row.publication_id: row for row in (await retirement(local))[0].publications}
    assert rows[second].can_unpublish
    if isinstance(local, LocalMcp):
        # Its MCP servers share one more lock, which the dead run holds as well.
        with pytest.raises(ConflictError, match="shared metadata write lock"):
            await unpublish(local, second)
        await local.recover(run.id)
    done = await unpublish(local, second)
    assert done.status == PublishRunStatus.SUCCEEDED, done.errors


async def test_the_page_loads_when_azure_cant_say_whether_the_gateway_is_there(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only MOSAIC's own record is left, as before the run died. Not knowing isn't "it's gone"."""

    await local.publish()
    clock.advance(minutes=1)
    await local.record(await local.measure())
    run = await killed_unpublish(local, monkeypatch, at="_finish_run")
    clock.advance(minutes=20)
    apim = apim_of(local)
    apim.fail_always("gateways/plant-edge", 403)
    shown, _ = await assert_unfinished(local, run, "unpublishing")
    assert shown.gateway_in_apim is None and shown.ready_at is None

    with pytest.raises(UpstreamAuthorizationError):
        await report_gone(local)
    apim.persistent_failures.clear()
    unasked = SelfHostedGoneCreate.model_validate(STATEMENT | {"no_instance_in_portal": False})
    with pytest.raises(ValidationError, match="API Management still has this gateway"):
        await local.gateways.mark_self_hosted_gone(local.actor, *local.where, unasked)
    assert (await gateway(local)).gone is None


async def test_what_still_waits_on_the_gateway_needs_azures_answer_as_before(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await local.publish()
    clock.advance(minutes=1)
    await local.record(await local.measure())
    first = local.publication_id
    await add_second(local)
    local.publication_id = first
    await killed_unpublish(local, monkeypatch, at="_finish_run")
    apim_of(local).fail_always("gateways/plant-edge", 403)
    with pytest.raises(UpstreamAuthorizationError):
        await retirement(local)


@pytest.mark.parametrize("died", ["beforeItsResult", "beforeItsEnd", "beforeTheLock"])
async def test_a_call_counted_late_is_still_shown_while_an_unpublish_holds_the_lock(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, died: str
) -> None:
    """It was made before the report, so that stands. It still blocks the unpublish."""

    await local.publish()
    closed_at = (await stored(local)).last_applied_at
    clock.advance(minutes=10)
    call_at = utc_now()
    clock.advance(minutes=1)
    await report_gone(local)
    clock.advance(hours=25)
    run = await killed_unpublish(local, monkeypatch, **WHERE[died])
    await assert_unfinished(local, run, "unpublishing")

    await called(local, call_at)
    shown, row = await retirement(local)
    assert shown.gone and shown.voided is None
    assert (row.state, row.since, row.answered_at) == ("answered", closed_at, call_at)
    assert row.run_started_at == run.started_at
    assert not row.can_unpublish and not row.can_remove
    assert row.blocked_reason == "goneAnswered" and "still running" in (row.blocked_message or "")

    await local.recover(run.id)
    _, row = await retirement(local)
    assert (row.state, row.run_started_at) == ("answered", None)
    details = await refused(local.unpublish, "still running", "goneAnswered")
    assert datetime.fromisoformat(details["at"]) == call_at


async def test_such_a_call_on_a_deleted_gateway_never_says_that_the_wait_is_over(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody can close it again, so its wait then counts from the report and isn't over."""

    await local.publish()
    clock.advance(minutes=10)
    call_at = utc_now()
    clock.advance(hours=48)
    reported = await report_gone(local)
    clock.advance(hours=1)
    run = await killed_unpublish(local, monkeypatch, **WHERE["beforeItsEnd"])
    apim_of(local).delete_self_hosted("plant-edge")
    await called(local, call_at)
    shown, row = await assert_unfinished(local, run, "running")
    assert row.since is None and shown.ready_at is None
    await local.recover(run.id)
    shown, row = await retirement(local)
    assert row.state == "notAttached" and row.blocked_reason == "goneWaiting"
    assert reported.gone and shown.ready_at == reported.gone.declared_at + DAY


@pytest.mark.parametrize("died", [
    "beforeItsResult", "beforeItsEnd", "beforeTheLock", "afterRemovingEverything",
])
async def test_after_a_withdrawal_no_proof_run_is_claimed_for_a_dead_unpublish(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, died: str
) -> None:
    """Only the report had allowed it. Beside "unpublishing" the page would say a proof run did."""

    await local.publish()
    clock.advance(minutes=1)
    await report_gone(local)
    clock.advance(hours=25)
    run = await killed_unpublish(local, monkeypatch, **WHERE[died])
    await assert_unfinished(local, run, "unpublishing")
    await withdraw(local)
    assert not local.records, "no proof run was ever recorded"
    shown, row = await assert_unfinished(local, run, "running")
    assert row.since is None and shown.ready_at is None

    clock.advance(minutes=1)
    await report_gone(local)
    clock.advance(hours=48)
    # A new report doesn't take over the wait. Only what's gone from API Management has none left.
    gone = died == "afterRemovingEverything"
    shown, row = await assert_unfinished(local, run, "unpublishing" if gone else "running")
    assert row.since is None and shown.ready_at is None
    recovered = await local.recover(run.id)
    shown, row = await retirement(local)
    if gone:
        assert row.state == "notPublished" and row.can_remove
    else:
        assert row.state == "recovered" and row.since == recovered.completed_at


@pytest.mark.parametrize("saved", ["failure", "nothing"])
async def test_an_unpublish_the_report_allowed_isnt_offered_again_until_its_recovered(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, saved: str
) -> None:
    """Also when nobody noticed that it died. Recovering it keeps the wait it already passed."""

    await local.publish()
    closed_at = (await stored(local)).last_applied_at
    clock.advance(minutes=1)
    await report_gone(local)
    clock.advance(hours=25)
    before, row = await retirement(local)
    assert row.can_unpublish and row.since == closed_at
    if saved == "failure":
        run = await killed_unpublish(local, monkeypatch, at="_finish_run", removal=fails)
    else:
        run = await killed_unpublish(local, monkeypatch, at="_remove")
    assert (await stored(local)).access_state == ("failed" if saved == "failure" else "applying")
    assert run.status == PublishRunStatus.RUNNING and run.completed_at is None

    shown, row = await assert_unfinished(local, run, "unpublishing")
    if saved == "failure":
        assert row.since == closed_at and shown.ready_at == before.ready_at, "no time moves"
    with pytest.raises(ConflictError, match=LOCKED):
        await local.unpublish()

    assert (await local.recover(run.id)).fence_basis == run.fence_basis
    shown, row = await retirement(local)
    assert (row.state, row.since, row.run_started_at) == ("closed", closed_at, None)
    assert row.can_unpublish and shown.ready_at == before.ready_at
    done = await local.unpublish()
    assert done.status == PublishRunStatus.SUCCEEDED, done.errors


@pytest.mark.parametrize("kind", ["apply", "failedUnpublish", "unpublish"])
async def test_a_run_that_ended_but_kept_the_lock_is_unfinished(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Recovering it starts the wait again, so there's no time to show before that."""

    await local.publish()
    clock.advance(minutes=1)
    if kind == "apply":
        with monkeypatch.context() as patched:
            patched.setattr(local.service, "_interrupted", unrecorded)
            patched.setattr(local.service, "_release_run", dies)
            run_id = await local.apply()
            await local.service.wait_for_idle()
        run = await local.run(run_id)
    else:
        await local.record(await local.measure())
        run = await killed_unpublish(
            local, monkeypatch, at="_release_run",
            removal=fails if kind == "failedUnpublish" else None,
        )
    assert run.completed_at and await lock_holder(local) == run.id
    state = "running" if kind == "apply" else "unpublishing"
    clock.advance(hours=2)
    shown, row = await assert_unfinished(local, run, state)
    assert row.since is None and shown.ready_at is None
    await report_gone(local)
    clock.advance(hours=48)
    if kind == "failedUnpublish":
        state = "running"  # A proof run allowed it, not this report, so its wait hasn't started.
    shown, row = await assert_unfinished(local, run, state)
    assert row.since is None and shown.ready_at is None
    with pytest.raises(ConflictError, match=LOCKED):
        if kind == "unpublish":
            await local.service.delete(local.actor, local.publication_id)
        else:
            await local.unpublish()

    recovered = await local.recover(run.id)
    shown, row = await retirement(local)
    assert row.run_started_at is None
    if kind == "unpublish":
        assert row.state == "notPublished" and row.can_remove
    else:
        assert row.state == "recovered" and row.since == recovered.completed_at
        assert recovered.completed_at and shown.ready_at == recovered.completed_at + DAY


async def test_a_recovery_that_kept_the_lock_is_unfinished_and_has_no_time_yet(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It recorded the run's end. Recovering once more records a later one."""

    await local.publish()
    clock.advance(minutes=1)
    run = await dies_before_its_end(local, monkeypatch)
    await report_gone(local)
    clock.advance(minutes=1)
    with monkeypatch.context() as patched:
        patched.setattr(local.service, "_release_run", dies)
        with pytest.raises(asyncio.CancelledError):
            await local.recover(run.id)
    assert (await local.run(run.id)).completed_at and await lock_holder(local) == run.id
    clock.advance(hours=48)
    shown, row = await assert_unfinished(local, run, "running")
    assert row.since is None and shown.ready_at is None
    recovered = await local.recover(run.id)
    shown, row = await retirement(local)
    assert row.state == "recovered" and row.since == recovered.completed_at
    assert recovered.completed_at and shown.ready_at == recovered.completed_at + DAY


async def test_a_run_that_died_before_its_publication_named_it_is_unfinished(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run is saved before the publication points at it. The lock names it all along."""

    await local.publish()
    await report_gone(local)
    clock.advance(hours=25)
    _, row = await retirement(local)
    assert row.can_unpublish
    publication = await stored(local)
    last = await local.run(publication.last_run_id)
    lost = last.model_copy(update={
        "id": "publishrun_lost", "status": PublishRunStatus.RUNNING, "completed_at": None,
        "started_at": utc_now(), "steps": [],
    })
    repository = local.service._repository
    await repository.acquire_publication_lock(
        local.actor.tenant_id, local.publication_id, lost.id
    )
    await repository.save_publish_run(lost)
    await assert_unfinished(local, lost, "running")
    with pytest.raises(ConflictError, match=LOCKED):
        await local.unpublish()
    await local.recover(lost.id)
    _, row = await retirement(local)
    assert row.state == "recovered" and row.blocked_reason == "goneWaiting"


@pytest.mark.parametrize("deleted", [False, True], ids=["inApim", "deletedFromApim"])
async def test_a_publication_that_still_lets_somebody_in_keeps_saying_so(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, deleted: bool
) -> None:
    """It was never closed, which matters more than its run to whoever reports the gateway.

    Once the report is accepted, what's in the way is the lock, in the words that refuse a change.
    """

    await local.publish()
    await local.let_somebody_in()
    if isinstance(local, LocalMcp):
        local.service._self_hosted_evidence = mcp_verified
    run = await dies_before_its_end(local, monkeypatch)
    if isinstance(local, LocalMcp):
        local.mcp.use_recorded_evidence()
    assert serves_callers((await stored(local)).applied_access)
    if not deleted:
        _, row = await retirement(local)
        assert row.state == "enabled" and row.callers and not row.can_unpublish
        assert row.run_started_at == run.started_at
        return
    apim_of(local).delete_self_hosted("plant-edge")
    for _ in ("before the report", "after it"):
        shown, row = await retirement(local)
        assert row.state == "notAttached" and row.callers
        assert row.run_started_at == run.started_at
        assert not row.can_unpublish and not row.can_remove
        assert row.since is None and shown.ready_at is None, "recovery starts its wait again"
        with pytest.raises(ConflictError, match=LOCKED) as error:
            await local.unpublish()
        assert (row.blocked_reason, row.blocked_message) == (None, error.value.message)
        if not shown.gone:
            await report_gone(local)
            clock.advance(hours=25)
    recovered = await local.recover(run.id)
    shown, row = await retirement(local)
    assert row.state == "recovered" and row.since == recovered.completed_at


@pytest.mark.parametrize("ends", ["during", "later"])
@pytest.mark.parametrize("call", ["before", "after", "none"])
async def test_a_report_made_while_a_run_ends_allows_nothing_it_wouldnt_a_moment_later(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, call: str, ends: str
) -> None:
    """The report isn't compared with a run's end, so a run can end while it's being made.

    It isn't refused then, but it's worth no more than one made after the run: a call that was
    counted since the publication was closed still stops every unpublish, and without one the whole
    day still counts from when it was closed.
    """

    await local.publish()
    clock.advance(minutes=1)
    run_id, go_on = await local.stop_before_its_end(monkeypatch, "applied")
    closed_at = (await stored(local)).last_applied_at
    rollups = local.edge.rollups if isinstance(local, LocalModel) else local.mcp.rollups

    async def answers_a_call() -> None:
        clock.advance(minutes=1)
        api = (await stored(local)).api_name
        await count_call(rollups, await gateway(local), api, utc_now())
        clock.advance(minutes=1)

    if call == "before":
        await answers_a_call()
    if ends == "during":
        reviewed = gateways_module.review_gone

        async def then_the_run_ends(*args: Any, **kwargs: Any) -> Any:
            review = await reviewed(*args, **kwargs)
            assert (await go_on(False)).completed_at
            return review

        with monkeypatch.context() as patched:
            patched.setattr(gateways_module, "review_gone", then_the_run_ends)
            reported = await report_gone(local)
    else:
        reported = await report_gone(local)
        assert (await go_on(False)).completed_at
    assert reported.gone and await lock_holder(local) is None
    assert (await local.run(run_id)).status == PublishRunStatus.SUCCEEDED
    if call == "after":
        await answers_a_call()

    shown, row = await retirement(local)
    assert not row.can_unpublish and not row.can_remove
    if call == "none":
        assert row.state == "closed" and shown.voided is None
        assert row.since == closed_at and shown.ready_at == closed_at + DAY
        details = await refused(local.unpublish, "until .* UTC", "goneWaiting")
        assert datetime.fromisoformat(details["readyAt"]) == closed_at + DAY
        clock.advance(hours=24)
        done = await local.unpublish()
        assert done.status == PublishRunStatus.SUCCEEDED, done.errors
        return
    reason = "goneAnswered" if call == "before" else "goneReportVoided"
    assert row.state == "answered" and row.blocked_reason == reason
    assert (shown.voided is None) is (call == "before")
    clock.advance(hours=48)
    written = list(apim_of(local).writes)
    await refused(local.unpublish, "still running", reason)
    assert apim_of(local).writes == written


async def test_a_live_run_is_unfinished_only_until_it_gives_up_the_lock(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await local.publish()
    clock.advance(minutes=1)
    reached, release, release_run = asyncio.Event(), asyncio.Event(), local.service._release_run

    async def held(*args: Any, **kwargs: Any) -> None:
        reached.set()
        await release.wait()
        await release_run(*args, **kwargs)

    monkeypatch.setattr(local.service, "_release_run", held)
    run_id = await local.apply()
    await asyncio.wait_for(reached.wait(), timeout=10)
    await assert_unfinished(local, await local.run(run_id), "running")
    release.set()
    await local.service.wait_for_idle()
    shown, row = await retirement(local)
    assert row.state == "closed" and row.since and shown.ready_at == row.since + DAY


@asynccontextmanager
async def no_run(local: Local, clock: Clock, taken_for: str) -> AsyncIterator[datetime]:
    """Hold the lock without a run for twenty minutes, then let go of it the way MOSAIC does.

    A save lets go by itself. An apply or an unpublish that died first needs an operator.
    """

    taken_at, tenant = utc_now(), local.actor.tenant_id
    repository = local.service._repository
    if taken_for == "aSave":
        async with publication_lock(repository, tenant, local.publication_id):
            clock.advance(minutes=20)
            yield taken_at
        return
    owner = new_id("publishrun")
    await repository.acquire_publication_lock(tenant, local.publication_id, owner)
    clock.advance(minutes=20)
    yield taken_at
    await local.recover(owner)


def assert_held(row: SelfHostedRetirementPublication, taken_at: datetime) -> None:
    """The row says since when something holds its lock, and offers nothing."""

    assert row.run_started_at is not None
    assert taken_at <= row.run_started_at < taken_at + timedelta(minutes=1)
    assert not row.can_unpublish and not row.can_remove


@pytest.mark.parametrize("taken_for", ["aSave", "aRunNeverSaved"])
@pytest.mark.parametrize("gone", [False, True], ids=["proven", "reported"])
async def test_nothing_is_offered_while_the_lock_is_held_without_a_run(
    local: Local, clock: Clock, gone: bool, taken_for: str
) -> None:
    """Letting go of such a lock starts no wait again, so no time moves."""

    await local.publish()
    clock.advance(minutes=1)
    if gone:
        await report_gone(local)
        clock.advance(hours=25)
    else:
        await local.record(await local.measure())
    before = await retirement(local)
    assert before[1].can_unpublish and before[1].since and before[0].ready_at
    clock.advance(minutes=1)
    async with no_run(local, clock, taken_for) as taken_at:
        shown, row = await retirement(local)
        assert_held(row, taken_at)
        assert row.state == "running" and not row.record_only
        assert row.blocked_reason is None and row.blocked_message is None
        assert (row.since, shown.ready_at) == (before[1].since, before[0].ready_at)
        with pytest.raises(ConflictError, match=LOCKED):
            await local.unpublish()
    assert await retirement(local) == before
    done = await local.unpublish()
    assert done.status == PublishRunStatus.SUCCEEDED, done.errors


@pytest.mark.parametrize("taken_for", ["aSave", "aRunNeverSaved"])
async def test_a_record_isnt_offered_for_removal_while_its_lock_is_held(
    local: Local, clock: Clock, taken_for: str
) -> None:
    await local.publish()
    clock.advance(minutes=1)
    await local.record(await local.measure())
    assert (await local.unpublish()).status == PublishRunStatus.SUCCEEDED
    before = await retirement(local)
    assert before[1].record_only and before[1].can_remove
    async with no_run(local, clock, taken_for) as taken_at:
        _, row = await retirement(local)
        assert_held(row, taken_at)
        assert row.state == "running" and not row.record_only
        with pytest.raises(ConflictError, match=LOCKED):
            await local.service.delete(local.actor, local.publication_id)
    assert await retirement(local) == before
    await local.service.delete(local.actor, local.publication_id)


@pytest.mark.parametrize("taken_for", ["aSave", "aRunNeverSaved"])
@pytest.mark.parametrize("state", ["enabled", "notAttached", "interrupted", "answered"])
async def test_what_matters_more_than_a_lock_without_a_run_is_still_shown(
    local: Local, clock: Clock, state: str, taken_for: str
) -> None:
    await local.publish()
    clock.advance(minutes=1)
    if state in {"enabled", "notAttached"}:
        await local.let_somebody_in()
        if isinstance(local, LocalMcp):
            local.service._self_hosted_evidence = mcp_verified
        await local.apply()
        await local.service.wait_for_idle()
        if isinstance(local, LocalMcp):
            local.mcp.use_recorded_evidence()
    if state == "notAttached":
        apim_of(local).delete_self_hosted("plant-edge")
        await report_gone(local)
        clock.advance(hours=25)
    if state == "interrupted":
        await getattr(local.service._repository, record_state(local))(
            (await stored(local)).model_copy(update={"access_state": "unknown"})
        )
    if state == "answered":
        await called(local, utc_now())
        clock.advance(minutes=1)
    before = await retirement(local)
    assert before[1].state == state and before[1].run_started_at is None
    assert before[1].can_unpublish is (state == "notAttached")
    async with no_run(local, clock, taken_for) as taken_at:
        shown, row = await retirement(local)
        assert_held(row, taken_at)
        assert (row.state, row.callers) == (state, before[1].callers)
        assert row.record_only is before[1].record_only
        assert (row.since, row.answered_at) == (before[1].since, before[1].answered_at)
        assert shown.ready_at == before[0].ready_at
        if state == "notAttached":
            assert LOCKED in (row.blocked_message or "") and row.blocked_reason is None
        else:
            assert row.blocked_reason == before[1].blocked_reason
    assert await retirement(local) == before


def record_state(local: Local) -> str:
    kind = "publication" if isinstance(local, LocalModel) else "mcp_publication"
    return f"record_{kind}_state"


async def interrupted_by_halves(
    local: Local, monkeypatch: pytest.MonkeyPatch, kind: str, lost: str
) -> PublishRun:
    """Run a change that MOSAIC saves as interrupted while it can't update the publication."""

    repository, name = local.service._repository, record_state(local)
    save, going = getattr(repository, name), []

    async def refuses(record: Any) -> Any:
        if record.access_state == "applying":
            going.append(record.id)
        elif record.access_state == "unknown" or (lost == "itsResult" and going):
            raise ConflictError("The database didn't answer.")
        return await save(record)

    with monkeypatch.context() as patched:
        patched.setattr(repository, name, refuses)
        if lost == "itsEnd":
            patched.setattr(local.service, "_finish_run", fails)
        with pytest.raises(ConflictError, match=r"database didn't answer|removal failed"):
            if kind == "apply":
                await local.apply()
                await local.service.wait_for_idle()
            else:
                await local.unpublish()
    holder = await lock_holder(local)
    assert holder
    run = await local.run(holder)
    assert run.status == PublishRunStatus.INTERRUPTED and run.completed_at is None
    left = (await stored(local)).access_state
    assert left == "applying" if lost == "itsResult" else left not in {"applying", "unknown"}
    return run


@pytest.mark.parametrize("lost", ["itsResult", "itsEnd"])
@pytest.mark.parametrize("kind", ["apply", "unpublish"])
async def test_a_run_saved_as_interrupted_is_cut_off_whatever_its_publication_says(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, kind: str, lost: str
) -> None:
    """The run is saved first. MOSAIC knows then, so nobody has to wait to be told."""

    await local.publish()
    clock.advance(minutes=1)
    if kind == "unpublish":
        await local.record(await local.measure())
    run = await interrupted_by_halves(local, monkeypatch, kind, lost)
    shown, row = await assert_unfinished(local, run, "interrupted")
    assert row.since is None and row.answered_at is None and shown.ready_at is None
    clock.advance(minutes=1)
    await report_gone(local)
    clock.advance(hours=48)
    shown, row = await assert_unfinished(local, run, "interrupted")
    assert row.since is None and row.answered_at is None and shown.ready_at is None
    with pytest.raises(ConflictError, match=LOCKED):
        await local.unpublish()

    recovered = await local.recover(run.id)
    assert recovered.status == PublishRunStatus.INTERRUPTED and recovered.completed_at
    shown, row = await retirement(local)
    assert row.run_started_at is None
    if kind == "unpublish":
        assert row.state == "notPublished" and row.can_remove, "it had removed everything"
    else:
        assert row.state == "recovered" and row.since == recovered.completed_at
        assert shown.ready_at == recovered.completed_at + DAY
