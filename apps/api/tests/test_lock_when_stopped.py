"""A job that's stopped doesn't leave the lock it was taking, or letting go of, behind.

A publication's lock never expires. A restart of the API, or a scheduled job's time limit, can stop
a job while the store is answering one of those two calls. Nobody could then change who can use that
model, not even to turn access off, until an operator had released the lock. Each test stops a job
inside such a call. Every gateway, service and person here is fictional.
"""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

import pytest
from mosaic_api.errors import ConflictError
from mosaic_api.model_deployments import DeploymentRecoveryRequest, deployment_lock_scope
from mosaic_api.services import model_access, model_deployments
from mosaic_api.services.model_access import (
    _LOCAL_MUTATIONS,
    even_if_stopped,
    local_mutation_active,
    publication_lock,
)
from test_model_deployments import ACTOR as DEPLOYER
from test_model_deployments import configuration, enable, estate
from test_pool_governed import governed
from test_self_hosted_fence import clock, edge, mcp
from test_unsaved_run_lock import Target, managed_mcp, managed_model, target
from test_unsaved_run_races import published

__all__ = [
    "clock", "edge", "estate", "governed", "managed_mcp", "managed_model", "mcp", "published",
    "target",
]
TAKE, LET_GO = "acquire_publication_lock", "release_publication_lock"


class Held:
    """A call to the store that waits, before the store has done it or before it has answered."""

    def __init__(self, call: Callable[..., Awaitable[Any]], when: str, nth: int = 1) -> None:
        self.call, self.when, self.nth = call, when, nth
        self.reached, self.go_on = asyncio.Event(), asyncio.Event()
        # With a real database, nobody knows whether a call that was cut off has been done.
        self.cut_off = False

    async def __call__(self, *args: Any) -> Any:
        self.nth -= 1
        if self.nth:
            return await self.call(*args)
        if self.when == "before":
            await self._wait()
            return await self.call(*args)
        answer = await self.call(*args)
        await self._wait()
        return answer

    async def _wait(self) -> None:
        self.reached.set()
        try:
            await self.go_on.wait()
        except asyncio.CancelledError:
            self.cut_off = True
            raise

    async def stop(self, running: asyncio.Future[Any], times: int = 1) -> None:
        await asyncio.wait_for(self.reached.wait(), timeout=10)
        for _ in range(times):
            running.cancel()
            await asyncio.sleep(0)
        self.go_on.set()

    async def stops(self, job: Coroutine[Any, Any, Any], times: int = 1) -> None:
        """Stop a job in the middle of the call. The stop has to arrive, once the call is done."""

        running = asyncio.ensure_future(job)
        await self.stop(running, times)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, timeout=10)
        assert not self.cut_off, "the call ran to its end"


def hold(
    patch: pytest.MonkeyPatch, store: Any, name: str, when: str, nth: int = 1
) -> Held:
    held = Held(getattr(store, name), when, nth)
    patch.setattr(store, name, held, raising=False)
    return held


class Logged(list[dict[str, Any]]):
    """What the two services log, however logging is set up.

    The app's setup lets a logger keep what it was first used with. If another test starts the app
    after that, structlog's own ``capture_logs`` doesn't see what the logger logs.
    """

    def __getattr__(self, _level: str) -> Callable[..., None]:
        return lambda event, **values: self.append({"event": event, **values})

    def of(self, event: str) -> list[dict[str, Any]]:
        return [entry for entry in self if entry["event"] == event]


@pytest.fixture
def logged(monkeypatch: pytest.MonkeyPatch) -> Logged:
    logged = Logged()
    monkeypatch.setattr(model_access, "logger", logged)
    monkeypatch.setattr(model_deployments, "logger", logged)
    return logged


async def change_access(target: Target, inside: Callable[[], None] = lambda: None) -> None:
    async with publication_lock(target.repository, target.actor.tenant_id, target.id):
        inside()


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("name", [TAKE, LET_GO])
@pytest.mark.parametrize("times", [1, 2])
async def test_a_stopped_change_of_access_leaves_no_lock(
    published: Target, monkeypatch: pytest.MonkeyPatch, name: str, when: str, times: int
) -> None:
    changed: list[bool] = []
    with monkeypatch.context() as patched:
        held = hold(patched, published.repository, name, when)
        await held.stops(change_access(published, lambda: changed.append(True)), times)
    assert published.locks() == {}
    assert changed == ([] if name == TAKE else [True]), "nothing starts after the stop"
    await change_access(published)


@pytest.mark.parametrize("name", [TAKE, LET_GO])
async def test_a_time_limit_is_still_a_time_limit(
    target: Target, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The scheduler tells a job that took too long from one that failed."""

    await target.publish()
    with monkeypatch.context() as patched:
        held = hold(patched, target.repository, name, "after" if name == TAKE else "before")
        asyncio.get_running_loop().call_later(0.1, held.go_on.set)
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.02):
                await change_access(target)
    assert target.locks() == {}


@pytest.mark.parametrize("change", ["apply", "unpublish"])
@pytest.mark.parametrize("when", ["before", "after"])
async def test_a_stopped_apply_or_unpublish_leaves_no_lock(
    target: Target, monkeypatch: pytest.MonkeyPatch, change: str, when: str
) -> None:
    await target.publish()
    start = await target.planned(change)
    before, runs = await target.stored(), set(target.repository.publish_runs)
    with monkeypatch.context() as patched:
        held = hold(patched, target.repository, TAKE, when)
        await held.stops(start())
    assert target.locks() == {} and not target.service._active
    assert await target.stored() == before and set(target.repository.publish_runs) == runs
    assert (await (await target.planned(change))()).id
    await target.service.wait_for_idle()


async def test_a_stop_while_the_shared_lock_of_mcp_servers_is_taken_leaves_neither(
    target: Target, monkeypatch: pytest.MonkeyPatch
) -> None:
    if target.kind != "mcp":
        pytest.skip("Only MCP servers share a lock")
    await target.publish()
    for change in ("apply", "unpublish"):
        start = await target.planned(change)
        with monkeypatch.context() as patched:
            held = hold(patched, target.repository, TAKE, "after", nth=2)
            await held.stops(start())
        assert target.locks() == {}


@pytest.mark.parametrize("change", ["apply", "unpublish"])
async def test_a_stop_while_a_refused_change_lets_go_leaves_no_lock(
    target: Target, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    await target.publish()
    start = await target.planned(change)

    async def refused(*_args: Any) -> None:
        raise ConflictError("The run wasn't saved.")

    with monkeypatch.context() as patched:
        patched.setattr(target.repository, "create_publish_run", refused)
        held = hold(patched, target.repository, LET_GO, "before")
        await held.stops(start())
    assert target.locks() == {}


@pytest.mark.parametrize("change", ["apply", "unpublish"])
@pytest.mark.parametrize("stopped", [False, True])
async def test_a_servers_own_lock_stays_while_the_shared_one_does(
    target: Target, monkeypatch: pytest.MonkeyPatch, logged: Logged, change: str, stopped: bool
) -> None:
    """Recovery finds the run by the server's own lock, and lets go of the shared one with it."""

    if target.kind != "mcp":
        pytest.skip("Only MCP servers share a lock")
    await target.publish()
    start, let_go = await target.planned(change), getattr(target.repository, LET_GO)

    async def refused(*_args: Any) -> None:
        raise ConflictError("The run wasn't saved.")

    async def unreachable(tenant: str, item: str, owner: str) -> None:
        if item != target.id:
            raise ConnectionError("The connection was closed.")
        await let_go(tenant, item, owner)

    with monkeypatch.context() as patched:
        patched.setattr(target.repository, "create_publish_run", refused)
        patched.setattr(target.repository, LET_GO, unreachable)
        if stopped:
            held = hold(patched, target.repository, LET_GO, "before")
            await held.stops(start())
        else:
            with pytest.raises(ConnectionError):
                await start()
    kept = target.locks()
    assert len(kept) == 2 and len(set(kept.values())) == 1, "both, for the same run"
    assert [entry["error_type"] for entry in logged.of("publication_lock_not_released")] == (
        ["ConnectionError"] if stopped else []
    )
    await target.recover(kept[target.id])
    assert target.locks() == {}


@pytest.mark.parametrize("stopped", [False, True])
async def test_a_second_recovery_is_refused_and_never_lets_go_of_the_firsts_shared_lock(
    target: Target, monkeypatch: pytest.MonkeyPatch, stopped: bool
) -> None:
    """Both take it for the same run, so its owner doesn't say which of them has it."""

    if target.kind != "mcp":
        pytest.skip("Only MCP servers share a lock")
    await target.publish()
    server, run_id = await target.stored(), "publishrun_recovered"
    with monkeypatch.context() as patched:
        held = hold(patched, target.repository, TAKE, "before")
        later = asyncio.ensure_future(target.service._acquire_metadata_lock(server, run_id))
        await asyncio.wait_for(held.reached.wait(), timeout=10)
        await target.service._acquire_metadata_lock(server, run_id)
        if stopped:
            await held.stop(later)
            with pytest.raises(asyncio.CancelledError):
                await later
        else:
            held.go_on.set()
            with pytest.raises(ConflictError, match="shared metadata write lock"):
                await later
    assert list(target.locks().values()) == [run_id]


@pytest.mark.parametrize("change", ["apply", "unpublish"])
@pytest.mark.parametrize("asked_again", [False, True])
async def test_a_shared_lock_whose_answer_was_lost_is_let_go_of(
    target: Target, monkeypatch: pytest.MonkeyPatch, change: str, asked_again: bool
) -> None:
    """Also if the store's client asked again, and the lock it had just saved refused it."""

    if target.kind != "mcp":
        pytest.skip("Only MCP servers share a lock")
    await target.publish()
    start, take = await target.planned(change), getattr(target.repository, TAKE)

    async def no_answer(tenant: str, item: str, owner: str) -> None:
        await take(tenant, item, owner)
        if item != target.id:
            if asked_again:
                await take(tenant, item, owner)
            raise ConnectionError("The connection was closed.")

    with monkeypatch.context() as patched:
        patched.setattr(target.repository, TAKE, no_answer)
        with pytest.raises(ConflictError if asked_again else ConnectionError):
            await start()
    assert target.locks() == {}


async def test_a_lock_whose_answer_was_lost_is_let_go_of(
    published: Target, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store saved the lock, and the connection failed before it could say so."""

    take = getattr(published.repository, TAKE)

    async def no_answer(*args: Any) -> None:
        await take(*args)
        raise ConnectionError("The connection was closed.")

    async def asked_twice(*args: Any) -> None:
        """The store's client does this if the first answer didn't arrive. The second is refused."""

        await take(*args)
        await take(*args)

    with monkeypatch.context() as patched:
        patched.setattr(published.repository, TAKE, no_answer, raising=False)
        with pytest.raises(ConnectionError):
            await change_access(published)
    assert published.locks() == {}
    changed: list[bool] = []
    with monkeypatch.context() as patched:
        patched.setattr(published.repository, TAKE, asked_twice, raising=False)
        await change_access(published, lambda: changed.append(True))
    assert changed and published.locks() == {}, "the lock is this change's own"


async def test_someone_elses_lock_is_never_let_go_of(
    published: Target, monkeypatch: pytest.MonkeyPatch
) -> None:
    await published.repository.acquire_publication_lock(
        published.actor.tenant_id, published.id, "publishrun_theirs"
    )
    with pytest.raises(ConflictError, match="already running"):
        await change_access(published)
    with monkeypatch.context() as patched:
        held = hold(patched, published.repository, TAKE, "before")
        await held.stops(published.service.apply(published.actor, published.id, "publishplan_any"))
    assert published.locks() == {published.id: "publishrun_theirs"}


async def test_a_lock_thats_being_taken_here_cant_be_recovered_from_under_it(
    target: Target, monkeypatch: pytest.MonkeyPatch
) -> None:
    await target.publish()
    with monkeypatch.context() as patched:
        held = hold(patched, target.repository, TAKE, "after")
        running = asyncio.ensure_future(change_access(target))
        await asyncio.wait_for(held.reached.wait(), timeout=10)
        owner = await target.holder()
        assert owner and local_mutation_active(owner)
        with pytest.raises(ConflictError, match="still has an active"):
            await target.recover(owner)
        held.go_on.set()
        await running
    assert target.locks() == {} and not local_mutation_active(owner)


@pytest.mark.parametrize("step", ["taking", "after", "twice"])
async def test_a_stopped_deployment_leaves_no_lock_and_says_that_nothing_was_sent(
    estate: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    fake, repository, gateways, _, service, endpoint = estate
    await enable(estate)
    plan = await service.plan(DEPLOYER, endpoint.id, configuration())
    create, asked = repository.create_model_deployment_run, 0

    async def created(*args: Any) -> Any:
        nonlocal asked
        asked = len(fake.requests)
        return await create(*args)

    with monkeypatch.context() as patched:
        patched.setattr(repository, "create_model_deployment_run", created)
        running = asyncio.ensure_future(service.apply(DEPLOYER, endpoint.id, plan.id))
        if step == "after":
            # The lock is taken, and the stop comes in the next step. That one may be cut off.
            await hold(patched, repository, "save_endpoint", "after").stop(running)
        else:
            taking = hold(patched, gateways, TAKE, "after")
            recording = hold(patched, repository, "save_model_deployment_run", "before")
            await taking.stop(running)
            if step == "twice":
                # Stopped again, while it records that it never started.
                await recording.stop(running)
            recording.go_on.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, timeout=10)
        assert step == "after" or not (taking.cut_off or recording.cut_off)
    assert len(fake.requests) == asked, "Azure wasn't even read"
    scope = deployment_lock_scope(endpoint)
    assert await gateways.get_publication_lock(DEPLOYER.tenant_id, scope) is None
    [run] = await service.list_runs(DEPLOYER, endpoint.id)
    assert run.status == "failed" and not run.write_attempted and not fake.writes
    assert run.error and "Nothing was sent to Azure" in run.error
    again = await service.plan(DEPLOYER, endpoint.id, configuration())
    started = await service.apply(DEPLOYER, endpoint.id, again.id)
    await asyncio.gather(*tuple(service._tasks))
    assert (await service.get_run(DEPLOYER, endpoint.id, started.id)).status == "succeeded"


async def test_a_stop_is_still_a_stop_if_the_lock_cant_be_let_go_of(
    target: Target, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store is gone by then. The lock stays, and an operator releases it as before."""

    await target.publish()

    async def unreachable(*_args: Any) -> None:
        raise ConnectionError("The connection was closed.")

    with monkeypatch.context() as patched:
        patched.setattr(target.repository, LET_GO, unreachable)
        held = hold(patched, target.repository, TAKE, "after")
        await held.stops(change_access(target))
    owner = target.locks()[target.id]
    assert owner.startswith("mutation_") and not local_mutation_active(owner)
    await target.recover(owner)
    assert target.locks() == {}


@pytest.mark.parametrize("letting_go", ["after taking", "at the end"])
async def test_a_second_stop_doesnt_hide_that_a_lock_was_kept(
    published: Target, monkeypatch: pytest.MonkeyPatch, logged: Logged, letting_go: str
) -> None:
    async def unreachable(*_args: Any) -> None:
        raise ConnectionError("The connection was closed.")

    with monkeypatch.context() as patched:
        patched.setattr(published.repository, LET_GO, unreachable)
        release = hold(patched, published.repository, LET_GO, "before")
        if letting_go == "after taking":
            taking = hold(patched, published.repository, TAKE, "after")
            running = asyncio.ensure_future(change_access(published))
            await taking.stop(running)
        else:
            running = asyncio.ensure_future(change_access(published))
        await release.stop(running)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, timeout=10)
    [kept] = logged.of("publication_lock_not_released")
    assert kept["error_type"] == "ConnectionError"
    assert {kept["item_id"]: kept["owner_id"]} == published.locks()


@pytest.mark.parametrize("stopped_again", [False, True])
async def test_a_deployment_whose_stop_cant_be_recorded_still_stops_and_can_be_recovered(
    estate: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch, logged: Logged, stopped_again: bool
) -> None:
    fake, repository, gateways, _, service, endpoint = estate
    await enable(estate)
    plan = await service.plan(DEPLOYER, endpoint.id, configuration())

    async def unreachable(*_args: Any) -> None:
        raise ConnectionError("The connection was closed.")

    with monkeypatch.context() as patched:
        patched.setattr(repository, "save_model_deployment_run", unreachable)
        recording = hold(patched, repository, "save_model_deployment_run", "before")
        held = hold(patched, repository, "save_endpoint", "after")
        running = asyncio.ensure_future(service.apply(DEPLOYER, endpoint.id, plan.id))
        await held.stop(running)
        if stopped_again:
            await recording.stop(running)
        recording.go_on.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, timeout=10)
    assert len(logged.of("model_deployment_stop_not_recorded")) == 1
    [run] = await service.list_runs(DEPLOYER, endpoint.id)
    scope = deployment_lock_scope(endpoint)
    assert await gateways.get_publication_lock(DEPLOYER.tenant_id, scope) == run.id
    confirmed = DeploymentRecoveryRequest(
        confirm_worker_stopped=True, confirm_no_pending_operation=True
    )
    await service.reconcile(DEPLOYER, endpoint.id, run.id, confirmed)
    assert await gateways.get_publication_lock(DEPLOYER.tenant_id, scope) is None
    assert not fake.writes


async def test_a_change_that_got_no_lock_isnt_noted_as_running_here(
    target: Target, monkeypatch: pytest.MonkeyPatch
) -> None:
    await target.publish()
    tenant, before = target.actor.tenant_id, set(_LOCAL_MUTATIONS)
    await target.repository.acquire_publication_lock(tenant, target.id, "publishrun_theirs")
    with pytest.raises(ConflictError, match="already running"):
        await change_access(target)
    assert before == _LOCAL_MUTATIONS
    await target.repository.release_publication_lock(tenant, target.id, "publishrun_theirs")

    async def unreachable(*_args: Any) -> None:
        raise ConnectionError("The connection was closed.")

    monkeypatch.setattr(target.repository, TAKE, unreachable)
    with pytest.raises(ConnectionError):
        await change_access(target)
    assert before == _LOCAL_MUTATIONS


async def test_a_call_that_has_nothing_to_wait_for_gives_no_other_job_a_turn() -> None:
    """Otherwise another change could get in between two steps that used to follow each other."""

    ran: list[str] = []

    async def other() -> None:
        ran.append("other")

    async def answers() -> str:
        return "answer"

    async def refuses() -> None:
        raise ConflictError("Someone else has it.")

    waiting = asyncio.ensure_future(other())
    assert await even_if_stopped(answers()) == "answer"
    with pytest.raises(ConflictError):
        await even_if_stopped(refuses())
    assert ran == []
    await waiting


async def test_work_that_fails_while_its_stopped_still_stops() -> None:
    go_on = asyncio.Event()

    async def fails() -> None:
        await go_on.wait()
        raise ConnectionError("The connection was closed.")

    running = asyncio.ensure_future(even_if_stopped(fails()))
    await asyncio.sleep(0)
    running.cancel()
    await asyncio.sleep(0)
    go_on.set()
    with pytest.raises(asyncio.CancelledError) as stopped:
        await running
    assert isinstance(stopped.value.__cause__, ConnectionError)
    with pytest.raises(ConnectionError):
        await even_if_stopped(fails())
