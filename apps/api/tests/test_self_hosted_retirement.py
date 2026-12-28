"""Where a self-hosted gateway stands on the way to being retired, as its page shows it (ADR 0053).

The page offers a step only when MOSAIC would allow it, so most of these compare what the read says
with what the service then does. Every gateway, service and person here is fictional.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta

import pytest
import test_self_hosted_gone as gone
from apim_double import RESOURCE_ID
from conftest import build_mcp_service
from fastapi.testclient import TestClient
from mcp_double import FakeMcpServer
from mosaic_api.domain import (
    ManagementMode,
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
from test_self_hosted_gone import INSIGHTS, LINK, Clock, Edge, McpEdge, refused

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
    assert item.record_only and item.can_remove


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


async def test_a_run_says_when_it_started_so_one_that_was_cut_off_can_be_told(
    edge: Edge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing marks a run whose process died, so when it started is all there is to go by."""

    await edge.apply()
    await edge.record(CLOSED)
    await edge.harness.grant(ACTOR.object_id)

    async def nothing(*_args: object, **_kwargs: object) -> None:
        return None

    async def killed(*_args: object, **_kwargs: object) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(edge.harness.service, "_interrupted", nothing)
    with monkeypatch.context() as patched:
        patched.setattr(edge.harness.service, "_require_runtime_activation", killed)
        run = await edge.harness.apply()
    item = await only(edge)
    assert (item.state, item.run_started_at) == ("running", run.started_at)
    await edge.report_gone()
    assert (await only(edge)).state == "running", "a report is accepted, so it can be recovered"
    await edge.recover(run)
    item = await only(edge)
    assert (item.state, item.run_started_at) == ("recovered", None)


# -- what MOSAIC only has a record of --------------------------------------------------------------


async def test_a_record_of_what_mosaic_didnt_make_cant_be_removed_to_shorten_the_wait(
    edge: Edge, clock: Clock
) -> None:
    second = await edge.add_second_publication()
    await edge.open_to_me()
    await edge.apply_closed(second)
    clock.advance(hours=20)
    await edge.close()
    closed_at = (await edge.publication()).last_applied_at
    await edge.disown_resources()
    await edge.report_gone()
    clock.advance(hours=5)

    async def remove() -> None:
        await edge.harness.service.delete(ACTOR, edge.publication_id)

    async def shown() -> SelfHostedRetirementPublication:
        rows = {item.publication_id: item for item in (await view(edge)).publications}
        return rows[edge.publication_id]

    item = await shown()
    assert (item.state, item.since, item.record_only) == ("closed", closed_at, True)
    assert not item.can_remove and not item.can_unpublish and item.blocked_reason == "goneWaiting"
    await refused(remove, "until .* UTC", "goneWaiting")
    await refused(lambda: edge.unpublish(second.id), "until .* UTC", "goneWaiting")

    clock.advance(hours=20)
    item = await shown()
    assert item.can_remove and not item.can_unpublish and item.blocked_reason is None
    await remove()
    assert (await edge.unpublish(second.id)).status == PublishRunStatus.SUCCEEDED


async def test_without_a_report_such_a_record_needs_a_proof_run(edge: Edge, clock: Clock) -> None:
    await edge.opened_then_closed()
    await edge.disown_resources()

    async def remove() -> None:
        await edge.harness.service.delete(ACTOR, edge.publication_id)

    await refused(remove, "not confirmed fenced", "localGatewayNotFenced")
    clock.advance(minutes=1)
    await edge.record({}, fence="confirmed")
    assert (await only(edge)).can_remove
    await remove()


async def test_an_mcp_record_of_what_mosaic_didnt_make_waits_too(
    mcp: McpEdge, clock: Clock
) -> None:
    publication_id = await mcp.publish()
    stored = await mcp.publication(publication_id)
    await mcp.harness.gateway_repository.record_mcp_publication_state(stored.model_copy(update={
        "resources": [
            item.model_copy(update={"created_by_mosaic": False}) for item in stored.resources
        ],
    }))
    await mcp.report_gone()

    async def remove() -> None:
        await mcp.harness.service.delete(MCP_ACTOR, publication_id)

    await refused(remove, "until .* UTC", "goneWaiting")
    clock.advance(hours=25)
    await remove()


async def test_removing_its_model_endpoint_cant_take_such_a_record_along(
    edge: Edge, clock: Clock
) -> None:
    await edge.opened_then_closed()
    await edge.disown_resources()
    publication = await edge.publication()

    async def remove() -> None:
        await edge.harness.endpoint_service.delete(ACTOR, publication.model_endpoint_id)

    details = await refused(
        remove, f"Remove the record of {publication.display_name}", "recordHoldsAWait"
    )
    assert [item["id"] for item in details["records"]] == [edge.publication_id]
    assert "publications" not in details, "the console says to unpublish those, and it can't be"
    assert await edge.publication() == publication
    clock.advance(minutes=1)
    await edge.record({}, fence="confirmed")
    await edge.harness.service.delete(ACTOR, edge.publication_id)
    await remove()


async def test_removing_its_mcp_endpoint_cant_take_such_a_record_along(
    mcp: McpEdge, clock: Clock
) -> None:
    publication_id = await mcp.publish()
    stored = await mcp.publication(publication_id)
    await mcp.harness.gateway_repository.record_mcp_publication_state(stored.model_copy(update={
        "resources": [
            item.model_copy(update={"created_by_mosaic": False}) for item in stored.resources
        ],
    }))
    endpoints = build_mcp_service(
        FakeMcpServer(), repository=mcp.harness.mcp_repository,
        gateway_repository=mcp.harness.gateway_repository,
        entitlement_repository=mcp.harness.entitlement_repository,
    )

    async def remove() -> None:
        await endpoints.delete(MCP_ACTOR, stored.mcp_endpoint_id)

    await refused(remove, f"Remove the record of {stored.display_name}", "recordHoldsAWait")
    await mcp.report_gone()
    clock.advance(hours=25)
    await mcp.harness.service.delete(MCP_ACTOR, publication_id)
    await remove()


async def mcp_view(mcp: McpEdge) -> SelfHostedRetirement:
    return await mcp.harness.gateways.self_hosted_retirement(
        MCP_ACTOR, mcp.harness.gateway_id, mcp.choice.runtime_id or ""
    )


async def test_an_mcp_record_says_that_its_grants_go_first(mcp: McpEdge, clock: Clock) -> None:
    mcp.harness.gateways._entitlements = mcp.harness.entitlement_repository
    publication_id = await mcp.publish()
    server = (await mcp.publication(publication_id)).mcp_server_id
    person = await mcp.harness.principal("caller", gone.USER)
    await mcp.harness.entitlement("grant", "user", person.id, server, enabled=False)
    await mcp.report_gone()
    clock.advance(hours=25)
    [item] = (await mcp_view(mcp)).publications
    assert item.can_unpublish and item.grants == 1, "grants don't hold up the unpublish"
    await mcp.unpublish(publication_id)
    [item] = (await mcp_view(mcp)).publications
    assert (item.state, item.can_remove, item.grants) == ("notPublished", False, 1)
    assert item.blocked_reason == "grantsLeft"
    with pytest.raises(ConflictError, match="Remove grants") as error:
        await mcp.harness.service.delete(MCP_ACTOR, publication_id)
    assert item.blocked_message == error.value.message
    del mcp.harness.entitlement_repository.entitlements["grant"]
    [item] = (await mcp_view(mcp)).publications
    assert item.can_remove and item.blocked_reason is None
    await mcp.harness.service.delete(MCP_ACTOR, publication_id)


# -- forgetting a gateway --------------------------------------------------------------------------


@pytest.mark.parametrize("record_left", [False, True])
async def test_with_nothing_published_azure_isnt_needed(edge: Edge, record_left: bool) -> None:
    """The service may be gone too, or MOSAIC may have lost its access to it."""

    edge.harness.apim.fail_always("gateways/plant-edge", 403)
    edge.harness.apim.fail_always("gateways/plant-edge/apis", 403)
    if not record_left:
        await edge.harness.service.delete(ACTOR, edge.publication_id)
    shown = await view(edge)
    assert shown.gateway_in_apim is None and shown.ready_at is None
    assert [item.can_remove for item in shown.publications] == [True] * record_left
    if record_left:
        await edge.harness.service.delete(ACTOR, edge.publication_id)
    await edge.harness.gateway_service.remove_self_hosted(ACTOR, edge.gateway_id, edge.runtime.id)


@pytest.mark.parametrize("reported", [False, True])
async def test_a_leftover_sign_in_link_is_shown_and_cleared_by_detaching_it(
    edge: Edge, reported: bool
) -> None:
    link = "gateways/plant-edge/apis/mosaic-mcp-metadata"
    await edge.harness.service.delete(ACTOR, edge.publication_id)
    assert not (await view(edge)).mcp_sign_in_attached
    edge.harness.apim.seed(link)
    record = await edge.record_now()
    edge.harness.gateways.self_hosted_gateways[record.id] = record.model_copy(
        update={"mcp_discovery_link": f"{RESOURCE_ID}/{link}"}
    )
    if reported:
        await edge.report_gone()

    async def forget() -> None:
        await edge.harness.gateway_service.remove_self_hosted(
            ACTOR, edge.gateway_id, edge.runtime.id
        )

    assert (await view(edge)).mcp_sign_in_attached
    written = list(edge.harness.apim.writes)
    await refused(forget, "mosaic-mcp-metadata", "mcpSignInAttached")
    del edge.harness.apim.written[link]
    await forget()
    assert edge.harness.apim.writes == written, "forgetting never changes API Management"


@pytest.mark.parametrize("change", ["observed", "unwritable"])
async def test_nothing_is_offered_that_mosaic_cant_write(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    await waited(edge, clock, monkeypatch)
    assert (await view(edge)).read_only is None
    stored = edge.harness.gateways.gateways[edge.gateway_id]
    edge.harness.gateways.gateways[edge.gateway_id] = stored.model_copy(update=(
        {"management_mode": ManagementMode.OBSERVE} if change == "observed"
        else {"access": stored.access.model_copy(update={"can_write": False})}
    ))
    shown = await view(edge)
    [item] = shown.publications
    assert (item.can_unpublish, item.blocked_reason) == (False, "parentReadOnly")
    with pytest.raises(ConflictError) as error:
        await edge.unpublish()
    assert shown.read_only == item.blocked_message == error.value.message


def test_only_an_administrator_reads_it_and_only_for_a_known_gateway(client: TestClient) -> None:
    path = "/api/v1/gateways/gateway-1/self-hosted/runtime-1/retirement"
    assert client.get(path).status_code == 404
    assert path.replace("gateway-1", "{gateway_id}").replace("runtime-1", "{runtime_id}") in (
        client.get("/openapi.json").json()["paths"]
    )
