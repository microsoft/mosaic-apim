"""Removing what's published on a self-hosted gateway that no longer exists (ADR 0053).

A gateway that's gone can't show that it refuses its former callers. An administrator reports it as
gone instead, and MOSAIC lets that stand in for the proof run only after a quiet day. Every gateway,
service and person here is fictional.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import mosaic_api.domain as domain
import mosaic_api.services.gateways as gateways_module
import pytest
from aoai_double import FakeCognitiveServices
from fastapi.testclient import TestClient
from mosaic_api.domain import (
    EntitlementUpdate,
    GatewayRuntimeChoice,
    McpPublication,
    ModelAccessSettings,
    Publication,
    PublicationCreate,
    PublishRun,
    PublishRunStatus,
    SelfHostedGateway,
    SelfHostedGoneCreate,
    SelfHostedUsageSource,
    utc_now,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.repositories import InMemoryUsageRollupRepository
from mosaic_api.services.publishing import DENY_ALL_POLICY
from mosaic_api.services.runtime_usage import calls_counted, counted_calls
from mosaic_api.services.self_hosted import (
    GONE_QUIET_PERIOD,
    recorded_evidence,
    refuses_every_call,
    runtime_fingerprint,
)
from mosaic_api.usage_telemetry import (
    UsageMetrics,
    UsageSummary,
    UsageSummaryEntry,
)
from pydantic import ValidationError as SchemaError
from test_governed_lifecycle import ACTOR, PUBLICATION_ENFORCEMENT, USER
from test_mcp_publishing import ACTOR as MCP_ACTOR
from test_mcp_publishing import Harness as McpHarness
from test_self_hosted_evidence import CLOSED, EVERYTHING, OTHER_ADMIN, Runtime
from test_self_hosted_mcp_publishing import DISCOVERY, NATIVE, SERVER, apply_local, local_endpoint
from test_self_hosted_mcp_publishing import prepare as prepare_mcp
from test_self_hosted_mcp_publishing import verified as mcp_verified
from test_self_hosted_publishing import prepare, verified

EDGE = "gateways/plant-edge"
API = "mosaic-local-chat"
LINK = f"{EDGE}/apis/{API}"
INSIGHTS = (
    "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/rg-edge/providers/"
    "Microsoft.Insights/components/appi-edge"
)
STATEMENT = {
    "gateway_name": "plant-edge", "cause": "clusterDeleted", "no_copy_running": True,
    "no_instance_in_portal": True,
}


class Clock:
    """The time every part of MOSAIC reads, moved forward by the tests."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ahead = timedelta()
        clock = self

        class Moved(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return datetime.now(tz) + clock.ahead

        monkeypatch.setattr(domain, "datetime", Moved)

    def advance(self, **by: float) -> None:
        self.ahead += timedelta(**by)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return Clock(monkeypatch)


async def count_call(
    rollups: InMemoryUsageRollupRepository, runtime: SelfHostedGateway, api: str, at: datetime
) -> None:
    """Record a counted call the way the rollup job does."""

    day = at.astimezone(UTC).date().isoformat()
    await rollups.upsert_rollups([UsageSummary(
        id=f"summary-{runtime.id}-{day}-{api}", tenant_id=runtime.tenant_id, period="day",
        period_start=day, bucket=f"day:{day}", gateway_id=runtime.parent_gateway_id,
        runtime_id=runtime.id, dimension="api",
        entries=[UsageSummaryEntry(
            key=api.casefold(), metrics=UsageMetrics(requests=1, last_seen=at),
        )],
    )])


class Edge(Runtime):
    """A model published on a fictional self-hosted gateway, which a test then takes away."""

    rollups: InMemoryUsageRollupRepository

    async def record_now(self) -> SelfHostedGateway:
        record = await self.harness.gateways.get_self_hosted_gateway(
            ACTOR.tenant_id, self.runtime.id
        )
        assert record is not None
        return record

    async def report_gone(self, **changes: object) -> SelfHostedGateway:
        return await self.harness.gateway_service.mark_self_hosted_gone(
            ACTOR, self.gateway_id, self.runtime.id,
            SelfHostedGoneCreate.model_validate(STATEMENT | changes),
        )

    async def withdraw(self) -> None:
        await self.harness.gateway_service.withdraw_self_hosted_gone(
            ACTOR, self.gateway_id, self.runtime.id
        )

    async def open_to_me(self):
        await self.apply()
        await self.record(CLOSED)
        grant = await self.harness.grant(ACTOR.object_id)
        await self.apply()
        return grant

    async def close(self) -> None:
        for grant in await self.harness.grants.list_entitlements(ACTOR):
            if grant.enabled:
                await self.disable(grant)
        await self.apply()

    async def opened_then_closed(self) -> None:
        await self.open_to_me()
        await self.close()

    async def add_second_publication(self) -> Publication:
        return await self.harness.service.create(ACTOR, PublicationCreate(
            gateway_id=self.gateway_id,
            model_endpoint_id=(await self.publication()).model_endpoint_id,
            deployment_name="gpt-4o-second", api_name="mosaic-second-chat",
            api_path="second-chat", enforcement=PUBLICATION_ENFORCEMENT,
            governed_access=ModelAccessSettings(keys_enabled=False, entra_enabled=True),
            runtime_target=GatewayRuntimeChoice(kind="selfHosted", runtime_id=self.runtime.id),
        ))

    async def apply_closed(self, publication: Publication) -> None:
        """Publish another model here that nobody may call yet."""

        self.harness.publication_id = publication.id
        run = await self.harness.apply()
        self.harness.publication_id = self.publication_id
        assert run.status == PublishRunStatus.SUCCEEDED, run.errors

    async def disown_resources(self) -> None:
        """Record the publication's resources as ones MOSAIC found, not made."""

        stored = await self.publication()
        await self.harness.gateways.record_publication_state(stored.model_copy(update={
            "resources": [
                item.model_copy(update={"created_by_mosaic": False}) for item in stored.resources
            ],
        }))

    async def cut_off_an_unpublish(self, monkeypatch: pytest.MonkeyPatch) -> PublishRun:
        """Stop the process that was removing the publication, partway."""

        async def cut_off(*_args: object, **_kwargs: object) -> None:
            raise asyncio.CancelledError

        with monkeypatch.context() as patched:
            patched.setattr(self.harness.service, "_remove", cut_off)
            run = await self.unpublish()
        assert run.status == PublishRunStatus.INTERRUPTED
        return run

    async def unpublish(self, publication_id: str | None = None) -> PublishRun:
        service, target = self.harness.service, publication_id or self.publication_id
        plan = await service.plan_unpublish(ACTOR, target)
        run = await service.unpublish(ACTOR, target, plan.id)
        await service.wait_for_idle()
        return await service.get_run(ACTOR, run.id)

    async def counted(self, at: datetime, api: str = API) -> None:
        await count_call(self.rollups, self.runtime, api, at)

    async def counting_job(self, **state: object) -> None:
        """Record how the job that counts this gateway's calls last went."""

        await self.rollups.update_rollup_state(
            ACTOR.tenant_id, self.gateway_id,
            lambda current: current.model_copy(update=state), self.runtime.id,
        )

    async def interrupt_an_apply(self, monkeypatch: pytest.MonkeyPatch) -> PublishRun:
        """Cut an apply off after it wrote its resources, before anyone was let in."""

        service = self.harness.service

        async def cut_off(*_args: object, **_kwargs: object) -> None:
            raise asyncio.CancelledError

        with monkeypatch.context() as patched:
            patched.setattr(service, "_require_runtime_activation", cut_off)
            run = await self.harness.apply()
        assert run.status == PublishRunStatus.INTERRUPTED
        assert (await self.publication()).access_state == "unknown"
        return run

    async def recover(self, run: PublishRun) -> PublishRun:
        return await self.harness.service.recover_interrupted(
            ACTOR, self.publication_id, run_id=run.id, confirm_quiesced=True
        )


@pytest.fixture
async def edge(clock: Clock) -> Edge:
    models = FakeCognitiveServices()
    models.deployments.append({**models.deployments[0], "name": "gpt-4o-second"})
    harness, gateway, registered, publication = await prepare(qualified=False, cognitive=models)
    rollups = InMemoryUsageRollupRepository()
    harness.service._self_hosted_evidence = recorded_evidence(harness.gateways)
    harness.service._counted_calls = counted_calls(rollups)
    harness.gateway_service._counted_calls = counted_calls(rollups)
    harness.gateway_service._calls_counted = calls_counted(rollups, running=True)
    harness.publication_id = publication.id
    edge = Edge(harness, gateway.id, registered, publication.id)
    edge.rollups = rollups
    return edge


async def refused(action: Callable[[], Awaitable[object]], match: str, reason: str) -> dict:
    with pytest.raises(ConflictError, match=match) as error:
        await action()
    assert error.value.details["reason"] == reason
    return error.value.details


def written_policies(writes: list[dict[str, Any]]) -> list[str]:
    return [
        call["body"]["properties"]["value"] for call in writes
        if call["method"] == "PUT" and (
            call["path"].endswith("policies/policy") or call["path"].startswith("policyFragments/")
        )
    ]


# -- a gateway that's gone can be cleaned up ---------------------------------------------------


async def test_a_closed_publication_is_removed_a_quiet_day_after_it_was_closed(
    edge: Edge, clock: Clock
) -> None:
    await edge.opened_then_closed()
    closed_at = (await edge.publication()).last_applied_at
    assert closed_at is not None and GONE_QUIET_PERIOD == timedelta(hours=24)
    clock.advance(hours=1)
    written = list(edge.harness.apim.writes)
    reported = await edge.report_gone()
    assert reported.gone and reported.gone.declared_by == ACTOR.object_id
    assert edge.harness.apim.writes == written, "a report writes nothing to API Management"

    details = await refused(edge.unpublish, "until .* UTC", "goneWaiting")
    assert datetime.fromisoformat(details["readyAt"]) == closed_at + timedelta(hours=24)
    assert (await edge.publication()).access_state == "applied", "a refusal leaves no lock"
    clock.advance(hours=22, minutes=58)
    await refused(edge.unpublish, "until .* UTC", "goneWaiting")
    clock.advance(minutes=3)
    run = await edge.unpublish()

    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    assert run.fence_basis and run.fence_basis.basis == "markedGone"
    assert run.fence_basis.declared_at == reported.gone.declared_at
    assert run.fence_basis.declared_by == ACTOR.object_id
    assert run.fence_basis.quiet_since == closed_at
    left = edge.harness.apim.written
    assert LINK not in left and f"apis/{API}" not in left
    assert not any(key.startswith("namedValues/mosaic-binding-") for key in left)
    assert EDGE in left, "MOSAIC didn't create the gateway resource"

    await edge.harness.service.delete(ACTOR, edge.publication_id)
    await edge.harness.gateway_service.remove_self_hosted(ACTOR, edge.gateway_id, edge.runtime.id)
    assert not edge.harness.gateways.self_hosted_gateways


@pytest.mark.parametrize("made_again", [False, True])
async def test_a_deleted_gateway_resource_waits_from_the_report(
    edge: Edge, clock: Clock, made_again: bool
) -> None:
    """Its callers were never closed, and nobody knows when the resource went."""

    await edge.open_to_everyone()
    clock.advance(days=40)
    edge.harness.apim.delete_self_hosted("plant-edge")
    if made_again:
        edge.harness.apim.seed_self_hosted("plant-edge")
    with pytest.raises(ConflictError, match=r"no longer exists|missing APIM runtime"):
        await edge.harness.service.plan(ACTOR, edge.publication_id)

    reported = await edge.report_gone()
    assert reported.gone and reported.gone.gateway_in_apim is made_again
    details = await refused(edge.unpublish, "until .* UTC", "goneWaiting")
    ready = reported.gone.declared_at + timedelta(hours=24)
    assert datetime.fromisoformat(details["readyAt"]) == ready
    clock.advance(hours=24)
    before = len(edge.harness.apim.http_calls)
    run = await edge.unpublish()

    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    writes = [
        call for call in edge.harness.apim.http_calls[before:] if call["method"] != "GET"
    ]
    assert writes[0]["path"] == f"apis/{API}/policies/policy", "callers are refused first"
    assert writes[0]["body"]["properties"]["value"] == DENY_ALL_POLICY
    left = edge.harness.apim.written
    assert f"apis/{API}" not in left and (EDGE in left) is made_again
    assert (await edge.publication()).resources == []


async def test_only_what_mosaic_created_is_removed(edge: Edge, clock: Clock) -> None:
    await edge.opened_then_closed()
    adopted = f"policyFragments/{(await edge.publication()).fragment_name}"
    stored = await edge.publication()
    await edge.harness.gateways.record_publication_state(stored.model_copy(update={"resources": [
        item.model_copy(update={"created_by_mosaic": False})
        if item.resource_id.endswith(adopted) else item for item in stored.resources
    ]}))
    edge.harness.apim.seed("gateways/other-edge/apis/sibling")
    await edge.report_gone()
    clock.advance(hours=25)
    before = len(edge.harness.apim.writes)
    run = await edge.unpublish()
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    assert adopted in edge.harness.apim.written
    assert "gateways/other-edge/apis/sibling" in edge.harness.apim.written
    touched = [path for _, path in edge.harness.apim.writes[before:] if path.startswith("gateways")]
    assert set(touched) == {LINK}


@pytest.mark.parametrize("deleted", [False, True])
async def test_an_api_on_another_gateway_is_never_removed(
    edge: Edge, clock: Clock, deleted: bool
) -> None:
    await edge.opened_then_closed()
    if deleted:
        edge.harness.apim.delete_self_hosted("plant-edge")
    await edge.report_gone()
    clock.advance(hours=25)
    edge.harness.apim.seed(f"gateways/other-edge/apis/{API}")
    written = list(edge.harness.apim.writes)
    with pytest.raises(ConflictError, match="different or unowned runtime"):
        await edge.unpublish()
    assert edge.harness.apim.writes == written


@pytest.mark.parametrize("closed_first", [False, True])
async def test_a_link_to_a_new_gateway_with_the_same_name_is_never_removed(
    edge: Edge, clock: Clock, closed_first: bool
) -> None:
    """MOSAIC's own link went with the first gateway, so somebody else made this one."""

    await (edge.opened_then_closed() if closed_first else edge.open_to_everyone())
    edge.harness.apim.delete_self_hosted("plant-edge")
    reported = await edge.report_gone()
    assert reported.gone and not reported.gone.gateway_in_apim
    clock.advance(hours=25)
    edge.harness.apim.seed_self_hosted("plant-edge")
    edge.harness.apim.seed(LINK)
    written = list(edge.harness.apim.writes)
    details = await refused(edge.unpublish, "withdraw the report", "goneGatewayReplaced")
    assert details["apis"] == [API]
    assert edge.harness.apim.writes == written
    assert (await edge.publication()).access_state == "applied", "a refusal leaves no lock"

    # The way out the message gives: detach the API from the new gateway.
    del edge.harness.apim.written[LINK]
    run = await edge.unpublish()
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    assert EDGE in edge.harness.apim.written and f"apis/{API}" not in edge.harness.apim.written


@pytest.mark.parametrize("attached", [False, True])
async def test_a_proof_run_doesnt_allow_removing_a_link_mosaic_didnt_make(
    edge: Edge, attached: bool
) -> None:
    """A proof run counts for an hour, and all of this can happen within it."""

    await edge.opened_then_closed()
    await edge.record({}, fence="confirmed")
    edge.harness.apim.delete_self_hosted("plant-edge")
    await edge.report_gone()
    edge.harness.apim.seed_self_hosted("plant-edge")
    if attached:
        edge.harness.apim.seed(LINK)
        await refused(edge.unpublish, "withdraw the report", "goneGatewayReplaced")
        assert LINK in edge.harness.apim.written
        return
    run = await edge.unpublish()
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    assert run.fence_basis and run.fence_basis.basis == "proofRun"


async def test_a_link_mosaic_made_on_a_new_gateway_is_removed_once_the_report_is_withdrawn(
    edge: Edge, clock: Clock
) -> None:
    """Only an apply after the report makes one, and that ends the report."""

    await edge.opened_then_closed()
    edge.harness.apim.delete_self_hosted("plant-edge")
    await edge.report_gone()
    clock.advance(hours=25)
    edge.harness.apim.fail_delete(f"backends/{(await edge.publication()).backend_name}")
    assert (await edge.unpublish()).status == PublishRunStatus.FAILED
    edge.harness.apim.delete_failures.clear()
    edge.harness.apim.seed_self_hosted("plant-edge")
    await edge.apply()
    assert LINK in edge.harness.apim.written
    await refused(edge.unpublish, "no longer counts", "goneReportVoided")
    await edge.record({}, fence="confirmed")
    await refused(edge.unpublish, "withdraw the report", "goneGatewayReplaced")
    await edge.withdraw()
    run = await edge.unpublish()
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    assert LINK not in edge.harness.apim.written


async def test_a_removal_that_stopped_partway_can_be_finished_without_another_wait(
    edge: Edge, clock: Clock
) -> None:
    await edge.opened_then_closed()
    closed_at = (await edge.publication()).last_applied_at
    await edge.report_gone()
    clock.advance(hours=25)
    backend = f"backends/{(await edge.publication()).backend_name}"
    edge.harness.apim.fail_delete(backend)
    assert (await edge.unpublish()).status == PublishRunStatus.FAILED
    edge.harness.apim.delete_failures.clear()
    run = await edge.unpublish()
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    assert run.fence_basis and run.fence_basis.quiet_since == closed_at


async def test_a_call_counted_late_is_seen_when_a_stopped_removal_is_tried_again(
    edge: Edge, clock: Clock
) -> None:
    """The gateway's wait started later than this publication's, and mustn't hide the call."""

    second = await edge.add_second_publication()
    await edge.opened_then_closed()
    closed_at = (await edge.publication()).last_applied_at
    assert closed_at is not None
    clock.advance(hours=10)
    await edge.apply_closed(second)
    await edge.report_gone()
    clock.advance(hours=25)
    edge.harness.apim.fail_delete(f"backends/{(await edge.publication()).backend_name}")
    stopped = await edge.unpublish()
    assert stopped.status == PublishRunStatus.FAILED
    assert LINK not in edge.harness.apim.written, "it stopped after its link was removed"
    assert stopped.fence_basis and stopped.fence_basis.closed_at == closed_at
    other = await edge.harness.service.get_publication(ACTOR, second.id)
    assert stopped.fence_basis.quiet_since == other.last_applied_at
    edge.harness.apim.delete_failures.clear()

    await edge.counted(closed_at + timedelta(hours=5))
    details = await refused(edge.unpublish, "after it was closed", "goneAnswered")
    assert details["publications"] == [(await edge.publication()).display_name]

    # MOSAIC removed that link itself, so closing the publication again still works.
    await edge.withdraw()
    await edge.apply()
    assert LINK in edge.harness.apim.written
    await edge.report_gone()
    clock.advance(hours=25)
    assert (await edge.unpublish()).status == PublishRunStatus.SUCCEEDED


async def test_a_stopped_removal_isnt_stuck_when_the_gateway_resource_goes_too(
    edge: Edge, clock: Clock
) -> None:
    await edge.opened_then_closed()
    closed_at = (await edge.publication()).last_applied_at
    assert closed_at is not None
    clock.advance(hours=10)
    await edge.report_gone()
    clock.advance(hours=25)
    edge.harness.apim.fail_delete(f"backends/{(await edge.publication()).backend_name}")
    assert (await edge.unpublish()).status == PublishRunStatus.FAILED
    edge.harness.apim.delete_failures.clear()
    await edge.counted(closed_at + timedelta(hours=5))
    edge.harness.apim.delete_self_hosted("plant-edge")
    run = await edge.unpublish()
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors


async def test_a_new_report_doesnt_reuse_the_wait_an_earlier_one_passed(
    edge: Edge, clock: Clock
) -> None:
    await edge.opened_then_closed()
    await edge.report_gone()
    clock.advance(hours=25)
    edge.harness.apim.fail_delete(f"backends/{(await edge.publication()).backend_name}")
    stopped = await edge.unpublish()
    assert stopped.status == PublishRunStatus.FAILED and stopped.completed_at
    edge.harness.apim.delete_failures.clear()
    await edge.withdraw()
    await edge.report_gone()
    details = await refused(edge.unpublish, "until .* UTC", "goneWaiting")
    ready = stopped.completed_at + timedelta(hours=24)
    assert datetime.fromisoformat(details["readyAt"]) == ready


async def test_every_publication_on_the_gateway_has_to_have_passed_its_wait(
    edge: Edge, clock: Clock
) -> None:
    second = await edge.add_second_publication()
    await edge.apply()
    clock.advance(hours=20)
    edge.harness.publication_id = second.id
    assert (await edge.harness.apply()).status == PublishRunStatus.SUCCEEDED
    await edge.report_gone()
    clock.advance(hours=5)
    details = await refused(edge.unpublish, "until .* UTC", "goneWaiting")
    closed_last = (await edge.harness.service.get_publication(ACTOR, second.id)).last_applied_at
    assert closed_last is not None
    assert datetime.fromisoformat(details["readyAt"]) == closed_last + timedelta(hours=24)
    clock.advance(hours=20)
    # One that's already removed doesn't hold the other up.
    for target in (edge.publication_id, second.id):
        run = await edge.unpublish(target)
        assert run.status == PublishRunStatus.SUCCEEDED, run.errors


# -- a gateway that's only out of reach can't pass as gone ----------------------------------------


async def test_without_a_report_only_a_proof_run_allows_removal(edge: Edge, clock: Clock) -> None:
    await edge.opened_then_closed()
    clock.advance(days=60)
    await refused(edge.unpublish, "not confirmed fenced", "localGatewayNotFenced")
    edge.harness.apim.delete_self_hosted("plant-edge")
    await refused(edge.unpublish, "not confirmed fenced", "localGatewayNotFenced")


async def test_a_gateway_with_an_enabled_caller_cant_be_reported(edge: Edge) -> None:
    await edge.open_to_me()
    details = await refused(edge.report_gone, "still allows callers", "goneCallersEnabled")
    assert details["publications"] == [(await edge.publication()).display_name]
    assert (await edge.record_now()).gone is None


async def test_callers_let_in_by_resources_mosaic_didnt_create_count_too(edge: Edge) -> None:
    second = await edge.add_second_publication()
    await edge.open_to_me()
    await edge.apply_closed(second)
    await edge.disown_resources()
    details = await refused(edge.report_gone, "still allows callers", "goneCallersEnabled")
    assert details["publications"] == [(await edge.publication()).display_name]
    assert (await edge.record_now()).gone is None


async def test_closing_what_mosaic_didnt_create_starts_the_gateways_wait_too(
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
    details = await refused(lambda: edge.unpublish(second.id), "until .* UTC", "goneWaiting")
    assert closed_at is not None
    assert datetime.fromisoformat(details["readyAt"]) == closed_at + timedelta(hours=24)


async def test_the_report_has_to_name_the_gateway_and_say_no_copy_runs(edge: Edge) -> None:
    await edge.opened_then_closed()
    for name in ("Plant-Edge", "other-edge", "plant-edge "):
        with pytest.raises(ValidationError, match="name exactly"):
            await edge.report_gone(gateway_name=name)
    with pytest.raises(ValidationError, match="portal"):
        await edge.report_gone(no_instance_in_portal=False)
    for changes in ({"no_copy_running": False}, {"cause": "it broke"}, {"note": "free text"}):
        with pytest.raises(SchemaError):
            await edge.report_gone(**changes)
    with pytest.raises(SchemaError):
        SelfHostedGoneCreate.model_validate({"gateway_name": "plant-edge", "cause": "removed"})
    assert (await edge.record_now()).gone is None

    # With the resource deleted there's no status in the portal to look at.
    edge.harness.apim.delete_self_hosted("plant-edge")
    assert (await edge.report_gone(no_instance_in_portal=False)).gone


@pytest.mark.parametrize("sign", ["proofRun", "countedCall", "otherApi"])
async def test_a_sign_of_life_after_closing_refuses_the_report(
    edge: Edge, clock: Clock, sign: str
) -> None:
    await edge.opened_then_closed()
    clock.advance(hours=2)
    if sign == "proofRun":
        await edge.record({}, fence="confirmed")
    else:
        await edge.counted(utc_now(), API if sign == "countedCall" else "someone-elses-api")
    clock.advance(hours=30)
    await refused(edge.report_gone, "after it was closed", "goneAnswered")
    # Closing it again is the way on: nothing has answered since then.
    await edge.apply()
    await edge.report_gone()
    clock.advance(hours=25)
    assert (await edge.unpublish()).status == PublishRunStatus.SUCCEEDED


async def test_closing_another_publication_later_doesnt_hide_a_sign_of_life(
    edge: Edge, clock: Clock
) -> None:
    second = await edge.add_second_publication()
    await edge.opened_then_closed()
    clock.advance(minutes=30)
    await edge.counted(utc_now())
    clock.advance(minutes=30)
    edge.harness.publication_id = second.id
    assert (await edge.harness.apply()).status == PublishRunStatus.SUCCEEDED
    edge.harness.publication_id = edge.publication_id
    clock.advance(hours=48)
    details = await refused(edge.report_gone, "still running on", "goneAnswered")
    assert details["publications"] == [(await edge.publication()).display_name]


async def test_a_failed_apply_after_closing_starts_the_wait_again(
    edge: Edge, clock: Clock
) -> None:
    """It may have let someone in for a moment before MOSAIC put the closed policy back."""

    await edge.opened_then_closed()
    clock.advance(hours=20)
    mine = (await edge.harness.grants.list_entitlements(ACTOR))[0]
    await edge.harness.grants.update_entitlement(ACTOR, mine.id, EntitlementUpdate(enabled=True))
    fragment = f"policyFragments/{(await edge.publication()).fragment_name}"
    edge.harness.apim.refuse_policy_containing(fragment, ACTOR.object_id)
    failed = await edge.harness.apply()
    assert failed.status == PublishRunStatus.FAILED and failed.completed_at
    await edge.disable(mine)
    await edge.report_gone()
    clock.advance(hours=5)
    details = await refused(edge.unpublish, "until .* UTC", "goneWaiting")
    ready = failed.completed_at + timedelta(hours=24)
    assert datetime.fromisoformat(details["readyAt"]) == ready


async def test_a_sign_of_life_before_closing_doesnt_count(edge: Edge, clock: Clock) -> None:
    await edge.open_to_me()
    await edge.record(EVERYTHING)
    await edge.counted(utc_now())
    clock.advance(minutes=1)
    await edge.close()
    await edge.report_gone()
    clock.advance(hours=25)
    assert (await edge.unpublish()).status == PublishRunStatus.SUCCEEDED


@pytest.mark.parametrize("sign", ["proofRun", "countedCall", "otherApi", "apply"])
async def test_a_later_sign_of_life_or_apply_voids_the_report(
    edge: Edge, clock: Clock, sign: str
) -> None:
    await edge.opened_then_closed()
    clock.advance(minutes=5)
    await edge.report_gone()
    clock.advance(minutes=5)
    if sign == "proofRun":
        await edge.record({}, fence="failed")
    elif sign == "apply":
        await edge.apply()
    else:
        await edge.counted(utc_now(), API if sign == "countedCall" else "someone-elses-api")
    clock.advance(hours=48)
    written = list(edge.harness.apim.writes)
    await refused(edge.unpublish, "[Ww]ithdraw the report", "goneReportVoided")
    assert edge.harness.apim.writes == written

    # It doesn't come back by itself, and reporting again starts from what's true then.
    await edge.withdraw()
    if sign != "apply":
        await refused(edge.report_gone, "after it was closed", "goneAnswered")
        await edge.apply()
    await edge.report_gone()
    clock.advance(hours=25)
    assert (await edge.unpublish()).status == PublishRunStatus.SUCCEEDED


async def test_a_deleted_resource_that_answers_after_the_report_starts_over(
    edge: Edge, clock: Clock
) -> None:
    await edge.open_to_everyone()
    edge.harness.apim.delete_self_hosted("plant-edge")
    clock.advance(minutes=1)
    await edge.report_gone()
    clock.advance(hours=23)
    await edge.counted(utc_now())
    clock.advance(hours=2)
    await refused(edge.unpublish, "[Ww]ithdraw the report", "goneReportVoided")
    await edge.withdraw()
    again = await edge.report_gone()
    details = await refused(edge.unpublish, "until .* UTC", "goneWaiting")
    assert again.gone
    ready = again.gone.declared_at + timedelta(hours=24)
    assert datetime.fromisoformat(details["readyAt"]) == ready


async def test_a_closed_publication_whose_resource_is_gone_isnt_stuck_by_its_proof_run(
    edge: Edge, clock: Clock
) -> None:
    """Without the resource it can't be closed again, so its wait counts from the report."""

    await edge.opened_then_closed()
    clock.advance(minutes=5)
    await edge.record({}, fence="confirmed")
    clock.advance(hours=30)
    edge.harness.apim.delete_self_hosted("plant-edge")
    reported = await edge.report_gone()
    details = await refused(edge.unpublish, "until .* UTC", "goneWaiting")
    assert reported.gone
    ready = reported.gone.declared_at + timedelta(hours=24)
    assert datetime.fromisoformat(details["readyAt"]) == ready
    clock.advance(hours=25)
    assert (await edge.unpublish()).status == PublishRunStatus.SUCCEEDED


async def test_reporting_again_never_shortens_the_wait(edge: Edge, clock: Clock) -> None:
    await edge.open_to_everyone()
    edge.harness.apim.delete_self_hosted("plant-edge")
    first = await edge.report_gone()
    clock.advance(hours=20)
    await refused(edge.report_gone, "already reported", "goneAlreadyReported")
    assert (await edge.record_now()).gone == first.gone

    await edge.withdraw()
    await refused(edge.unpublish, "still serves callers", "localGatewayNotFenced")
    await refused(edge.withdraw, "hasn't been reported", "goneNotReported")
    await edge.report_gone()
    clock.advance(hours=5)
    await refused(edge.unpublish, "until .* UTC", "goneWaiting")
    clock.advance(hours=20)
    assert (await edge.unpublish()).status == PublishRunStatus.SUCCEEDED


async def test_a_close_keeps_its_own_time_and_what_was_counted_since(
    edge: Edge, clock: Clock
) -> None:
    await edge.opened_then_closed()
    closed_at = (await edge.publication()).last_applied_at
    clock.advance(hours=10)
    await edge.report_gone()
    await edge.withdraw()
    clock.advance(hours=1)
    await edge.report_gone()
    details = await refused(edge.unpublish, "until .* UTC", "goneWaiting")
    assert closed_at is not None
    assert datetime.fromisoformat(details["readyAt"]) == closed_at + timedelta(hours=24)

    # A call counted late, from before the report, still shows the gateway answered.
    await edge.withdraw()
    await edge.counted(closed_at + timedelta(hours=3))
    clock.advance(hours=48)
    await refused(edge.report_gone, "after it was closed", "goneAnswered")


async def test_a_call_counted_late_refuses_a_report_already_made(edge: Edge, clock: Clock) -> None:
    """Usage arrives behind time, so the records are read again when it's used."""

    await edge.opened_then_closed()
    closed_at = (await edge.publication()).last_applied_at
    assert closed_at is not None
    clock.advance(hours=10)
    await edge.report_gone()
    await edge.counted(closed_at + timedelta(hours=3))
    clock.advance(hours=30)
    await refused(edge.unpublish, "after it was closed", "goneAnswered")


async def test_a_proof_run_is_used_when_there_is_one(edge: Edge, clock: Clock) -> None:
    await edge.opened_then_closed()
    await edge.report_gone()
    clock.advance(minutes=1)
    await edge.record({}, fence="confirmed")
    run = await edge.unpublish()
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    assert run.fence_basis and run.fence_basis.basis == "proofRun"
    assert run.fence_basis.declared_at is None and run.fence_basis.quiet_since is None


async def test_a_proof_run_from_before_the_report_counts_even_if_its_saved_after_it(
    edge: Edge, clock: Clock
) -> None:
    """It isn't later than the report, so it doesn't end it. It still shows the gateway answered."""

    await edge.opened_then_closed()
    clock.advance(hours=2)
    await edge.report_gone()
    clock.advance(minutes=-10)
    await edge.record({}, fence="confirmed")
    clock.advance(hours=26)
    await refused(edge.unpublish, "still running on", "goneAnswered")


async def test_the_run_says_what_allowed_it_when_it_started_removing(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A proof run can arrive between the request and the first removal."""

    await edge.opened_then_closed()
    await edge.report_gone()
    clock.advance(hours=25)
    service = edge.harness.service
    start = service._run_unpublish

    async def proven_first(*args: Any, **kwargs: Any) -> None:
        service._self_hosted_evidence = verified
        await start(*args, **kwargs)

    monkeypatch.setattr(service, "_run_unpublish", proven_first)
    run = await edge.unpublish()
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    assert run.fence_basis and run.fence_basis.basis == "proofRun"


async def test_without_a_report_a_run_is_stored_as_it_always_was(
    edge: Edge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """So an older MOSAIC still reads the history of a gateway nobody reported."""

    await edge.opened_then_closed()
    edge.harness.service._self_hosted_evidence = verified
    recovered = await edge.recover(await edge.cut_off_an_unpublish(monkeypatch))
    done = await edge.unpublish()
    assert done.status == PublishRunStatus.SUCCEEDED, done.errors
    for run in (recovered, done):
        assert run.fence_basis is None
        assert "fenceBasis" not in run.model_dump(mode="json", by_alias=True)


# -- a report opens nothing ----------------------------------------------------------------------


async def test_nobody_can_be_let_in_while_a_report_stands(edge: Edge) -> None:
    await edge.opened_then_closed()
    portal = edge.harness.keys()
    portal._self_hosted_evidence = recorded_evidence(edge.harness.gateways)
    grant = await edge.harness.grant(USER)
    await edge.harness.grants.update_entitlement(ACTOR, grant.id, EntitlementUpdate(enabled=False))
    mine = next(
        item for item in await edge.harness.grants.list_entitlements(ACTOR) if item.id != grant.id
    )
    await edge.harness.grants.update_entitlement(ACTOR, mine.id, EntitlementUpdate(enabled=True))
    reviewed = await edge.harness.service.plan(ACTOR, edge.publication_id)
    assert reviewed.runtime_review and not reviewed.runtime_review.blockers

    await edge.report_gone()
    written = list(edge.harness.apim.writes)
    with pytest.raises(ConflictError, match="not verified"):
        await edge.harness.service.apply(ACTOR, edge.publication_id, reviewed.id)
    review = await edge.review()
    assert review.stage == "qualifying"
    assert len(review.blockers) == 1 and "reported as gone" in review.blockers[0]
    assert edge.harness.apim.writes == written

    # Closing only takes access away, so it's still allowed.
    await edge.disable(mine)
    assert not (await edge.review()).blockers

    await edge.withdraw()
    await edge.harness.grants.update_entitlement(ACTOR, mine.id, EntitlementUpdate(enabled=True))
    await edge.apply()
    assert (await portal.connection(ACTOR, mine.id, administrator=True)).endpoint


async def test_a_report_made_while_an_apply_runs_stops_it_letting_anyone_in(
    edge: Edge, monkeypatch: pytest.MonkeyPatch
) -> None:
    await edge.apply()
    await edge.record(CLOSED)
    await edge.harness.grant(ACTOR.object_id)
    service = edge.harness.service
    check = service._require_runtime_activation

    async def report_then_check(*args: Any, **kwargs: Any) -> None:
        if (await edge.record_now()).gone is None:
            await edge.report_gone()
        await check(*args, **kwargs)

    monkeypatch.setattr(service, "_require_runtime_activation", report_then_check)
    run = await edge.harness.apply()
    assert run.status == PublishRunStatus.FAILED
    assert "runtime evidence changed" in run.errors[0]
    applied = (await edge.publication()).applied_access
    assert applied is None or not any(grant.enabled for grant in applied.grants)
    assert refuses_every_call(
        edge.harness.apim.written[f"apis/{API}/policies/policy"]["properties"]["value"]
    )


async def test_a_report_made_as_an_apply_finishes_stops_it_letting_anyone_in(
    edge: Edge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The apply has passed its last look at the gateway, and only has its result to record."""

    await edge.apply()
    await edge.record(CLOSED)
    await edge.harness.grant(ACTOR.object_id)
    service = edge.harness.service
    finish = service._finish_success

    async def report_then_finish(*args: Any, **kwargs: Any) -> None:
        await edge.report_gone()
        await finish(*args, **kwargs)

    monkeypatch.setattr(service, "_finish_success", report_then_finish)
    run = await edge.harness.apply()
    assert run.status == PublishRunStatus.FAILED
    assert "reported as gone" in run.errors[0]
    applied = (await edge.publication()).applied_access
    assert applied is None or not any(grant.enabled for grant in applied.grants)
    assert refuses_every_call(
        edge.harness.apim.written[f"apis/{API}/policies/policy"]["properties"]["value"]
    )


async def test_an_apply_that_finishes_during_a_report_refuses_it(
    edge: Edge, monkeypatch: pytest.MonkeyPatch
) -> None:
    await edge.opened_then_closed()
    mine = (await edge.harness.grants.list_entitlements(ACTOR))[0]
    await edge.harness.grants.update_entitlement(ACTOR, mine.id, EntitlementUpdate(enabled=True))
    review = gateways_module.review_gone

    async def review_then_apply(*args: Any, **kwargs: Any) -> Any:
        found = await review(*args, **kwargs)
        await edge.apply()
        return found

    with monkeypatch.context() as patched:
        patched.setattr(gateways_module, "review_gone", review_then_apply)
        await refused(edge.report_gone, "while it was being reported", "goneRunActive")
    assert (await edge.record_now()).gone is None
    await refused(edge.report_gone, "still allows callers", "goneCallersEnabled")


async def test_a_proof_run_recorded_during_a_report_refuses_it(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await edge.opened_then_closed()
    clock.advance(minutes=5)
    review = gateways_module.review_gone

    async def review_then_prove(*args: Any, **kwargs: Any) -> Any:
        found = await review(*args, **kwargs)
        await edge.record({}, fence="confirmed")
        return found

    with monkeypatch.context() as patched:
        patched.setattr(gateways_module, "review_gone", review_then_prove)
        await refused(edge.report_gone, "while it was being reported", "goneRunActive")
    assert (await edge.record_now()).gone is None
    assert not [
        event for event in edge.harness.gateways.audit_events.values()
        if event.action == "gateway.runtimeMarkedGone"
    ]
    await refused(edge.report_gone, "after it was closed", "goneAnswered")


async def test_a_proof_run_recorded_as_a_report_is_saved_ends_it(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing holds a proof run off, so one can still land after the last look at them."""

    await edge.opened_then_closed()
    clock.advance(minutes=5)
    save = edge.harness.gateways.save_self_hosted_gateway

    async def prove_then_save(*args: Any, **kwargs: Any) -> Any:
        clock.advance(seconds=1)
        await edge.record({}, fence="confirmed")
        return await save(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(edge.harness.gateways, "save_self_hosted_gateway", prove_then_save)
        assert (await edge.report_gone()).gone
    clock.advance(hours=25)
    await refused(edge.unpublish, "no longer counts", "goneReportVoided")


async def test_without_a_report_a_deleted_gateway_resource_still_stops_an_unpublish(
    edge: Edge,
) -> None:
    """A proof run shows that callers were refused, not where the gateway resource went."""

    await edge.opened_then_closed()
    await edge.record({}, fence="confirmed")
    edge.harness.apim.delete_self_hosted("plant-edge")
    with pytest.raises(ConflictError, match="does not include the selected runtime"):
        await edge.unpublish()
    assert (await edge.publication()).access_state == "unknown"
    assert f"apis/{API}" in edge.harness.apim.written


async def test_a_call_counted_just_before_an_unpublish_starts_stops_it(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await edge.opened_then_closed()
    await edge.report_gone()
    clock.advance(hours=25)
    service = edge.harness.service
    start = service._run_unpublish

    async def called_first(*args: Any, **kwargs: Any) -> None:
        await edge.counted(utc_now())
        await start(*args, **kwargs)

    monkeypatch.setattr(service, "_run_unpublish", called_first)
    written = list(edge.harness.apim.writes)
    await refused(edge.unpublish, "no longer counts", "goneReportVoided")
    assert edge.harness.apim.writes == written, "nothing was removed"


async def test_connection_details_are_withheld_while_a_report_stands(edge: Edge) -> None:
    portal = edge.harness.keys()
    portal._self_hosted_evidence = recorded_evidence(edge.harness.gateways)
    grant = await edge.open_to_everyone()
    assert (await portal.connection(ACTOR, grant.id, administrator=True)).endpoint
    edge.harness.apim.delete_self_hosted("plant-edge")
    await edge.report_gone()
    with pytest.raises(ConflictError, match="not confirmed"):
        await portal.connection(OTHER_ADMIN, grant.id, administrator=True)


# -- an apply that was cut off -----------------------------------------------------------------


@pytest.mark.parametrize("deleted", [False, True])
async def test_a_report_lets_recovery_close_an_interrupted_apply_at_once(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch, deleted: bool
) -> None:
    await edge.apply()
    await edge.record(CLOSED)
    await edge.harness.grant(ACTOR.object_id)
    clock.advance(minutes=1)
    run = await edge.interrupt_an_apply(monkeypatch)
    await refused(lambda: edge.recover(run), "not confirmed fenced", "localGatewayNotFenced")

    if deleted:
        edge.harness.apim.delete_self_hosted("plant-edge")
    clock.advance(minutes=1)
    await edge.report_gone()
    with pytest.raises(ConflictError):
        await edge.unpublish()
    before = len(edge.harness.apim.http_calls)
    recovered = await edge.recover(run)

    assert recovered.completed_at is not None
    assert recovered.fence_basis and recovered.fence_basis.basis == "markedGone"
    calls = edge.harness.apim.http_calls[before:]
    policies = written_policies(calls)
    assert policies and all(refuses_every_call(policy) for policy in policies)
    assert {call["method"] for call in calls} <= {"GET", "PUT"}, "recovery removes nothing"
    publication = await edge.publication()
    assert publication.access_state == "failed" and publication.applied_access
    assert not any(grant.enabled for grant in publication.applied_access.grants)

    details = await refused(edge.unpublish, "until .* UTC", "goneWaiting")
    ready = recovered.completed_at + timedelta(hours=24)
    assert datetime.fromisoformat(details["readyAt"]) == ready
    clock.advance(hours=25)
    assert (await edge.unpublish()).status == PublishRunStatus.SUCCEEDED


async def test_recovery_closes_even_when_a_new_gateway_has_the_api_attached(
    edge: Edge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recovery refuses every call and detaches nothing, so whose link it is doesn't matter yet."""

    await edge.opened_then_closed()
    run = await edge.interrupt_an_apply(monkeypatch)
    edge.harness.apim.delete_self_hosted("plant-edge")
    await edge.report_gone()
    edge.harness.apim.seed_self_hosted("plant-edge")
    edge.harness.apim.seed(LINK)
    before = len(edge.harness.apim.writes)
    recovered = await edge.recover(run)
    assert recovered.fence_basis and recovered.fence_basis.basis == "markedGone"
    assert (await edge.publication()).access_state != "unknown"
    touched = [path for _, path in edge.harness.apim.writes[before:]]
    assert touched and not any(path.startswith("gateways/") for path in touched)
    await refused(edge.unpublish, "withdraw the report", "goneGatewayReplaced")


async def test_recovering_a_removal_keeps_what_allowed_it_and_the_wait_it_passed(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await edge.opened_then_closed()
    closed_at = (await edge.publication()).last_applied_at
    await edge.report_gone()
    clock.advance(hours=25)
    run = await edge.cut_off_an_unpublish(monkeypatch)
    allowed = run.fence_basis
    assert allowed and allowed.quiet_since == allowed.closed_at == closed_at
    recovered = await edge.recover(run)
    assert recovered.fence_basis == allowed
    done = await edge.unpublish()
    assert done.status == PublishRunStatus.SUCCEEDED, done.errors
    assert done.fence_basis == allowed


async def test_recovering_a_removal_still_needs_a_report_that_stands(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await edge.opened_then_closed()
    await edge.report_gone()
    clock.advance(hours=25)
    run = await edge.cut_off_an_unpublish(monkeypatch)
    await edge.withdraw()
    await refused(lambda: edge.recover(run), "not confirmed fenced", "localGatewayNotFenced")
    await edge.report_gone()
    recovered = await edge.recover(run)
    assert recovered.fence_basis == run.fence_basis and recovered.completed_at
    details = await refused(edge.unpublish, "until .* UTC", "goneWaiting")
    ready = recovered.completed_at + timedelta(hours=24)
    assert datetime.fromisoformat(details["readyAt"]) == ready


async def test_a_call_counted_as_recovery_reads_stops_it_before_it_writes(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await edge.interrupt_an_apply(monkeypatch)
    clock.advance(minutes=1)
    await edge.report_gone()
    clock.advance(minutes=1)
    service = edge.harness.service
    exists = service._exists

    async def called_while_reading(*args: Any, **kwargs: Any) -> bool:
        await edge.counted(utc_now())
        return await exists(*args, **kwargs)

    monkeypatch.setattr(service, "_exists", called_while_reading)
    written = list(edge.harness.apim.writes)
    await refused(lambda: edge.recover(run), "no longer counts", "goneReportVoided")
    assert edge.harness.apim.writes == written


async def test_a_run_whose_process_died_can_be_recovered_after_a_report(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It never recorded that it stopped, so it looks as if it's still going."""

    await edge.apply()
    await edge.record(CLOSED)
    await edge.harness.grant(ACTOR.object_id)

    async def nothing(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(edge.harness.service, "_interrupted", nothing)

    async def killed(*_args: object, **_kwargs: object) -> None:
        raise asyncio.CancelledError

    with monkeypatch.context() as patched:
        patched.setattr(edge.harness.service, "_require_runtime_activation", killed)
        run = await edge.harness.apply()
    assert run.status == PublishRunStatus.RUNNING
    assert (await edge.publication()).access_state == "applying"
    clock.advance(minutes=1)
    await edge.report_gone()
    clock.advance(hours=48)
    recovered = await edge.recover(run)
    assert recovered.completed_at is not None
    details = await refused(edge.unpublish, "until .* UTC", "goneWaiting")
    ready = recovered.completed_at + timedelta(hours=24)
    assert datetime.fromisoformat(details["readyAt"]) == ready


async def test_an_unfinished_run_on_the_gateway_holds_up_every_removal(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = await edge.add_second_publication()
    edge.harness.publication_id = second.id
    await edge.harness.apply()
    edge.harness.publication_id = edge.publication_id
    await edge.apply()
    await edge.record(CLOSED)
    await edge.harness.grant(ACTOR.object_id)
    run = await edge.interrupt_an_apply(monkeypatch)
    clock.advance(minutes=1)
    await edge.report_gone()
    clock.advance(hours=48)
    await refused(lambda: edge.unpublish(second.id), "Recover", "goneNeedsRecovery")
    stored = await edge.publication()
    await edge.harness.gateways.record_publication_state(
        stored.model_copy(update={"access_state": "applying"})
    )
    await refused(lambda: edge.unpublish(second.id), "hasn't finished", "goneRunActive")
    await edge.recover(run)
    await refused(lambda: edge.unpublish(second.id), "until .* UTC", "goneWaiting")


async def test_a_voided_report_doesnt_allow_recovery(
    edge: Edge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await edge.apply()
    await edge.record(CLOSED)
    await edge.harness.grant(ACTOR.object_id)
    run = await edge.interrupt_an_apply(monkeypatch)
    await edge.report_gone()
    clock.advance(minutes=1)
    await edge.counted(utc_now())
    written = list(edge.harness.apim.writes)
    await refused(lambda: edge.recover(run), "[Ww]ithdraw the report", "goneReportVoided")
    assert edge.harness.apim.writes == written
    assert (await edge.publication()).access_state == "unknown"


# -- MCP servers -----------------------------------------------------------------------------------


class McpEdge:
    """MCP servers published on the same fictional gateway."""

    def __init__(self, harness: McpHarness, choice: GatewayRuntimeChoice) -> None:
        self.harness, self.choice = harness, choice
        self.rollups = InMemoryUsageRollupRepository()
        harness.service._counted_calls = counted_calls(self.rollups)
        harness.gateways._counted_calls = counted_calls(self.rollups)
        self.use_recorded_evidence()

    def use_recorded_evidence(self) -> None:
        self.harness.service._self_hosted_evidence = recorded_evidence(
            self.harness.gateway_repository
        )

    async def publish(self, *, open_to_a_person: bool = False) -> str:
        await local_endpoint(self.harness)
        publication_id = await self.harness.create(runtime_target=self.choice)
        if open_to_a_person:
            server = (await self.publication(publication_id)).mcp_server_id
            person = await self.harness.principal("caller", USER)
            await self.harness.entitlement("grant", "user", person.id, server)
            self.harness.service._self_hosted_evidence = mcp_verified
        await apply_local(self.harness, publication_id)
        self.use_recorded_evidence()
        return publication_id

    async def publication(self, publication_id: str) -> McpPublication:
        return await self.harness.service.get_publication(MCP_ACTOR, publication_id)

    async def report_gone(self) -> SelfHostedGateway:
        return await self.harness.gateways.mark_self_hosted_gone(
            MCP_ACTOR, self.harness.gateway_id, self.choice.runtime_id or "",
            SelfHostedGoneCreate.model_validate(STATEMENT),
        )

    async def unpublish(self, publication_id: str) -> PublishRun:
        service = self.harness.service
        plan = await service.plan_unpublish(MCP_ACTOR, publication_id)
        run = await service.unpublish(MCP_ACTOR, publication_id, plan.id)
        await service.wait_for_idle()
        return await service.get_run(MCP_ACTOR, publication_id, run.id)


@pytest.fixture
async def mcp(clock: Clock) -> McpEdge:
    return McpEdge(*await prepare_mcp())


@pytest.mark.parametrize("deleted", [False, True])
async def test_mcp_servers_are_removed_and_the_last_takes_the_shared_link(
    mcp: McpEdge, clock: Clock, deleted: bool
) -> None:
    first = await mcp.publish()
    mcp.harness.endpoint_id = await mcp.harness.add_endpoint("second-mcp")
    second = await mcp.publish()
    clock.advance(hours=30)
    with pytest.raises(ConflictError, match="not confirmed fenced"):
        await mcp.unpublish(first)
    if deleted:
        mcp.harness.apim.delete_self_hosted("plant-edge")
    await mcp.report_gone()
    for publication_id in (first, second):
        run = await mcp.unpublish(publication_id)
        assert run.status == PublishRunStatus.SUCCEEDED, run.errors
        assert run.fence_basis and run.fence_basis.basis == "markedGone"
        record = await mcp.harness.gateway_repository.get_self_hosted_gateway(
            MCP_ACTOR.tenant_id, mcp.choice.runtime_id or ""
        )
        assert record and bool(record.mcp_discovery_link) is (publication_id == first)
        assert record.gone, "removing one server doesn't end the report"
    left = mcp.harness.apim.written
    assert NATIVE not in left and DISCOVERY not in left
    assert f"apis/{SERVER}" not in left and "apis/mosaic-mcp-metadata" not in left


async def test_without_a_report_a_deleted_gateway_still_stops_an_mcp_unpublish(
    mcp: McpEdge,
) -> None:
    publication_id = await mcp.publish()
    mcp.harness.service._self_hosted_evidence = mcp_verified
    mcp.harness.apim.delete_self_hosted("plant-edge")
    with pytest.raises(ConflictError, match="does not include the selected MCP runtime"):
        await mcp.unpublish(publication_id)
    assert f"apis/{SERVER}" in mcp.harness.apim.written


async def test_a_call_counted_just_before_an_mcp_unpublish_starts_stops_it(
    mcp: McpEdge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    publication_id = await mcp.publish()
    await mcp.report_gone()
    clock.advance(hours=25)
    runtime = await mcp.harness.gateway_repository.get_self_hosted_gateway(
        MCP_ACTOR.tenant_id, mcp.choice.runtime_id or ""
    )
    assert runtime is not None
    service = mcp.harness.service
    start = service._run_unpublish

    async def called_first(*args: Any, **kwargs: Any) -> None:
        await count_call(mcp.rollups, runtime, SERVER, utc_now())
        await start(*args, **kwargs)

    monkeypatch.setattr(service, "_run_unpublish", called_first)
    written = list(mcp.harness.apim.writes)
    await refused(
        lambda: mcp.unpublish(publication_id), "no longer counts", "goneReportVoided"
    )
    assert (await mcp.publication(publication_id)).access_state == "unknown"
    assert mcp.harness.apim.writes == written, "nothing was removed"


async def test_an_mcp_server_on_a_deleted_resource_waits_from_the_report(
    mcp: McpEdge, clock: Clock
) -> None:
    publication_id = await mcp.publish(open_to_a_person=True)
    clock.advance(days=3)
    with pytest.raises(ConflictError) as still_open:
        await mcp.report_gone()
    assert still_open.value.details["reason"] == "goneCallersEnabled"
    mcp.harness.apim.delete_self_hosted("plant-edge")
    await mcp.report_gone()
    await refused(lambda: mcp.unpublish(publication_id), "until .* UTC", "goneWaiting")
    clock.advance(hours=24)
    assert (await mcp.unpublish(publication_id)).status == PublishRunStatus.SUCCEEDED


@pytest.mark.parametrize("link", [NATIVE, DISCOVERY], ids=["server", "sharedDiscovery"])
async def test_an_mcp_link_to_a_new_gateway_with_the_same_name_is_never_removed(
    mcp: McpEdge, clock: Clock, link: str
) -> None:
    publication_id = await mcp.publish()
    mcp.harness.apim.delete_self_hosted("plant-edge")
    await mcp.report_gone()
    clock.advance(hours=25)
    mcp.harness.apim.seed_self_hosted("plant-edge")
    mcp.harness.apim.seed(link)
    written = list(mcp.harness.apim.writes)
    details = await refused(
        lambda: mcp.unpublish(publication_id), "withdraw the report", "goneGatewayReplaced"
    )
    assert details["apis"] == [link.rsplit("/", 1)[-1]]
    assert mcp.harness.apim.writes == written
    assert (await mcp.publication(publication_id)).access_state == "applied"

    del mcp.harness.apim.written[link]
    run = await mcp.unpublish(publication_id)
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    assert EDGE in mcp.harness.apim.written
    assert f"apis/{SERVER}" not in mcp.harness.apim.written


async def test_an_mcp_server_also_on_another_gateway_is_never_removed(
    mcp: McpEdge, clock: Clock
) -> None:
    publication_id = await mcp.publish()
    mcp.harness.apim.delete_self_hosted("plant-edge")
    await mcp.report_gone()
    clock.advance(hours=25)
    mcp.harness.apim.seed(f"gateways/other-edge/apis/{SERVER}")
    written = list(mcp.harness.apim.writes)
    with pytest.raises(ConflictError, match="Another gateway attachment"):
        await mcp.unpublish(publication_id)
    assert mcp.harness.apim.writes == written


@pytest.mark.parametrize("deleted", [False, True])
async def test_a_report_lets_recovery_close_an_interrupted_mcp_apply(
    mcp: McpEdge, clock: Clock, monkeypatch: pytest.MonkeyPatch, deleted: bool
) -> None:
    service = mcp.harness.service
    await local_endpoint(mcp.harness)
    publication_id = await mcp.harness.create(runtime_target=mcp.choice)
    server = (await mcp.publication(publication_id)).mcp_server_id
    person = await mcp.harness.principal("caller", USER)
    await mcp.harness.entitlement("grant", "user", person.id, server)
    service._self_hosted_evidence = mcp_verified

    async def cut_off(*_args: object, **_kwargs: object) -> None:
        raise asyncio.CancelledError

    with monkeypatch.context() as patched:
        patched.setattr(service, "_require_activation", cut_off)
        plan = await service.plan(MCP_ACTOR, publication_id)
        run = await service.apply(MCP_ACTOR, publication_id, plan.id)
        await service.wait_for_idle()
    assert (await mcp.publication(publication_id)).access_state == "unknown"
    mcp.use_recorded_evidence()

    async def recover() -> PublishRun:
        return await service.recover_interrupted(
            MCP_ACTOR, publication_id, run_id=run.id, confirm_quiesced=True
        )

    with pytest.raises(ConflictError, match="not confirmed fenced"):
        await recover()
    if deleted:
        mcp.harness.apim.delete_self_hosted("plant-edge")
    clock.advance(minutes=1)
    await mcp.report_gone()
    before = len(mcp.harness.apim.http_calls)
    recovered = await recover()
    assert recovered.completed_at and recovered.fence_basis
    assert recovered.fence_basis.basis == "markedGone"
    policies = written_policies(mcp.harness.apim.http_calls[before:])
    assert policies and all(refuses_every_call(policy) for policy in policies)
    applied = (await mcp.publication(publication_id)).applied_access
    assert applied and not any(grant.enabled for grant in applied.grants)

    details = await refused(lambda: mcp.unpublish(publication_id), "until .* UTC", "goneWaiting")
    ready = recovered.completed_at + timedelta(hours=24)
    assert datetime.fromisoformat(details["readyAt"]) == ready
    clock.advance(hours=25)
    done = await mcp.unpublish(publication_id)
    assert done.status == PublishRunStatus.SUCCEEDED, done.errors


async def test_a_report_made_as_an_mcp_apply_finishes_stops_it_letting_anyone_in(
    mcp: McpEdge, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = mcp.harness.service
    publication_id = await mcp.publish()
    server = (await mcp.publication(publication_id)).mcp_server_id
    person = await mcp.harness.principal("caller", USER)
    await mcp.harness.entitlement("grant", "user", person.id, server)
    service._self_hosted_evidence = mcp_verified
    finish = service._finish_success

    async def report_then_finish(*args: Any, **kwargs: Any) -> None:
        await mcp.report_gone()
        await finish(*args, **kwargs)

    monkeypatch.setattr(service, "_finish_success", report_then_finish)
    plan = await service.plan(MCP_ACTOR, publication_id)
    run = await service.apply(MCP_ACTOR, publication_id, plan.id)
    await service.wait_for_idle()
    run = await service.get_run(MCP_ACTOR, publication_id, run.id)
    assert run.status == PublishRunStatus.FAILED
    assert "reported as gone" in run.errors[0]
    applied = (await mcp.publication(publication_id)).applied_access
    assert applied is None or not any(grant.enabled for grant in applied.grants)
    assert refuses_every_call(
        mcp.harness.apim.written[f"apis/{SERVER}/policies/policy"]["properties"]["value"]
    )


async def test_recovering_an_mcp_removal_keeps_what_allowed_it(
    mcp: McpEdge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = mcp.harness.service
    publication_id = await mcp.publish()
    closed_at = (await mcp.publication(publication_id)).last_applied_at
    await mcp.report_gone()
    clock.advance(hours=25)

    async def cut_off(*_args: object, **_kwargs: object) -> bool:
        raise asyncio.CancelledError

    with monkeypatch.context() as patched:
        patched.setattr(service, "_remove", cut_off)
        run = await mcp.unpublish(publication_id)
    assert run.status == PublishRunStatus.INTERRUPTED and run.fence_basis
    assert run.fence_basis.quiet_since == run.fence_basis.closed_at == closed_at
    recovered = await service.recover_interrupted(
        MCP_ACTOR, publication_id, run_id=run.id, confirm_quiesced=True
    )
    assert recovered.fence_basis == run.fence_basis
    done = await mcp.unpublish(publication_id)
    assert done.status == PublishRunStatus.SUCCEEDED, done.errors


async def test_a_call_counted_as_an_mcp_recovery_reads_stops_it_before_it_writes(
    mcp: McpEdge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = mcp.harness.service
    publication_id = await mcp.publish()
    api_name = (await mcp.publication(publication_id)).api_name
    reported = await mcp.report_gone()
    clock.advance(hours=25)

    async def cut_off(*_args: object, **_kwargs: object) -> bool:
        raise asyncio.CancelledError

    with monkeypatch.context() as patched:
        patched.setattr(service, "_remove", cut_off)
        run = await mcp.unpublish(publication_id)
    assert run.status == PublishRunStatus.INTERRUPTED
    check = service._require_fence

    async def called_after_the_check(*args: Any, **kwargs: Any) -> Any:
        basis = await check(*args, **kwargs)
        await count_call(mcp.rollups, reported, api_name, utc_now())
        return basis

    monkeypatch.setattr(service, "_require_fence", called_after_the_check)
    written = list(mcp.harness.apim.writes)
    await refused(
        lambda: service.recover_interrupted(
            MCP_ACTOR, publication_id, run_id=run.id, confirm_quiesced=True
        ),
        "no longer counts", "goneReportVoided",
    )
    assert mcp.harness.apim.writes == written


async def test_an_mcp_run_says_what_allowed_it_when_it_started_removing(
    mcp: McpEdge, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = mcp.harness.service
    publication_id = await mcp.publish()
    await mcp.report_gone()
    clock.advance(hours=25)
    start = service._run_unpublish

    async def proven_first(*args: Any, **kwargs: Any) -> None:
        service._self_hosted_evidence = mcp_verified
        await start(*args, **kwargs)

    monkeypatch.setattr(service, "_run_unpublish", proven_first)
    run = await mcp.unpublish(publication_id)
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    assert run.fence_basis and run.fence_basis.basis == "proofRun"


async def test_no_mcp_caller_can_be_let_in_while_a_report_stands(mcp: McpEdge) -> None:
    publication_id = await mcp.publish()
    await mcp.report_gone()
    server = (await mcp.publication(publication_id)).mcp_server_id
    person = await mcp.harness.principal("caller", USER)
    await mcp.harness.entitlement("grant", "user", person.id, server)
    mcp.harness.service._self_hosted_evidence = mcp_verified
    plan = await mcp.harness.service.plan(MCP_ACTOR, publication_id)
    assert plan.runtime_review and len(plan.runtime_review.blockers) == 1
    assert "reported as gone" in plan.runtime_review.blockers[0]
    written = list(mcp.harness.apim.writes)
    with pytest.raises(ConflictError, match="not verified"):
        await mcp.harness.service.apply(MCP_ACTOR, publication_id, plan.id)
    assert mcp.harness.apim.writes == written


# -- what's kept -----------------------------------------------------------------------------------


async def test_the_audit_says_what_was_stated_and_what_mosaic_checked(
    edge: Edge, clock: Clock
) -> None:
    await edge.open_to_me()
    proof = await edge.record(EVERYTHING)
    called = utc_now()
    await edge.counted(called)
    clock.advance(minutes=1)
    await edge.close()
    records = edge.harness.gateways.self_hosted_gateways
    records[edge.runtime.id] = records[edge.runtime.id].model_copy(update={
        "usage_source": SelfHostedUsageSource(resource_id=INSIGHTS, set_at=utc_now()),
    })
    await edge.counting_job(
        last_run_at=utc_now(), queried_through=utc_now(), last_success_at=utc_now()
    )
    reported = await edge.report_gone()
    await edge.withdraw()
    marked, withdrawn = [
        event for event in edge.harness.gateways.audit_events.values()
        if event.action in {"gateway.runtimeMarkedGone", "gateway.runtimeGoneWithdrawn"}
    ]
    publication = await edge.publication()
    assert reported.gone and publication.last_applied_at
    assert marked.action == "gateway.runtimeMarkedGone"
    assert (marked.actor_object_id, marked.resource_id) == (ACTOR.object_id, edge.runtime.id)
    assert marked.details == {
        "gatewayName": "plant-edge",
        "cause": "clusterDeleted",
        "statements": ["noCopyRunning", "noInstanceInPortal"],
        "gatewayInApim": True,
        "publications": [{
            "publicationId": publication.id, "state": "closed",
            "since": publication.last_applied_at.isoformat(),
        }],
        "lastProofRunAt": max(proof.created_at, proof.checked_at).isoformat(),
        "callsCounted": True,
        "lastCountedCallAt": called.isoformat(),
        "quietHours": 24,
    }
    assert withdrawn.action == "gateway.runtimeGoneWithdrawn"
    assert withdrawn.details == {
        "gatewayName": "plant-edge", "declaredBy": ACTOR.object_id,
        "declaredAt": reported.gone.declared_at.isoformat(),
    }


@pytest.mark.parametrize(
    ("running", "chosen", "state", "expected"),
    [
        (True, True, {"last_run_at": 1, "queried_through": 1, "last_success_at": 2}, True),
        (False, True, {"last_run_at": 1, "queried_through": 1, "last_success_at": 2}, False),
        (True, False, {"last_run_at": 1, "queried_through": 1, "last_success_at": 2}, False),
        (True, True, None, False),
        (True, True, {}, False),
        (True, True, {"last_run_at": -3, "queried_through": -3, "last_success_at": -2}, False),
        (True, True, {"last_run_at": -1, "queried_through": -1, "last_success_at": 1}, False),
        (
            True, True,
            {"last_run_at": 3, "queried_through": 1, "last_success_at": 2, "last_error_at": 3,
             "last_error": "Denied"},
            False,
        ),
    ],
    ids=["counted", "jobOff", "notChosen", "neverRead", "notReadYet", "readBeforeTheChoice",
         "chosenWhileReading", "failing"],
)
async def test_calls_count_only_while_the_job_reads_them(
    edge: Edge, running: bool, chosen: bool, state: dict[str, Any] | None, expected: bool
) -> None:
    """Choosing where to count from doesn't mean that a call would be seen.

    The job's times are in minutes after the choice.
    """

    chosen_at = utc_now() - timedelta(minutes=10)
    runtime = edge.runtime.model_copy(update={
        "usage_source": SelfHostedUsageSource(resource_id=INSIGHTS, set_at=chosen_at)
        if chosen else None,
    })
    if state is not None:
        await edge.counting_job(**{
            key: chosen_at + timedelta(minutes=value) if isinstance(value, int) else value
            for key, value in state.items()
        })
    assert await calls_counted(edge.rollups, running=running)(runtime) is expected


async def test_a_report_leaves_stored_records_and_the_measured_gateway_as_they_were(
    edge: Edge,
) -> None:
    await edge.opened_then_closed()
    before = await edge.record_now()
    stored = before.model_dump(mode="json", by_alias=True)
    assert "gone" not in stored, "an older MOSAIC can still read a gateway nobody reported"
    assert SelfHostedGateway.model_validate(stored).gone is None
    after = await edge.report_gone()
    assert runtime_fingerprint(after) == runtime_fingerprint(before)
    assert SelfHostedGateway.model_validate(after.model_dump(mode="json", by_alias=True)) == after

    publication: Publication = await edge.publication()
    run = await edge.harness.service.get_run(ACTOR, publication.last_run_id or "")
    saved = run.model_dump(mode="json", by_alias=True)
    assert "fenceBasis" not in saved
    assert PublishRun.model_validate(saved).fence_basis is None


def test_only_an_administrators_whole_statement_reaches_the_service(client: TestClient) -> None:
    path = "/api/v1/gateways/gateway-1/self-hosted/runtime-1/gone"
    body = {
        "gatewayName": "plant-edge", "cause": "removed", "noCopyRunning": True,
        "noInstanceInPortal": True,
    }
    assert client.post(path, json=body).status_code == 404
    assert client.delete(path).status_code == 404
    for missing in ("gatewayName", "cause", "noCopyRunning"):
        partial = {key: value for key, value in body.items() if key != missing}
        assert client.post(path, json=partial).status_code == 422
