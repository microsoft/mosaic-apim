"""Whether a run was saved is settled by the save itself, not by looking for one (#266).

Releasing a lock says that nothing was written to API Management. A look isn't enough to say that:
another API instance can get an old answer, and the process can save its run right after it. So a
run and the record of a release are both saved only if nothing has their ID yet, and only one of
them can be. Each test runs in memory and on the Cosmos repository, over a double of its containers.
"""

import asyncio
import copy
from collections.abc import AsyncIterator, Callable
from copy import deepcopy
from typing import Any

import pytest
from mosaic_api.domain import AuditEvent, PublishRun, PublishRunStatus, new_id
from mosaic_api.errors import ConflictError
from mosaic_api.services.model_access import NO_SAVED_RUN, RELEASED_WITHOUT_A_RUN
from test_model_access_repositories import Container, Cosmos, gateway_repository
from test_pool_governed import governed
from test_self_hosted_fence import clock, edge, mcp
from test_unsaved_run_lock import (
    Target,
    keeps_run_locks,
    managed_mcp,
    managed_model,
    target,
)

__all__ = ["clock", "edge", "governed", "managed_mcp", "managed_model", "mcp", "target"]
CHANGED = "changed in the meantime"


class Items(Container):
    """The container double, with the writes and queries a whole change needs too."""

    async def upsert_item(self, body: dict[str, Any]) -> dict[str, Any]:
        self.items.pop((body["tenantId"], body["id"]), None)
        return await self.create_item(body)

    async def execute_item_batch(
        self, *, batch_operations: list[tuple[Any, ...]], partition_key: str
    ) -> list[dict[str, Any]]:
        known = [
            ("replace", (operation[1][0]["id"], operation[1][0]))
            if operation[0] == "upsert" and (partition_key, operation[1][0]["id"]) in self.items
            else ("create", *operation[1:]) if operation[0] == "upsert" else operation
            for operation in batch_operations
        ]
        return await super().execute_item_batch(
            batch_operations=known, partition_key=partition_key
        )

    async def query_items(
        self, *, query: str, parameters: list[dict[str, Any]], partition_key: str
    ) -> AsyncIterator[dict[str, Any]]:
        wanted = {item["name"].removeprefix("@"): item["value"] for item in parameters}
        for item in list(self.items.values()):
            if all(item.get(name) == value for name, value in wanted.items()):
                yield deepcopy(item)


class InCosmos:
    """Publications, runs and locks where Azure keeps them. The rest stays in memory."""

    def __init__(self, memory: Any) -> None:
        cosmos = Cosmos()
        cosmos.containers = {name: Items() for name in cosmos.containers}
        self.memory, self.cosmos = memory, gateway_repository(cosmos)
        self.desired, self.runs = cosmos.containers["desired"], cosmos.containers["sync"]

    def __getattr__(self, name: str) -> Any:
        ours = ("publication", "model_pool", "publish_run", "replace_published")
        return getattr(self.cosmos if any(part in name for part in ours) else self.memory, name)

    @property
    def publication_locks(self) -> dict[tuple[str, str], str]:
        return {
            (item["tenantId"], item["publicationId"]): item["ownerId"]
            for item in self.desired.items.values() if item["entityType"] == "publicationLock"
        }

    async def move(self) -> None:
        for records in ("publications", "mcp_publications", "model_pools"):
            for record in getattr(self.memory, records).values():
                await self.desired.upsert_item(self.cosmos._document(record))
        for run in self.memory.publish_runs.values():
            await self.runs.upsert_item(self.cosmos._document(run))
        assert not self.memory.publication_locks


@pytest.fixture(params=["memory", "cosmos"])
async def published(request: pytest.FixtureRequest, target: Target) -> Target:
    """Something published, in one store or the other."""

    await target.publish()
    if request.param == "cosmos":
        store = InCosmos(target.repository)
        await store.move()
        target.service._repository = target.repository = store
    return target


class View:
    """The store as one API instance sees it, with some of its calls replaced."""

    def __init__(self, store: Any, **calls: Callable[..., Any]) -> None:
        self._store = store
        self.__dict__.update(calls)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)


def instance(target: Target, **calls: Callable[..., Any]) -> Any:
    """Another API instance on the same store. It doesn't know what this one is working on."""

    other = copy.copy(target.service)
    other._active, other._repository = set(), View(target.repository, **calls)
    return other


def answers_late(target: Target, times: int) -> Callable[..., Any]:
    """Say that there's no run that many times first, as a read that lags behind does."""

    left = [None] * times

    async def get_publish_run(tenant: str, run_id: str) -> Any:
        return left.pop() if left else await target.repository.get_publish_run(tenant, run_id)

    return get_publish_run


async def saved_run(target: Target, run_id: str) -> PublishRun:
    run: PublishRun | None = await target.repository.get_publish_run(
        target.actor.tenant_id, run_id
    )
    assert run is not None
    return run


async def dies_after_its_run_is_saved(
    target: Target, monkeypatch: pytest.MonkeyPatch, change: str
) -> PublishRun:
    start, save = await target.planned(change), target.repository.create_publish_run

    async def saves_and_dies(run: PublishRun) -> None:
        assert await save(run)
        raise asyncio.CancelledError

    with monkeypatch.context() as patched:
        patched.setattr(target.repository, "create_publish_run", saves_and_dies)
        patched.setattr(
            target.repository, "release_publication_lock", keeps_run_locks(target.repository)
        )
        with pytest.raises(asyncio.CancelledError):
            await start()
    owner = await target.holder()
    assert owner
    return await saved_run(target, owner)


@pytest.mark.parametrize("reads_too_old", [1, 2])
@pytest.mark.parametrize("change", ["apply", "unpublish"])
async def test_a_release_that_meets_a_saved_run_is_refused(
    published: Target, monkeypatch: pytest.MonkeyPatch, change: str, reads_too_old: int
) -> None:
    """Recovery saw no run, because its read was old, and told the operator nothing was written.

    They confirmed that, and not that the run's Azure operations have ended. So the run isn't
    recovered until they've been shown it.
    """

    run = await dies_after_its_run_is_saved(published, monkeypatch, change)
    before, locks = await published.stored(), published.locks()
    written = len(published.apim.writes)
    late = instance(published, get_publish_run=answers_late(published, reads_too_old))
    with pytest.raises(ConflictError, match="A run was saved for this lock after all"):
        await published.recover(run.id, by=late)
    assert await saved_run(published, run.id) == run, "its journal is still there"
    assert await published.stored() == before and published.locks() == locks
    assert len(published.apim.writes) == written, "nobody's access was changed"
    assert not published.audited("unsavedRunRecovered")

    shown = await published.recover(run.id, confirm=False)
    assert shown == run and shown.plan_id and shown.errors != [NO_SAVED_RUN]
    recovered = await published.recover(run.id)
    assert recovered.plan_id == run.plan_id and recovered.errors != [RELEASED_WITHOUT_A_RUN]
    assert (await published.stored()).access_state != "applied", "it was closed, as for any run"
    assert published.locks() == {} and not published.audited("unsavedRunRecovered")


@pytest.mark.parametrize("change", ["apply", "unpublish"])
async def test_a_release_that_was_saved_first_stops_the_run(
    published: Target, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """An operator confirmed too early, right between the last check and the save."""

    start, save = await published.planned(change), published.repository.create_publish_run
    other, released = instance(published), []

    async def released_just_before(run: PublishRun) -> bool:
        if run.plan_id and not released:
            released.append(await published.recover(run.id, by=other))
            released.append(await published.stored())
        return bool(await save(run))

    monkeypatch.setattr(published.repository, "create_publish_run", released_just_before)
    written = len(published.apim.writes)
    with pytest.raises(ConflictError, match="An operator released this lock before the run"):
        await start()
    await published.service.wait_for_idle()

    record, publication = released
    kept = await saved_run(published, record.id)
    assert kept.model_dump() == record.model_dump() and not record.plan_id
    assert await published.stored() == publication, "it isn't marked as applying"
    assert len(published.apim.writes) == written and published.locks() == {}
    assert (await published.finish(change)).status == PublishRunStatus.SUCCEEDED


async def test_the_stopped_process_may_let_go_before_the_release_does(
    published: Target, monkeypatch: pytest.MonkeyPatch
) -> None:
    start, save = await published.planned("apply"), published.repository.create_publish_run
    recorded, go_on = asyncio.Event(), asyncio.Event()

    async def waits(*args: Any, **kwargs: Any) -> None:
        recorded.set()
        await go_on.wait()
        await published.repository.replace_published(*args, **kwargs)

    other, releasing = instance(published, replace_published=waits), []

    async def after_the_record(run: PublishRun) -> bool:
        if run.plan_id:
            releasing.append(asyncio.ensure_future(published.recover(run.id, by=other)))
            await asyncio.wait_for(recorded.wait(), timeout=10)
        return bool(await save(run))

    with monkeypatch.context() as patched:
        patched.setattr(published.repository, "create_publish_run", after_the_record)
        with pytest.raises(ConflictError, match="An operator released this lock before the run"):
            await start()
    assert published.locks() == {}
    go_on.set()
    [release] = releasing
    assert (await release).errors == [RELEASED_WITHOUT_A_RUN], "the lock is free, so it's done"
    assert (await published.finish("apply")).status == PublishRunStatus.SUCCEEDED


@pytest.mark.parametrize("taken_for", ["publishrun", "mutation"])
async def test_a_slower_recovery_never_writes_over_a_newer_change(
    published: Target, taken_for: str
) -> None:
    """Both read the same publication. One released the lock, and then somebody changed it."""

    owner = new_id(taken_for)
    await published.repository.acquire_publication_lock(
        published.actor.tenant_id, published.id, owner
    )
    has_read, go_on = asyncio.Event(), asyncio.Event()

    async def waits(record: PublishRun) -> bool:
        has_read.set()
        await go_on.wait()
        return bool(await published.repository.create_publish_run(record))

    slower = asyncio.ensure_future(
        published.recover(owner, by=instance(published, create_publish_run=waits))
    )
    await asyncio.wait_for(has_read.wait(), timeout=10)
    await published.recover(owner)
    assert (await published.finish("apply")).status == PublishRunStatus.SUCCEEDED
    newer = await published.stored()
    go_on.set()
    with pytest.raises(ConflictError, match=CHANGED):
        await slower
    assert await published.stored() == newer and published.locks() == {}


async def test_a_recovery_that_reads_a_newer_change_leaves_it_alone(published: Target) -> None:
    """The lock was released, and a change made, just before it read the publication."""

    owner = new_id("publishrun")
    await published.repository.acquire_publication_lock(
        published.actor.tenant_id, published.id, owner
    )
    name = {"model": "get_publication", "mcp": "get_mcp_publication", "pool": "get_model_pool"}
    newer = []

    async def reads_after_a_change(tenant: str, item_id: str) -> Any:
        await published.recover(owner)
        assert (await published.finish("apply")).status == PublishRunStatus.SUCCEEDED
        newer.append(await published.stored())
        return newer[0]

    late = instance(published, **{name[published.kind]: reads_after_a_change})
    with pytest.raises(ConflictError, match="Recovery must name the exact run"):
        await published.recover(owner, by=late)
    assert [await published.stored()] == newer


async def test_a_run_finds_its_own_save_when_it_was_sent_twice(
    published: Target, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cosmos DB's client sends a save again after a 503, even if the first one had arrived."""

    save = published.repository.create_publish_run

    async def sent_twice(run: PublishRun) -> bool:
        await save(run)
        return bool(await save(run))

    monkeypatch.setattr(published.repository, "create_publish_run", sent_twice)
    assert (await published.finish("apply")).status == PublishRunStatus.SUCCEEDED


@pytest.mark.parametrize("change", ["apply", "unpublish"])
async def test_which_earlier_plan_still_runs_after_a_release(
    published: Target, change: str
) -> None:
    """Nothing runs without naming a plan. An earlier one only runs if it still says the same."""

    earlier = await published.planned(change)
    owner = new_id("publishrun")
    await published.repository.acquire_publication_lock(
        published.actor.tenant_id, published.id, owner
    )
    await published.recover(owner)
    with pytest.raises(ConflictError, match=r"^(Plan this|Review what)"):
        await getattr(published.service, change)(published.actor, published.id, None)
    if change == "apply" and published.kind != "model":
        with pytest.raises(ConflictError, match=r"not the latest plan|out of date"):
            await earlier()
        return
    current = await published.stored()
    changed = (
        {"resources": current.resources[:-1]} if change == "unpublish"
        else {"display_name": "Another name"}
    )
    record = getattr(published.repository, {
        "model": "record_publication_state", "mcp": "record_mcp_publication_state",
        "pool": "record_model_pool_state",
    }[published.kind])
    await record(current.model_copy(update=changed))
    with pytest.raises(ConflictError, match="changed after"):
        await earlier()
    await record(current)
    run = await earlier()
    await published.service.wait_for_idle()
    assert (await saved_run(published, run.id)).status == PublishRunStatus.SUCCEEDED


async def test_an_update_goes_only_to_the_version_that_was_read(published: Target) -> None:
    store, read = published.repository, await published.stored()

    def event(action: str) -> AuditEvent:
        return AuditEvent(
            id=new_id("audit"), tenant_id=read.tenant_id, action=action,
            resource_type="publication", resource_id=read.id, actor_object_id="actor",
        )

    renamed = read.model_copy(update={"display_name": "Renamed"})
    await store.replace_published(renamed, event("first"), expected=read)
    newer = await published.stored()
    assert newer.display_name == "Renamed"
    with pytest.raises(ConflictError, match=CHANGED):
        await store.replace_published(read, event("stale"), expected=read)
    assert await published.stored() == newer
    records = {"model": "publication", "mcp": "mcp_publication", "pool": "model_pool"}
    await getattr(store, f"delete_{records[published.kind]}")(newer, event("removed"))
    with pytest.raises(ConflictError, match=CHANGED):
        await store.replace_published(newer, event("gone"), expected=newer)
    lookup = getattr(store, f"get_{records[published.kind]}")
    assert await lookup(read.tenant_id, read.id) is None, "it isn't brought back"
