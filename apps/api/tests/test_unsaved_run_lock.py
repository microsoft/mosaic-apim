"""A lock whose run was never saved can be released, and nothing was written for it (#266).

An apply or an unpublish takes the lock, checks everything, and only then saves its run. If its
process dies in between, the lock names a run that doesn't exist. Nobody could release it then, so
nothing on that publication could be changed any more, not even to turn access off. Recovery now
lets go of it once an operator confirms that the process has stopped. Every gateway, service and
person here is fictional.
"""

import asyncio
import copy
from collections.abc import Awaitable, Callable
from typing import Any, Literal

import pytest
from mosaic_api.domain import PublicationCreate, PublishRun, PublishRunStatus, new_id
from mosaic_api.errors import ConflictError
from mosaic_api.services.model_access import (
    NO_SAVED_RUN,
    RELEASED_WITHOUT_A_RUN,
    has_no_run,
)
from test_governed_lifecycle import ACTOR as MODEL_ACTOR
from test_governed_lifecycle import Harness
from test_governed_lifecycle import harness as managed_model
from test_mcp_publishing import ACTOR as MCP_ACTOR
from test_mcp_publishing import Harness as McpHarness
from test_mcp_publishing import harness as managed_mcp
from test_model_pools import ACTOR as POOL_ACTOR
from test_pool_governed import GovernedEstate, _published_with_key, governed
from test_self_hosted_fence import Local, LocalMcp, LocalModel, clock, dies, edge, local, mcp
from test_self_hosted_gone import Clock
from test_self_hosted_unended_run import apim_of, report_gone, retirement, stored

__all__ = ["clock", "edge", "governed", "local", "managed_mcp", "managed_model", "mcp"]
Kind = Literal["model", "mcp", "pool"]
RECORDS = {"model": "publication", "mcp": "mcpPublication", "pool": "modelPool"}
STILL_RUNNING = "This process still has an active"


class Target:
    """Something to publish, and the API instance that changes it."""

    id = ""

    def __init__(
        self, kind: Kind, service: Any, actor: Any, apim: Any,
        publish: Callable[[], Awaitable[str]],
    ) -> None:
        self.kind, self.service, self.actor, self.apim = kind, service, actor, apim
        self.repository, self._publish = service._repository, publish

    async def publish(self) -> None:
        self.id = await self._publish()

    async def stored(self) -> Any:
        read = self.service.get_pool if self.kind == "pool" else self.service.get_publication
        return await read(self.actor, self.id)

    async def holder(self) -> str | None:
        owner: str | None = await self.service.get_lock_owner(self.actor, self.id)
        return owner

    async def planned(self, change: str) -> Callable[[], Awaitable[PublishRun]]:
        """Review a change, and return what starts it."""

        plan = self.service.plan_unpublish if change == "unpublish" else self.service.plan
        reviewed = await plan(self.actor, self.id)
        start = getattr(self.service, change)
        return lambda: start(self.actor, self.id, reviewed.id)

    async def finish(self, change: str) -> PublishRun:
        run = await (await self.planned(change))()
        await self.service.wait_for_idle()
        ended: PublishRun = await self.repository.get_publish_run(self.actor.tenant_id, run.id)
        return ended

    async def recover(self, owner: str, *, confirm: bool = True, by: Any = None) -> PublishRun:
        run: PublishRun = await (by or self.service).recover_interrupted(
            self.actor, self.id, run_id=owner, confirm_quiesced=confirm
        )
        return run

    def locks(self) -> dict[str, str]:
        return {item: owner for (_, item), owner in self.repository.publication_locks.items()}

    def audited(self, action: str) -> list[Any]:
        return [
            event for event in self.repository.audit_events.values()
            if event.action == f"{RECORDS[self.kind]}.{action}"
        ]


def keeps_run_locks(repository: Any, only: str | None = None) -> Any:
    """Release every lock except a run's, as if its process had died before it could."""

    release = repository.release_publication_lock

    async def keeps(tenant: str, item: str, owner: str) -> None:
        if owner.startswith("publishrun_") if only is None else item == only:
            raise asyncio.CancelledError
        await release(tenant, item, owner)

    return keeps


async def dies_before_its_run_is_saved(
    target: Target, monkeypatch: pytest.MonkeyPatch, change: str
) -> str:
    """Start a change whose process is killed after every check. Its locks stay."""

    start = await target.planned(change)
    with monkeypatch.context() as patched:
        patched.setattr(target.repository, "create_publish_run", dies)
        patched.setattr(
            target.repository, "release_publication_lock", keeps_run_locks(target.repository)
        )
        with pytest.raises(asyncio.CancelledError):
            await start()
    owner = await target.holder()
    assert owner and owner.startswith("publishrun_")
    assert owner not in target.repository.publish_runs
    return owner


def unchanged(record: Any) -> dict[str, Any]:
    """All that letting go of a lock leaves as it was. Its last plan has to be reviewed again."""

    kept: dict[str, Any] = record.model_dump(
        exclude={"last_plan_id", "last_plan_digest", "updated_at", "etag"}
    )
    return kept


@pytest.fixture(params=["model", "mcp", "selfHostedModel", "selfHostedMcp", "pool"])
def target(request: pytest.FixtureRequest, clock: Clock) -> Target:
    if request.param == "model":
        model: Harness = request.getfixturevalue("managed_model")

        async def with_a_caller() -> str:
            await model.govern()
            await model.grant()
            assert (await model.apply()).status == PublishRunStatus.SUCCEEDED
            return model.publication_id

        return Target("model", model.service, MODEL_ACTOR, model.apim, with_a_caller)
    if request.param == "mcp":
        server: McpHarness = request.getfixturevalue("managed_mcp")

        async def a_server() -> str:
            published.id = await server.create()
            assert (await published.finish("apply")).status == PublishRunStatus.SUCCEEDED
            return published.id

        published = Target("mcp", server.service, MCP_ACTOR, server.apim, a_server)
        return published
    if request.param == "pool":
        pools: GovernedEstate = request.getfixturevalue("governed")

        async def with_a_key() -> str:
            return (await _published_with_key(pools))[0].id

        return Target("pool", pools.service, POOL_ACTOR, pools.apim, with_a_key)
    here: Local = (
        LocalModel(request.getfixturevalue("edge")) if request.param == "selfHostedModel"
        else LocalMcp(request.getfixturevalue("mcp"))
    )

    async def proven() -> str:
        """An unpublish needs a proof run here, and has to get as far as saving its run."""

        await here.publish()
        clock.advance(minutes=1)
        await here.record(await here.measure())
        return here.publication_id

    kind: Kind = "model" if request.param == "selfHostedModel" else "mcp"
    return Target(kind, here.service, here.actor, apim_of(here), proven)


@pytest.mark.parametrize("change", ["apply", "unpublish"])
async def test_a_lock_whose_run_was_never_saved_can_be_released(
    target: Target, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    await target.publish()
    sent, written = len(target.apim.http_calls), len(target.apim.writes)
    owner = await dies_before_its_run_is_saved(target, monkeypatch, change)
    before = await target.stored()
    with pytest.raises(ConflictError, match="already running for this publication"):
        await target.planned("apply")

    # Asking about it changes nothing.
    described = await target.recover(owner, confirm=False)
    assert described.errors == [NO_SAVED_RUN] and described.completed_at is None
    assert await target.holder() == owner and owner not in target.repository.publish_runs
    assert await target.stored() == before

    released = await target.recover(owner)
    assert target.locks() == {}, "an MCP server's change holds its gateway's shared lock too"
    record = target.repository.publish_runs[owner]
    assert record == released and record.errors == [RELEASED_WITHOUT_A_RUN]
    assert (record.target, record.publication_id) == (target.kind, target.id)
    assert (record.status, record.plan_id) == (PublishRunStatus.INTERRUPTED, "")
    assert record.completed_at and record.actor_object_id == target.actor.object_id
    after = await target.stored()
    assert unchanged(after) == unchanged(before) and after.last_plan_id is None
    [audited] = target.audited("unsavedRunRecovered")
    assert (audited.resource_id, audited.actor_object_id) == (target.id, target.actor.object_id)

    # From the review of the dead change to the end of its recovery, Azure was only read.
    assert {call["method"] for call in target.apim.http_calls[sent:]} <= {"GET"}
    assert len(target.apim.writes) == written
    assert (await target.finish(change)).status == PublishRunStatus.SUCCEEDED


async def test_only_the_exact_owner_is_released_and_never_one_this_process_runs(
    target: Target, monkeypatch: pytest.MonkeyPatch
) -> None:
    await target.publish()
    start = await target.planned("apply")
    reached, go_on, save = asyncio.Event(), asyncio.Event(), target.repository.create_publish_run

    async def held(run: PublishRun) -> Any:
        reached.set()
        await go_on.wait()
        return await save(run)

    with monkeypatch.context() as patched:
        patched.setattr(target.repository, "create_publish_run", held)
        applying = asyncio.ensure_future(start())
        await asyncio.wait_for(reached.wait(), timeout=10)
        owner = await target.holder()
        assert owner
        with pytest.raises(ConflictError, match="Recovery must name the exact run"):
            await target.recover(new_id("publishrun"))
        with pytest.raises(ConflictError, match=STILL_RUNNING):
            await target.recover(owner)
        assert await target.holder() == owner
        go_on.set()
        run = await applying
    await target.service.wait_for_idle()
    assert target.repository.publish_runs[run.id].status == PublishRunStatus.SUCCEEDED


@pytest.mark.parametrize("change", ["apply", "unpublish"])
async def test_a_process_that_was_still_alive_stops_before_it_saves_anything(
    target: Target, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """An operator confirmed too early, through another API instance."""

    await target.publish()
    start = await target.planned(change)
    other = copy.copy(target.service)
    other._active = set()
    reached, go_on = asyncio.Event(), asyncio.Event()
    load = target.service._load_gateway

    async def held(*args: Any) -> Any:
        reached.set()
        await go_on.wait()
        return await load(*args)

    monkeypatch.setattr(target.service, "_load_gateway", held)
    written = len(target.apim.writes)
    going = asyncio.ensure_future(start())
    await asyncio.wait_for(reached.wait(), timeout=10)
    owner = await target.holder()
    assert owner
    released = await target.recover(owner, by=other)
    before, runs = await target.stored(), set(target.repository.publish_runs)
    go_on.set()
    # It says why it stopped, and not that there was no lock left to release.
    with pytest.raises(ConflictError, match="write lock is no longer owned by this run"):
        await going
    await target.service.wait_for_idle()

    assert await target.stored() == before, "it isn't marked as applying"
    assert set(target.repository.publish_runs) == runs
    assert target.repository.publish_runs[owner] == released, "the release's record stays"
    assert len(target.apim.writes) == written and target.locks() == {}
    monkeypatch.setattr(target.service, "_load_gateway", load)
    assert (await target.finish(change)).status == PublishRunStatus.SUCCEEDED


@pytest.mark.parametrize("taken_for", ["publishrun", "mutation"])
async def test_a_release_that_was_cut_off_can_be_repeated(
    target: Target, monkeypatch: pytest.MonkeyPatch, taken_for: str
) -> None:
    """It saved its record and died before it let go. There's still nothing to deny in Azure."""

    await target.publish()
    owner = new_id(taken_for)
    await target.repository.acquire_publication_lock(target.actor.tenant_id, target.id, owner)
    before, written = await target.stored(), len(target.apim.writes)
    with monkeypatch.context() as patched:
        patched.setattr(
            target.repository, "release_publication_lock",
            keeps_run_locks(target.repository, only=target.id),
        )
        with pytest.raises(asyncio.CancelledError):
            await target.recover(owner)
    assert owner in target.repository.publish_runs and await target.holder() == owner

    released = await target.recover(owner)
    assert target.locks() == {} and target.repository.publish_runs[owner] == released
    assert unchanged(await target.stored()) == unchanged(before)
    assert len(target.apim.writes) == written


async def test_a_lock_on_a_publication_that_was_removed_can_be_released(
    target: Target, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its ID comes from its names, so publishing the same again would meet the lock."""

    await target.publish()
    start = await target.planned("apply")
    assert (await target.finish("unpublish")).status == PublishRunStatus.SUCCEEDED
    await target.service.delete(target.actor, target.id)
    written = len(target.apim.writes)
    with monkeypatch.context() as patched:
        patched.setattr(
            target.repository, "release_publication_lock", keeps_run_locks(target.repository)
        )
        with pytest.raises(asyncio.CancelledError):
            await start()
    owner = await target.holder()
    assert owner

    assert (await target.recover(owner, confirm=False)).errors == [NO_SAVED_RUN]
    assert await target.holder() == owner
    await target.recover(owner)
    assert target.locks() == {} and len(target.apim.writes) == written
    record = target.repository.publish_runs[owner]
    assert (record.publication_id, record.gateway_id) == (target.id, "")
    assert record.actor_object_id == target.actor.object_id


@pytest.mark.parametrize("kind", ["model", "mcp"])
async def test_the_same_can_be_published_again_after_the_release(
    kind: Kind, managed_model: Harness, managed_mcp: McpHarness
) -> None:
    if kind == "model":
        service, target_id = managed_model.service, managed_model.publication_id
        first = await service.get_publication(MODEL_ACTOR, target_id)

        async def create() -> str:
            return (await service.create(MODEL_ACTOR, PublicationCreate(
                gateway_id=first.gateway_id, model_endpoint_id=first.model_endpoint_id,
                deployment_name=first.deployment_name, enforcement=first.enforcement,
            ))).id

        target = Target("model", service, MODEL_ACTOR, managed_model.apim, create)
        target.id = target_id
    else:
        target = Target(
            "mcp", managed_mcp.service, MCP_ACTOR, managed_mcp.apim, managed_mcp.create
        )
        await target.publish()
        assert (await target.finish("apply")).status == PublishRunStatus.SUCCEEDED
    before = target.id
    assert (await target.finish("unpublish")).status == PublishRunStatus.SUCCEEDED
    await target.service.delete(target.actor, target.id)
    owner = new_id("publishrun")
    await target.repository.acquire_publication_lock(target.actor.tenant_id, target.id, owner)

    with pytest.raises(ConflictError, match="already running for this publication"):
        await target.publish()
    await target.recover(owner)
    await target.publish()
    assert target.id == before
    assert (await target.finish("apply")).status == PublishRunStatus.SUCCEEDED


async def test_any_other_lock_is_refused_as_before(target: Target) -> None:
    await target.publish()
    tenant = target.actor.tenant_id
    other = next(name for kind, name in RECORDS.items() if kind != target.kind)
    for item, owner in [
        (target.id, "deploymentrun_1"),
        # The service for another kind of publication has to say whether it's still running.
        (f"{other}_1", "publishrun_1"),
        # So does the one that holds a gateway's shared lock for an MCP server.
        ("mcp-metadata:gateway_1", "publishrun_1"),
    ]:
        await target.repository.acquire_publication_lock(tenant, item, owner)
        for confirm in (False, True):
            with pytest.raises(ConflictError, match="The retained lock has no matching"):
                await target.service.recover_interrupted(
                    target.actor, item, run_id=owner, confirm_quiesced=confirm
                )
        assert target.locks() == {item: owner}
        assert owner not in target.repository.publish_runs
        await target.repository.release_publication_lock(tenant, item, owner)


@pytest.mark.parametrize(("owner", "changes", "answer"), [
    ("publishrun_1", {}, True),
    ("mutation_1", {}, True),
    ("publishrun_1", {"plan_id": "plan_1"}, False),
    ("publishrun_1", {"target": "pool"}, False),
    ("publishrun_1", {"publication_id": "publication_2"}, False),
    ("deploymentrun_1", {}, False),
])
def test_only_the_record_of_an_earlier_release_counts_as_no_run(
    owner: str, changes: dict[str, str], answer: bool
) -> None:
    saved = PublishRun(id=owner, tenant_id="tenant", publication_id="publication_1",
                       gateway_id="gateway_1", plan_id="", plan_digest="")
    saved = saved.model_copy(update=changes)
    assert has_no_run(owner, saved, "model", "publication_1", on_record=True) is answer


@pytest.mark.parametrize("deleted", [False, True], ids=["inApim", "deletedFromApim"])
async def test_a_self_hosted_one_needs_no_proof_and_its_wait_goes_on(
    local: Local, clock: Clock, deleted: bool
) -> None:
    """Nothing was let in, so there's nothing to prove, and the quiet day doesn't start again."""

    await local.publish()
    if deleted:
        apim_of(local).delete_self_hosted("plant-edge")
    repository, tenant = local.service._repository, local.actor.tenant_id
    for reported in (False, True):
        if reported:
            await report_gone(local)
            clock.advance(hours=25)
        shown, row = await retirement(local)
        before, asked = await stored(local), len(apim_of(local).http_calls)
        owner = new_id("publishrun")
        await repository.acquire_publication_lock(tenant, local.publication_id, owner)
        await local.recover(owner)
        assert len(apim_of(local).http_calls) == asked, "API Management isn't even asked"
        assert unchanged(await stored(local)) == unchanged(before)
        after, row_after = await retirement(local)
        assert (after.ready_at, row_after) == (shown.ready_at, row)
    done = await local.unpublish()
    assert done.status == PublishRunStatus.SUCCEEDED, done.errors


async def test_the_retire_page_loads_after_a_release_was_cut_off(
    local: Local, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record it left has no plan, and Cosmos DB can't be asked for a plan without an ID."""

    await local.publish()
    clock.advance(minutes=1)
    await local.record(await local.measure())
    assert (await local.unpublish()).status == PublishRunStatus.SUCCEEDED
    repository, tenant = local.service._repository, local.actor.tenant_id
    owner = new_id("publishrun")
    await repository.acquire_publication_lock(tenant, local.publication_id, owner)
    look_up = repository.get_publish_plan

    async def needs_an_id(tenant_id: str, plan_id: str) -> Any:
        assert plan_id
        return await look_up(tenant_id, plan_id)

    monkeypatch.setattr(repository, "get_publish_plan", needs_an_id)
    with monkeypatch.context() as patched:
        patched.setattr(
            repository, "release_publication_lock",
            keeps_run_locks(repository, only=local.publication_id),
        )
        with pytest.raises(asyncio.CancelledError):
            await local.recover(owner)
    _, row = await retirement(local)
    assert (row.state, row.record_only) == ("running", False), "nothing is offered under the lock"
    await local.recover(owner)
    _, row = await retirement(local)
    assert (row.state, row.record_only) == ("notPublished", True)
