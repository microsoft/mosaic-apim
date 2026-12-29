"""A run that saved its result but never its own end, on a gateway that's gone (ADR 0053).

Its process died in between, so the publication shows a result while the run still holds the lock.
Nothing says when it stopped writing. Until an operator recovers it, it counts as unfinished, and
the quiet day starts when that recovery ends. Every gateway, service and person is fictional.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from mosaic_api.domain import (
    BindingSource,
    PublicationStatus,
    PublishRun,
    PublishRunStatus,
    SelfHostedGateway,
    SelfHostedGoneCreate,
    SelfHostedRetirement,
    SelfHostedRetirementPublication,
    utc_now,
)
from mosaic_api.errors import ConflictError
from mosaic_api.services.self_hosted import refuses_every_call, serves_callers
from test_governed_lifecycle import USER
from test_self_hosted_fence import Local, LocalMcp, LocalModel, clock, edge, local, mcp
from test_self_hosted_gone import (
    STATEMENT,
    Clock,
    Edge,
    count_call,
    refused,
    written_policies,
)
from test_self_hosted_mcp_publishing import verified as mcp_verified

__all__ = ["clock", "edge", "local", "mcp"]
DAY = timedelta(hours=24)


def apim_of(local: Local) -> Any:
    return local.edge.harness.apim if isinstance(local, LocalModel) else local.mcp.harness.apim


async def stored(local: Local) -> Any:
    return await local.service.get_publication(local.actor, local.publication_id)


async def gateway(local: Local) -> SelfHostedGateway:
    record = await local.service._repository.get_self_hosted_gateway(
        local.actor.tenant_id, local.where[1]
    )
    assert record is not None
    return record


async def report_gone(local: Local) -> SelfHostedGateway:
    return await local.gateways.mark_self_hosted_gone(
        local.actor, *local.where, SelfHostedGoneCreate.model_validate(STATEMENT)
    )


async def retirement(local: Local) -> tuple[SelfHostedRetirement, SelfHostedRetirementPublication]:
    shown = await local.gateways.self_hosted_retirement(local.actor, *local.where)
    [row] = [item for item in shown.publications if item.publication_id == local.publication_id]
    return shown, row


async def dies_before_its_end(
    local: Local, monkeypatch: pytest.MonkeyPatch, state: str = "applied"
) -> PublishRun:
    """Run an apply whose process is killed after its result is saved. It still holds the lock."""

    run_id, go_on = await local.stop_before_its_end(monkeypatch, state)
    run = await go_on(True)
    assert run.status == PublishRunStatus.RUNNING and run.completed_at is None
    assert (await stored(local)).access_state == state
    holder = await local.service._repository.get_publication_lock(
        local.actor.tenant_id, local.publication_id
    )
    assert holder == run_id
    return run


async def refused_until(action: Callable[[], Awaitable[object]], ready: datetime) -> None:
    details = await refused(action, "until .* UTC", "goneWaiting")
    assert datetime.fromisoformat(details["readyAt"]) == ready


@pytest.mark.parametrize("state", ["applied", "failed"])
async def test_the_quiet_day_starts_when_the_run_was_recovered(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """Nobody can call it, so the report is accepted. How long ago it was made doesn't count."""

    await local.publish()
    clock.advance(minutes=1)
    run = await dies_before_its_end(local, monkeypatch, state)
    clock.advance(hours=1)
    apim = apim_of(local)
    written = list(apim.writes)
    assert (await report_gone(local)).gone
    clock.advance(hours=48)
    with pytest.raises(ConflictError, match="require explicit recovery"):
        await local.unpublish()
    assert apim.writes == written

    before = len(apim.http_calls)
    recovered = await local.recover(run.id)
    calls = apim.http_calls[before:]
    assert recovered.completed_at and recovered.fence_basis
    assert recovered.fence_basis.basis == "markedGone"
    policies = written_policies(calls)
    assert policies and all(refuses_every_call(policy) for policy in policies)
    assert {call["method"] for call in calls} <= {"GET", "PUT"}, "recovery removes nothing"
    assert not serves_callers((await stored(local)).applied_access)

    ready = recovered.completed_at + DAY
    await refused_until(local.unpublish, ready)
    clock.advance(hours=23, minutes=59)
    assert utc_now() < ready
    await refused_until(local.unpublish, ready)
    clock.advance(minutes=1)
    done = await local.unpublish()
    assert done.status == PublishRunStatus.SUCCEEDED, done.errors
    assert (await stored(local)).resources == []


@pytest.mark.parametrize("deleted", [False, True], ids=["inApim", "deletedFromApim"])
async def test_the_gateways_other_publications_wait_for_that_recovery_too(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch, deleted: bool
) -> None:
    """Also when the gateway was deleted from API Management, which counts from the report."""

    model = LocalModel(edge)
    second = await edge.add_second_publication()
    await edge.apply_closed(second)
    await model.publish()
    clock.advance(minutes=1)
    run = await dies_before_its_end(model, monkeypatch)
    if deleted:
        edge.harness.apim.delete_self_hosted("plant-edge")
    clock.advance(hours=1)
    await report_gone(model)
    clock.advance(hours=48)
    written = list(edge.harness.apim.writes)
    await refused(lambda: edge.unpublish(second.id), "hasn't finished", "goneRunActive")
    assert edge.harness.apim.writes == written

    recovered = await model.recover(run.id)
    assert recovered.completed_at
    await refused_until(lambda: edge.unpublish(second.id), recovered.completed_at + DAY)
    clock.advance(hours=24)
    for publication_id in (second.id, edge.publication_id):
        done = await edge.unpublish(publication_id)
        assert done.status == PublishRunStatus.SUCCEEDED, done.errors


async def close_somebody_out(local: Local, monkeypatch: pytest.MonkeyPatch, state: str) -> str:
    """Start an apply that takes the last caller's access away, and return its run."""

    if isinstance(local, LocalModel):
        await local.edge.open_to_me()
        for grant in await local.edge.harness.grants.list_entitlements(local.actor):
            await local.edge.disable(grant)
    else:
        assert isinstance(local, LocalMcp)
        local.publication_id = await local.mcp.publish(open_to_a_person=True)
        person = await local.mcp.harness.principal("caller", USER)
        server = (await stored(local)).mcp_server_id
        await local.mcp.harness.entitlement("grant", "user", person.id, server, enabled=False)
    assert serves_callers((await stored(local)).applied_access)
    if state == "applied":
        return await local.apply()

    async def fails(*_args: object, **_kwargs: object) -> None:
        raise ConflictError("The apply failed.")

    monkeypatch.setattr(local.service, local.activation, fails)
    return await local.apply()


@pytest.mark.parametrize("state", ["applied", "failed"])
async def test_a_live_run_lets_nobody_in_after_it_saved_that_nobody_can_call(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """MOSAIC can't tell it from a dead one, so a report is accepted while it still goes on.

    That's safe only if what's left of it changes nothing about who may call. It's held as soon as
    its result is saved, then goes on to its own end.
    """

    service, apim = local.service, apim_of(local)
    reached, release, record_state = asyncio.Event(), asyncio.Event(), service._record_state

    async def saved(*args: Any, **kwargs: Any) -> None:
        await record_state(*args, **kwargs)
        if holding and kwargs["status"] != PublicationStatus.APPLYING:
            reached.set()
            await release.wait()

    holding = False
    monkeypatch.setattr(service, "_record_state", saved)
    apply = local.apply

    async def held_apply() -> str:
        nonlocal holding
        holding = True
        return await apply()

    monkeypatch.setattr(local, "apply", held_apply)
    run_id = await close_somebody_out(local, monkeypatch, state)
    await asyncio.wait_for(reached.wait(), timeout=10)
    publication = await stored(local)
    assert publication.access_state == state and publication.last_run_id == run_id
    assert not serves_callers(publication.applied_access)

    clock.advance(minutes=1)
    written = list(apim.writes)
    await report_gone(local)
    clock.advance(hours=48)
    _, row = await retirement(local)
    assert row.state == "running" and not row.can_unpublish and not row.can_remove
    with pytest.raises(ConflictError, match="already running"):
        await local.unpublish()
    with pytest.raises(ConflictError, match="active writer"):
        await local.recover(run_id)

    release.set()
    await service.wait_for_idle()
    run = await local.run(run_id)
    assert run.completed_at and run.status == (
        PublishRunStatus.SUCCEEDED if state == "applied" else PublishRunStatus.FAILED
    )
    assert apim.writes == written, "nothing is written to API Management after the result"
    publication = await stored(local)
    assert publication.applied_access.grants and not serves_callers(publication.applied_access)
    grants = await service._entitlements.list_entitlements(local.actor.tenant_id)
    assert grants
    if state == "applied":
        assert not any(
            grant.binding and grant.binding.source == BindingSource.ORCHESTRATED
            for grant in grants
        )
    shown, row = await retirement(local)
    assert shown.gone and shown.voided is None
    assert row.state == "closed" and row.since
    assert shown.ready_at == row.since + DAY


async def test_a_run_that_saved_a_caller_as_enabled_still_refuses_the_report(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await local.publish()
    await local.let_somebody_in()
    if isinstance(local, LocalMcp):
        local.service._self_hosted_evidence = mcp_verified
    run = await dies_before_its_end(local, monkeypatch)
    if isinstance(local, LocalMcp):
        local.mcp.use_recorded_evidence()
    assert serves_callers((await stored(local)).applied_access)
    clock.advance(hours=48)
    written = list(apim_of(local).writes)
    await refused(lambda: report_gone(local), "still allows callers", "goneCallersEnabled")
    await refused(lambda: local.recover(run.id), "still serves callers", "localGatewayNotFenced")
    _, row = await retirement(local)
    assert row.state == "enabled" and row.callers
    assert apim_of(local).writes == written and (await gateway(local)).gone is None


async def test_without_a_report_recovering_it_still_needs_a_proof_run(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await local.publish()
    clock.advance(minutes=1)
    run = await dies_before_its_end(local, monkeypatch)
    clock.advance(hours=48)
    written = list(apim_of(local).writes)
    await refused(lambda: local.recover(run.id), "not confirmed fenced", "localGatewayNotFenced")
    assert apim_of(local).writes == written
    await local.record(await local.measure())
    clock.advance(minutes=1)
    assert (await local.recover(run.id)).completed_at
    await local.needs_a_new_proof()


async def test_a_call_counted_after_the_recovery_stops_the_unpublish(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await local.publish()
    clock.advance(minutes=1)
    run = await dies_before_its_end(local, monkeypatch)
    await report_gone(local)
    clock.advance(minutes=1)
    await local.recover(run.id)
    clock.advance(hours=1)
    rollups = local.edge.rollups if isinstance(local, LocalModel) else local.mcp.rollups
    await count_call(rollups, await gateway(local), (await stored(local)).api_name, utc_now())
    clock.advance(hours=48)
    written = list(apim_of(local).writes)
    await refused(local.unpublish, "still running", "goneReportVoided")
    assert apim_of(local).writes == written


@pytest.mark.parametrize("deleted", [False, True], ids=["inApim", "deletedFromApim"])
async def test_the_retirement_list_shows_it_as_unfinished_until_its_recovered(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch, deleted: bool
) -> None:
    """It says when the run started, which is how the page knows to offer the report beside it."""

    await local.publish()
    clock.advance(minutes=1)
    run = await dies_before_its_end(local, monkeypatch)
    if deleted:
        apim_of(local).delete_self_hosted("plant-edge")
    clock.advance(hours=1)
    for _ in ("before the report", "after it"):
        shown, row = await retirement(local)
        assert row.state == "running" and row.run_started_at == run.started_at
        assert row.since is None and shown.ready_at is None, "no time to wait for yet"
        assert not row.can_unpublish and not row.can_remove
        if not shown.gone:
            await report_gone(local)
            clock.advance(hours=48)

    recovered = await local.recover(run.id)
    shown, row = await retirement(local)
    assert row.state == "recovered" and row.since == recovered.completed_at
    assert row.blocked_reason == "goneWaiting"
    assert recovered.completed_at and shown.ready_at == recovered.completed_at + DAY


async def test_an_unpublish_that_never_recorded_its_end_waits_from_its_recovery(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A proof run allowed it, then the gateway went. What's left still waits a whole day."""

    model = LocalModel(edge)
    await model.publish()
    clock.advance(minutes=1)
    await model.record(await model.measure())

    async def fails(*_args: object, **_kwargs: object) -> None:
        raise ConflictError("The removal failed.")

    async def dies(*_args: object, **_kwargs: object) -> None:
        raise asyncio.CancelledError

    async def unrecorded(*_args: object, **_kwargs: object) -> None:
        return None

    with monkeypatch.context() as patched:
        patched.setattr(model.service, "_remove", fails)
        patched.setattr(model.service, "_finish_run", dies)
        patched.setattr(model.service, "_interrupted", unrecorded)
        run = await model.unpublish()
    assert run.completed_at is None and (await stored(model)).access_state == "failed"
    clock.advance(hours=2)
    _, row = await retirement(model)
    assert row.state == "unpublishing" and row.run_started_at == run.started_at
    await report_gone(model)
    clock.advance(hours=48)
    recovered = await model.recover(run.id)
    assert recovered.completed_at
    await refused_until(model.unpublish, recovered.completed_at + DAY)
    clock.advance(hours=24)
    done = await model.unpublish()
    assert done.status == PublishRunStatus.SUCCEEDED, done.errors
