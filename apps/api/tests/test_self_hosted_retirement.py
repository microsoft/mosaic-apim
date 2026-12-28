"""Where a self-hosted gateway stands on the way to being retired, as its page shows it (ADR 0053).

The page offers a step only when MOSAIC would allow it, so most of these compare what the read says
with what the service then does. Every gateway, service and person here is fictional.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta

import pytest
import test_self_hosted_gone as gone
from fastapi.testclient import TestClient
from mosaic_api.domain import (
    PublishRunStatus,
    SelfHostedRetirement,
    SelfHostedRetirementPublication,
    SelfHostedUsageSource,
    utc_now,
)
from mosaic_api.errors import ConflictError, NotFoundError
from test_governed_lifecycle import ACTOR
from test_mcp_publishing import ACTOR as MCP_ACTOR
from test_self_hosted_evidence import CLOSED
from test_self_hosted_gone import INSIGHTS, LINK, Clock, Edge, McpEdge

clock, edge, mcp = gone.clock, gone.edge, gone.mcp
DAY = timedelta(hours=24)


async def view(edge: Edge) -> SelfHostedRetirement:
    return await edge.harness.gateway_service.self_hosted_retirement(
        ACTOR, edge.gateway_id, edge.runtime.id
    )


async def only(edge: Edge) -> SelfHostedRetirementPublication:
    [item] = (await view(edge)).publications
    return item


async def test_an_open_publication_names_who_can_still_call_it(edge: Edge) -> None:
    await edge.open_to_everyone()
    shown = await view(edge)
    [item] = shown.publications
    assert (item.publication_id, item.target) == (edge.publication_id, "model")
    assert item.state == "enabled" and not item.can_unpublish
    assert item.blocked_reason == "localGatewayNotFenced"
    applied = (await edge.publication()).applied_access
    assert applied and item.callers == [grant.display_name for grant in applied.grants]
    assert len(item.callers) == 2
    assert shown.gone is None and shown.ready_at is None and shown.gateway_in_apim


async def test_a_closed_publication_says_since_when_and_who_could_call_it(
    edge: Edge, clock: Clock
) -> None:
    await edge.opened_then_closed()
    clock.advance(hours=3)
    written = list(edge.harness.apim.writes)
    shown = await view(edge)
    [item] = shown.publications
    closed_at = (await edge.publication()).last_applied_at
    assert closed_at and item.state == "closed" and item.since == closed_at
    assert len(item.callers) == 1, "who a copy that was cut off may still answer"
    assert shown.ready_at == closed_at + DAY, "when it could be removed, if it's reported now"
    assert item.blocked_reason == "localGatewayNotFenced" and not item.can_unpublish
    assert edge.harness.apim.writes == written, "looking changes nothing"


async def test_only_whoever_is_still_enabled_is_named_while_someone_is(edge: Edge) -> None:
    other = await edge.open_to_everyone()
    await edge.disable(other)
    await edge.apply()
    item = await only(edge)
    assert item.state == "enabled" and len(item.callers) == 1


async def test_a_gateway_with_nothing_on_it_can_be_forgotten_at_once(edge: Edge) -> None:
    await edge.harness.service.delete(ACTOR, edge.publication_id)
    shown = await view(edge)
    assert shown.publications == [] and shown.approved_model_servers == []
    assert shown.ready_at is None


async def test_a_publication_that_was_never_applied_only_needs_its_record_removed(
    edge: Edge,
) -> None:
    item = await only(edge)
    assert item.state == "notPublished" and not item.can_unpublish and item.blocked_reason is None


async def test_the_whole_way_from_closed_to_forgotten(edge: Edge, clock: Clock) -> None:
    await edge.opened_then_closed()
    clock.advance(hours=1)
    reported = await edge.report_gone()
    shown = await view(edge)
    assert shown.gone == reported.gone and shown.voided is None
    assert shown.publications[0].blocked_reason == "goneWaiting"
    assert shown.ready_at and not shown.publications[0].can_unpublish

    clock.advance(hours=23, minutes=1)
    assert (await only(edge)).can_unpublish
    assert (await edge.unpublish()).status == PublishRunStatus.SUCCEEDED
    item = await only(edge)
    assert item.state == "notPublished" and not item.can_unpublish

    await edge.harness.service.delete(ACTOR, edge.publication_id)
    assert (await view(edge)).publications == []
    await edge.harness.gateway_service.remove_self_hosted(ACTOR, edge.gateway_id, edge.runtime.id)
    with pytest.raises(NotFoundError):
        await view(edge)


async def test_a_deleted_gateway_resource_has_no_time_to_wait_from_until_its_reported(
    edge: Edge, clock: Clock
) -> None:
    await edge.open_to_everyone()
    edge.harness.apim.delete_self_hosted("plant-edge")
    shown = await view(edge)
    [item] = shown.publications
    assert not shown.gateway_in_apim and item.state == "notAttached"
    assert item.since is None and shown.ready_at is None
    assert len(item.callers) == 2, "nobody closed it to them"

    reported = await edge.report_gone()
    assert reported.gone
    shown = await view(edge)
    assert shown.publications[0].since == reported.gone.declared_at
    assert shown.ready_at == reported.gone.declared_at + DAY


async def test_what_was_seen_since_closing_is_shown_with_whether_calls_would_be(
    edge: Edge, clock: Clock
) -> None:
    await edge.opened_then_closed()
    shown = await view(edge)
    assert not shown.calls_counted and shown.last_counted_call_at is None
    clock.advance(minutes=5)
    proof = await edge.record({}, fence="failed")
    called = utc_now() + timedelta(minutes=1)
    clock.advance(minutes=5)
    await edge.counted(called)
    shown = await view(edge)
    assert shown.last_proof_run_at == max(proof.created_at, proof.checked_at)
    assert shown.last_counted_call_at == called
    assert shown.publications[0].state == "answered"
    assert shown.publications[0].answered_at == called


async def test_a_report_that_no_longer_counts_says_why(edge: Edge, clock: Clock) -> None:
    await edge.opened_then_closed()
    await edge.report_gone()
    clock.advance(minutes=5)
    await edge.counted(utc_now())
    clock.advance(hours=30)
    shown = await view(edge)
    assert shown.voided and "still running" in shown.voided
    assert shown.publications[0].blocked_reason == "goneReportVoided"


# -- the page never offers what the service would refuse -------------------------------------------


async def closed(edge: Edge, clock: Clock, _: pytest.MonkeyPatch) -> None:
    await edge.opened_then_closed()


async def proven(edge: Edge, clock: Clock, _: pytest.MonkeyPatch) -> None:
    await edge.opened_then_closed()
    clock.advance(minutes=1)
    await edge.record({}, fence="confirmed")


async def proof_expired(edge: Edge, clock: Clock, patch: pytest.MonkeyPatch) -> None:
    await proven(edge, clock, patch)
    clock.advance(minutes=61)


async def waiting(edge: Edge, clock: Clock, _: pytest.MonkeyPatch) -> None:
    await edge.opened_then_closed()
    await edge.report_gone()


async def waited(edge: Edge, clock: Clock, patch: pytest.MonkeyPatch) -> None:
    await waiting(edge, clock, patch)
    clock.advance(hours=25)


async def replaced(edge: Edge, clock: Clock, _: pytest.MonkeyPatch) -> None:
    await edge.opened_then_closed()
    edge.harness.apim.delete_self_hosted("plant-edge")
    await edge.report_gone()
    clock.advance(hours=25)
    edge.harness.apim.seed_self_hosted("plant-edge")
    edge.harness.apim.seed(LINK)


async def stopped_partway(edge: Edge, clock: Clock, patch: pytest.MonkeyPatch) -> None:
    await waited(edge, clock, patch)
    edge.harness.apim.fail_delete(f"backends/{(await edge.publication()).backend_name}")
    assert (await edge.unpublish()).status == PublishRunStatus.FAILED
    edge.harness.apim.delete_failures.clear()


@pytest.mark.parametrize(("reach", "reason"), [
    (closed, "localGatewayNotFenced"), (proven, None), (proof_expired, "localGatewayNotFenced"),
    (waiting, "goneWaiting"), (waited, None), (replaced, "goneGatewayReplaced"),
    (stopped_partway, None),
])
async def test_unpublish_is_offered_exactly_when_its_allowed(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch,
    reach: Callable[[Edge, Clock, pytest.MonkeyPatch], Awaitable[None]], reason: str | None,
) -> None:
    await reach(edge, clock, monkeypatch)
    item = await only(edge)
    assert (item.can_unpublish, item.blocked_reason) == (reason is None, reason)
    if reason is None:
        assert item.blocked_message is None
        assert (await edge.unpublish()).status == PublishRunStatus.SUCCEEDED
        return
    with pytest.raises(ConflictError) as error:
        await edge.unpublish()
    assert error.value.details["reason"] == reason
    assert error.value.message == item.blocked_message


async def test_an_interrupted_run_has_to_be_recovered_first(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await edge.apply()
    await edge.record(CLOSED)
    await edge.harness.grant(ACTOR.object_id)
    run = await edge.interrupt_an_apply(monkeypatch)
    for report in (False, True):
        if report:
            await edge.report_gone()
        shown = await view(edge)
        assert shown.publications[0].state == "interrupted" and shown.ready_at is None
        assert not shown.publications[0].can_unpublish
    await edge.recover(run)
    shown = await view(edge)
    assert shown.publications[0].state == "recovered" and shown.ready_at


async def test_an_apply_that_hasnt_finished_is_shown_as_one(edge: Edge) -> None:
    await edge.opened_then_closed()
    stored = await edge.publication()
    await edge.harness.gateways.record_publication_state(
        stored.model_copy(update={"access_state": "applying"})
    )
    item = await only(edge)
    assert item.state == "running" and not item.can_unpublish and item.blocked_reason is None


async def test_an_unpublish_under_way_isnt_mistaken_for_someone_being_let_in(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await edge.opened_then_closed()
    await edge.report_gone()
    clock.advance(hours=25)
    seen: list[SelfHostedRetirementPublication] = []

    async def look(*_args: object, **_kwargs: object) -> None:
        seen.append(await only(edge))
        raise asyncio.CancelledError

    monkeypatch.setattr(edge.harness.service, "_remove", look)
    await edge.unpublish()
    [item] = seen
    assert item.state == "unpublishing" and not item.can_unpublish and item.blocked_reason is None


async def test_one_publication_can_be_ready_only_when_all_have_waited(
    edge: Edge, clock: Clock
) -> None:
    second = await edge.add_second_publication()
    await edge.opened_then_closed()
    clock.advance(hours=20)
    await edge.apply_closed(second)
    later = (await edge.harness.service.get_publication(ACTOR, second.id)).last_applied_at
    await edge.report_gone()
    clock.advance(hours=5)
    shown = await view(edge)
    assert later and shown.ready_at == later + DAY
    assert [item.blocked_reason for item in shown.publications] == ["goneWaiting"] * 2


async def test_mcp_servers_are_shown_beside_models(mcp: McpEdge, clock: Clock) -> None:
    publication_id = await mcp.publish(open_to_a_person=True)
    shown = await mcp.harness.gateways.self_hosted_retirement(
        MCP_ACTOR, mcp.harness.gateway_id, mcp.choice.runtime_id or ""
    )
    [item] = shown.publications
    assert (item.publication_id, item.target, item.state) == (publication_id, "mcp", "enabled")
    assert len(item.callers) == 1


async def test_whether_calls_are_counted_comes_from_the_counting_job(
    edge: Edge, clock: Clock
) -> None:
    await edge.opened_then_closed()
    record = await edge.record_now()
    edge.harness.gateways.self_hosted_gateways[record.id] = record.model_copy(update={
        "usage_source": SelfHostedUsageSource(resource_id=INSIGHTS, set_at=utc_now()),
    })
    clock.advance(minutes=1)
    await edge.counting_job(
        last_run_at=utc_now(), last_success_at=utc_now(), queried_through=utc_now()
    )
    assert (await view(edge)).calls_counted


def test_only_an_administrator_reads_it_and_only_for_a_known_gateway(client: TestClient) -> None:
    path = "/api/v1/gateways/gateway-1/self-hosted/runtime-1/retirement"
    assert client.get(path).status_code == 404
    assert path.replace("gateway-1", "{gateway_id}").replace("runtime-1", "{runtime_id}") in (
        client.get("/openapi.json").json()["paths"]
    )
