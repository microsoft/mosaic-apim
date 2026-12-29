"""What the retire page says about a run that still holds its publication's lock (ADR 0053).

A run gives up the lock as its last act. If its process died before that, the lock refuses every
change until an operator recovers the run, whatever the publication shows. So the page has to show
the run as unfinished and offer nothing. Every gateway, service and person here is fictional.
"""

import asyncio
from datetime import datetime
from typing import Any

import mosaic_api.services.gateways as gateways_module
import pytest
from mosaic_api.domain import (
    PublishRun,
    PublishRunStatus,
    SelfHostedRetirement,
    SelfHostedRetirementPublication,
    utc_now,
)
from mosaic_api.errors import ConflictError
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
from test_self_hosted_gone import Clock, count_call, refused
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


async def lock_holder(local: Local) -> str | None:
    holder: str | None = await local.service._repository.get_publication_lock(
        local.actor.tenant_id, local.publication_id
    )
    return holder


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
async def test_a_publication_that_still_lets_somebody_in_says_so_while_its_attached(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, deleted: bool
) -> None:
    """Once API Management lost the link, the report is accepted and allows the recovery."""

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
        return
    apim_of(local).delete_self_hosted("plant-edge")
    await assert_unfinished(local, run, "running")
    await report_gone(local)
    clock.advance(hours=25)
    shown, _ = await assert_unfinished(local, run, "running")
    assert shown.ready_at is None
    with pytest.raises(ConflictError, match=LOCKED):
        await local.unpublish()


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
