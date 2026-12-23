"""One proof run at a time on a gateway, against the fake API Management.

The fake refuses a create-only write of a marker that's there, as API Management does with a
publication's binding. It isn't evidence about a real gateway.
"""

import argparse
import asyncio
import importlib
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from apim_double import CONTRIBUTOR_PERMISSIONS, RESOURCE_ID, FakeApim
from azure.core.exceptions import ClientAuthenticationError
from conftest import build_arm_client
from mosaic_api.domain import ApimResourceId

# The pytest console entry point doesn't put the repository root on sys.path.
sys.path.append(str(Path(__file__).parents[3]))
guard_module = importlib.import_module("scripts.proof_guard")

PATH = f"namedValues/{guard_module.MARKER}"
FIRST, SECOND = "0a1b2c3d", "ffffffff"


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard_module, "WAIT_SECONDS", 0)


@pytest.fixture
def apim() -> FakeApim:
    return FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)


def guard(apim: FakeApim, run: str = FIRST, what: str = "a_script") -> Any:
    return guard_module.RunGuard(
        build_arm_client(apim), ApimResourceId.parse(RESOURCE_ID), run, what
    )


async def nothing() -> None:
    return None


async def removed() -> list[str]:
    return []


async def test_only_one_of_two_runs_that_start_together_gets_the_gateway(apim: FakeApim) -> None:
    runs = [guard(apim, FIRST), guard(apim, SECOND, "another_script")]

    results = await asyncio.gather(*(run.start(nothing) for run in runs), return_exceptions=True)

    [refused] = [result for result in results if result is not None]
    assert isinstance(refused, guard_module.GatewayBusy)
    winner = runs[results.index(None)]
    assert await winner.is_held()
    assert winner.run in str(refused) and "Nothing was changed" in str(refused)


async def test_a_finished_run_leaves_the_gateway_free(apim: FakeApim) -> None:
    run = guard(apim)
    await run.start(nothing)

    assert await run.finish(removed) == []

    assert PATH not in apim.written
    await guard(apim, SECOND).require_free()


async def test_what_is_left_keeps_the_gateway_until_that_run_is_cleaned_up(apim: FakeApim) -> None:
    run = guard(apim)
    await run.start(nothing)

    async def left() -> list[str]:
        return ["API stuck"]

    assert await run.finish(left) == ["API stuck"]

    with pytest.raises(guard_module.GatewayBusy, match=FIRST):
        await guard(apim, SECOND).take()
    with pytest.raises(guard_module.GatewayBusy, match=FIRST):
        await guard(apim, SECOND).take_over()
    again = guard(apim)
    await again.take_over()
    assert await again.finish(removed) == []
    assert PATH not in apim.written


async def test_a_cleanup_holds_the_gateway_even_if_the_marker_was_lost(apim: FakeApim) -> None:
    cleanup = guard(apim)

    await cleanup.take_over()

    with pytest.raises(guard_module.GatewayBusy):
        await guard(apim, SECOND).take()
    assert await cleanup.finish(removed) == []


async def test_leftovers_of_another_run_stop_it_and_are_not_touched(apim: FakeApim) -> None:
    async def found() -> None:
        raise RuntimeError("Another run's items are here.")

    with pytest.raises(RuntimeError, match="Another run's items"):
        await guard(apim).start(found)

    # Its own marker is all it removes.
    assert apim.writes == [("PUT", PATH), ("DELETE", PATH)]


@pytest.mark.parametrize("own_names", [False, True])
async def test_a_run_that_lost_the_marker_removes_only_items_with_its_own_names(
    apim: FakeApim, own_names: bool
) -> None:
    run = guard(apim)
    await run.start(nothing)
    apim.written[PATH]["properties"]["value"] = f"{SECOND} another_script now"
    calls = []

    async def remove() -> list[str]:
        calls.append(1)
        return []

    left = await run.finish(remove, own_names=own_names)

    assert bool(calls) is own_names and bool(left) is not own_names
    # Removing its own items doesn't make up for it.
    assert run.lost
    # The other run's marker stays.
    assert PATH in apim.written


async def test_a_lost_answer_is_settled_by_whose_marker_is_there(apim: FakeApim) -> None:
    def answer_lost(request: httpx.Request) -> httpx.Response:
        response = apim.handler(request)
        if request.method == "PUT":
            raise httpx.ReadTimeout("no answer")
        return response

    run = guard(apim)
    run._arm._client = httpx.AsyncClient(transport=httpx.MockTransport(answer_lost))

    await run.take()

    assert await run.is_held()
    # It's never sent twice: a second create would look like another run's marker.
    assert apim.writes == [("PUT", PATH)]


async def test_a_delete_whose_answer_was_lost_is_not_a_lost_gateway(apim: FakeApim) -> None:
    """The delete landed, its answer was lost, and another run took the gateway in between."""

    run = guard(apim)
    await run.start(nothing)
    theirs = {"properties": {"value": f"{SECOND} another_script now"}}

    def answer_lost(request: httpx.Request) -> httpx.Response:
        response = apim.handler(request)
        if request.method == "DELETE" and PATH not in apim.written:
            apim.seed(PATH, theirs)
            raise httpx.ReadTimeout("no answer")
        return response

    run._arm._client = httpx.AsyncClient(transport=httpx.MockTransport(answer_lost))

    assert await run.finish(removed) == []

    assert apim.written[PATH] == theirs
    # It held the gateway until it let go.
    assert not run.lost


@pytest.mark.parametrize("theirs", [{"properties": {"value": f"{SECOND} another now"}}, None])
async def test_a_marker_that_changes_before_the_delete_lands_is_a_lost_gateway(
    apim: FakeApim, theirs: dict[str, Any] | None
) -> None:
    """It was this run's when it was read, and another's or gone when the delete arrived."""

    run = guard(apim)
    await run.start(nothing)

    def changed_first(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            apim.written.pop(PATH, None)
            if not theirs:
                return httpx.Response(404)
            apim.seed(PATH, theirs)
        return apim.handler(request)

    run._arm._client = httpx.AsyncClient(transport=httpx.MockTransport(changed_first))

    assert await run.finish(removed, own_names=True) == []

    assert run.lost and apim.written.get(PATH) == theirs


async def test_a_delete_answered_204_let_the_gateway_go(apim: FakeApim) -> None:
    """Microsoft's contract lists 204 as a successful delete of a named value."""

    run = guard(apim)
    await run.start(nothing)

    def no_content(request: httpx.Request) -> httpx.Response:
        response = apim.handler(request)
        return httpx.Response(204) if request.method == "DELETE" else response

    run._arm._client = httpx.AsyncClient(transport=httpx.MockTransport(no_content))

    assert await run.finish(removed) == []

    assert not run.lost and PATH not in apim.written


async def test_a_refused_delete_is_not_tried_on_a_newer_marker(apim: FakeApim) -> None:
    """The newer one has the same ID and script, but this run didn't write it."""

    run = guard(apim)
    await run.start(nothing)
    newer = {"properties": {"value": f"{FIRST} a_script later"}}
    deletes = []

    def replaced_first(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            deletes.append(request)
            apim.seed(PATH, newer)
        return apim.handler(request)

    run._arm._client = httpx.AsyncClient(transport=httpx.MockTransport(replaced_first))

    assert await run.finish(removed, own_names=True) == [f"named value {guard_module.MARKER}"]

    assert run.lost and len(deletes) == 1 and apim.written[PATH] == newer


async def test_a_loss_is_not_forgotten_when_the_marker_can_be_read_again(apim: FakeApim) -> None:
    run = guard(apim)
    await run.start(nothing)
    run.lost = True

    assert await run.finish(removed, own_names=True) == []

    assert run.lost and PATH not in apim.written


async def test_an_accepted_create_does_not_depend_on_its_poll(apim: FakeApim) -> None:
    run = guard(apim)

    def poll_refused(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/poll"):
            return httpx.Response(403)
        response = apim.handler(request)
        if request.method == "PUT":
            response.headers["Azure-AsyncOperation"] = f"https://{request.url.host}/poll"
        return response

    run._arm._client = httpx.AsyncClient(transport=httpx.MockTransport(poll_refused))

    await run.start(nothing)

    assert await run.finish(removed) == []
    assert not run.lost and PATH not in apim.written


@pytest.mark.parametrize("phase", ["token", "connection"])
async def test_a_write_that_was_never_sent_did_nothing(
    apim: FakeApim, phase: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = guard(apim)
    write_once = run._arm.write_once

    async def unsent(method: str, *args: Any, **options: Any) -> Any:
        async def no_token(*_scopes: str) -> None:
            raise ClientAuthenticationError("no token")

        def no_connection(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no connection")

        with monkeypatch.context() as patch:
            if phase == "token":
                patch.setattr(run._arm._credential, "get_token", no_token)
            else:
                client = httpx.AsyncClient(transport=httpx.MockTransport(no_connection))
                patch.setattr(run._arm, "_client", client)
            try:
                return await write_once(method, *args, **options)
            finally:
                if method == "DELETE":
                    # Somebody else removes the marker before the next look.
                    apim.written.pop(PATH, None)

    # A marker with the same ID can't be this run's, because its create was never sent.
    await guard(apim).take()
    with monkeypatch.context() as patch:
        patch.setattr(run._arm, "write_once", unsent)
        with pytest.raises(guard_module.GatewayBusy, match=f"in use by run {FIRST}"):
            await run.take()
    apim.written.pop(PATH)

    await run.start(nothing)
    monkeypatch.setattr(run._arm, "write_once", unsent)
    assert await run.finish(removed, own_names=True) == []
    assert run.lost


async def test_a_refused_create_is_another_run_even_with_the_same_id(apim: FakeApim) -> None:
    await guard(apim).take()

    with pytest.raises(guard_module.GatewayBusy, match=f"in use by run {FIRST}"):
        await guard(apim).take()


@pytest.mark.parametrize("what", sorted(guard_module.CLEANUPS))
async def test_a_busy_gateway_says_how_to_clean_up(apim: FakeApim, what: str) -> None:
    await guard(apim, what=what).take()

    with pytest.raises(guard_module.GatewayBusy) as busy:
        await guard(apim, SECOND).require_free()

    command = str(busy.value).rsplit("with ", 1)[1].rstrip(".")
    script, *options = command.split()
    module = importlib.import_module(f"scripts.{script.removesuffix('.py')}")
    # The advice is a command that script takes, with this run's ID.
    args = module.parse(["--gateway", RESOURCE_ID, *options])
    assert FIRST in vars(args).values()


async def test_a_marker_that_goes_during_the_removal_is_a_lost_gateway(apim: FakeApim) -> None:
    async def remove() -> list[str]:
        apim.written.pop(PATH, None)
        return []

    for own_names in (True, False):
        run = guard(apim)
        await run.start(nothing)
        left = await run.finish(remove, own_names=own_names)
        assert run.lost and bool(left) is not own_names


async def test_a_marker_that_could_not_be_read_for_a_while_is_still_removed(apim: FakeApim) -> None:
    run = guard(apim)
    await run.start(nothing)
    apim.persistent_failures[PATH] = 403

    async def remove() -> list[str]:
        apim.persistent_failures.clear()
        return []

    assert await run.finish(remove, own_names=True) == []

    # It can't vouch for the time it couldn't read, but it blocks nobody.
    assert run.lost and PATH not in apim.written


async def test_a_cleanup_by_the_wrong_script_is_refused(apim: FakeApim) -> None:
    await guard(apim, what="measure_body_size").take()

    with pytest.raises(guard_module.GatewayBusy, match="of measure_body_size"):
        await guard(apim, what="verify_compatible_chat").take_over()
    assert PATH in apim.written

    # This one has the same names for its items, so it can.
    cleanup = guard_module.RunGuard(
        build_arm_client(apim), ApimResourceId.parse(RESOURCE_ID), FIRST, "verify_pool_body",
        also=("measure_body_size",),
    )
    await cleanup.take_over()
    assert await cleanup.finish(removed) == []
    assert PATH not in apim.written


async def test_a_marker_that_cannot_be_made_stops_the_run(apim: FakeApim) -> None:
    apim.fail_write(PATH, 403)

    with pytest.raises(guard_module.GatewayBusy, match=f"clean up after run {FIRST}"):
        await guard(apim).take()


async def test_a_marker_that_was_written_over_stops_the_run(apim: FakeApim) -> None:
    apim.create_outcomes[PATH] = 200

    with pytest.raises(guard_module.GatewayBusy, match="wrote over the marker"):
        await guard(apim).take()


async def test_a_marker_nobody_can_read_still_holds_the_gateway(apim: FakeApim) -> None:
    apim.seed(PATH, {"properties": {"displayName": guard_module.MARKER, "value": "by hand"}})

    with pytest.raises(guard_module.GatewayBusy, match="doesn't say which run"):
        await guard(apim).require_free()
    with pytest.raises(guard_module.GatewayBusy):
        await guard(apim).take_over()


async def test_a_read_that_fails_once_does_not_leave_items_behind(apim: FakeApim) -> None:
    """Signing in timed out during the removal of the first real run."""

    run = guard(apim)
    await run.start(nothing)
    apim.fail_once(PATH, 403)

    assert await run.finish(removed) == []
    assert PATH not in apim.written


async def test_a_marker_that_will_not_go_is_named(apim: FakeApim) -> None:
    run = guard(apim)
    await run.start(nothing)
    apim.fail_delete(PATH, 409)

    assert await run.finish(removed) == [f"named value {guard_module.MARKER}"]


@pytest.mark.parametrize("text", ["", "0a1b2c3", "0A1B2C3D", "mosaic-proof"])
def test_a_run_id_is_eight_characters(text: str) -> None:
    assert guard_module.run_id(guard_module.new_run())
    with pytest.raises(argparse.ArgumentTypeError):
        guard_module.run_id(text)
