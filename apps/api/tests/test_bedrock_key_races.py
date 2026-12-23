"""Two things happening to one Bedrock key at the same moment, and a process that stops halfway.

Each race is held open on purpose: one action waits inside AWS or Key Vault until the other one has
finished, so the two really overlap.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import httpx
import pytest
from mosaic_api.bedrock_key_lifecycle import (
    BedrockKeyRecord,
    BedrockKeyStatus,
    KeyOrigin,
    RenewalSwitch,
)
from mosaic_api.domain import AuditEvent, ModelEndpoint
from mosaic_api.errors import ConflictError, DomainError, UpstreamError
from mosaic_api.integrations.mcp.credentials import SecretVersion
from test_bedrock_keys import (
    ACTOR,
    LONG_TERM_KEY,
    ROLE,
    START,
    TENANT,
    World,
    short_term,
    world,  # noqa: F401 - a fixture
)

EAST = "endpoint-east"


class Held:
    """Stops the first caller at a point until it's let go, and says when it got there."""

    def __init__(self) -> None:
        self.arrived = asyncio.Event()
        self.released = asyncio.Event()

    async def wait(self) -> None:
        if not self.arrived.is_set():
            self.arrived.set()
            await self.released.wait()


def hold_sign_in(world: World) -> Held:  # noqa: F811
    held, answer = Held(), world.aws.handler

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host.startswith("sts."):
            await held.wait()
        return answer(request)

    world.http._transport = httpx.MockTransport(handler)
    return held


async def during(
    held: Held, slow: Awaitable[Any], meanwhile: Callable[[], Awaitable[Any]]
) -> Any:
    """Run ``meanwhile`` while ``slow`` is held, then let it go. Returns its result or error."""

    task = asyncio.ensure_future(slow)
    arrived = asyncio.ensure_future(held.arrived.wait())
    await asyncio.wait({task, arrived}, return_when=asyncio.FIRST_COMPLETED)
    arrived.cancel()
    await meanwhile()
    held.released.set()
    [result] = await asyncio.gather(task, return_exceptions=True)
    return result


async def endpoint_of(world: World) -> ModelEndpoint:  # noqa: F811
    endpoint = await world.endpoints.get_endpoint(TENANT, EAST)
    assert endpoint is not None
    return endpoint


class TestTurningRenewalOff:
    async def test_it_stops_a_renewal_that_is_waiting_on_aws(self, world: World) -> None:  # noqa: F811
        await world.renewing()
        world.clock.forward(hours=6)
        held = hold_sign_in(world)
        await during(
            held, world.service.run_once(), lambda: world.service.turn_off(ACTOR, EAST)
        )
        assert held.arrived.is_set()
        assert world.vault.made_by_mosaic == 1
        view = await world.view()
        assert (view.renewal, view.failure) == (RenewalSwitch.OFF, None)

    async def test_it_stops_a_turning_on_that_is_waiting_on_aws(self, world: World) -> None:  # noqa: F811
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        held = hold_sign_in(world)
        result = await during(
            held, world.service.turn_on(ACTOR, EAST, ROLE),
            lambda: world.service.turn_off(ACTOR, EAST),
        )
        assert held.arrived.is_set()
        assert isinstance(result, DomainError)
        assert world.vault.made_by_mosaic == 0
        assert (await world.view()).renewal == RenewalSwitch.OFF

    async def test_a_renewal_with_the_old_role_loses_to_a_new_one(self, world: World) -> None:  # noqa: F811
        await world.renewing()
        world.clock.forward(hours=6)
        held = hold_sign_in(world)
        other = ROLE.replace("mosaic-bedrock-keys", "second-role")
        await during(
            held, world.service.run_once(), lambda: world.service.turn_on(ACTOR, EAST, other)
        )
        view = await world.view()
        assert view.role_arn == other
        # The first key, and the one made with the new role. Nothing from the overtaken attempt.
        assert world.vault.made_by_mosaic == 2


class TestAKeySomeonePastes:
    async def test_it_is_kept_when_mosaic_never_saw_the_one_before(self, world: World) -> None:  # noqa: F811
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        world.vault.read_error = UpstreamError("down")
        pasted = short_term(world.clock)

        async def recover_and_paste() -> None:
            world.vault.read_error = None
            world.vault.paste(pasted)

        result = await during(
            hold_sign_in(world), world.service.turn_on(ACTOR, EAST, ROLE), recover_and_paste
        )
        assert isinstance(result, DomainError)
        assert world.vault.made_by_mosaic == 0

    async def test_it_is_kept_when_the_last_write_was_never_read_back(self, world: World) -> None:  # noqa: F811
        await world.renewing()
        record = await world.record()
        assert record.key is not None
        await world.endpoints.save_bedrock_key(record.model_copy(
            update={"key": record.key.model_copy(update={"version": None})}
        ))
        world.clock.forward(hours=6)
        world.vault.read_error = UpstreamError("down")
        pasted = short_term(world.clock)

        async def recover_and_paste() -> None:
            world.vault.read_error = None
            world.vault.paste(pasted)

        await during(hold_sign_in(world), world.service.run_once(), recover_and_paste)
        # Counted, not compared: two keys made in the same second from one session are the same.
        assert world.vault.made_by_mosaic == 1
        assert not world.vault.versions[-1].tags

    async def test_an_older_attempts_failure_doesnt_stick_to_it(self, world: World) -> None:  # noqa: F811
        await world.renewing()
        endpoint = await endpoint_of(world)
        world.clock.forward(hours=6)
        world.aws.sts_error = (403, "AccessDenied")
        held = hold_sign_in(world)

        async def paste() -> None:
            world.vault.paste(LONG_TERM_KEY)
            await world.service.key_changed(endpoint)

        await during(held, world.service.run_once(), paste)
        assert held.arrived.is_set()
        assert (await world.view()).failure is None
        # A key that doesn't say when it ends is a person's choice, so nothing replaces it.
        world.aws.sts_error = None
        for _ in range(3):
            world.clock.forward(hours=1)
            await world.service.run_once()
        assert world.vault.made_by_mosaic == 1

    async def test_a_failed_request_to_replace_it_isnt_repeated(self, world: World) -> None:  # noqa: F811
        await world.renewing()
        world.vault.paste(LONG_TERM_KEY)
        world.aws.sts_error = (403, "AccessDenied")
        view = await world.service.renew_now(ACTOR, EAST)
        assert view.failure.code == "AccessDenied"
        assert view.status == BedrockKeyStatus.EXPIRY_UNKNOWN
        world.aws.sts_error = None
        for _ in range(3):
            world.clock.forward(hours=1)
            await world.service.run_once()
        assert world.vault.made_by_mosaic == 1

    async def test_a_slow_look_at_the_key_before_it_doesnt_bring_that_one_back(
        self, world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        await world.add()
        world.vault.paste(short_term(world.clock, hours=5))
        endpoint = await endpoint_of(world)
        held, read = Held(), world.vault.read_version

        async def slow(uri: str) -> SecretVersion:
            found = await read(uri)
            await held.wait()
            return found

        monkeypatch.setattr(world.vault, "read_version", slow)
        # The service was given the method itself, so it's built again to read through this one.
        world.service = world.start()

        async def paste() -> None:
            world.clock.forward(minutes=1)
            world.vault.paste(short_term(world.clock))
            await world.service.key_changed(endpoint)

        await during(held, world.service.run_once(), paste)
        assert held.arrived.is_set()
        record = await world.record()
        assert record.key is not None
        assert record.key.version == "version-2"
        assert record.key.expires_at == START + timedelta(hours=12, minutes=1)


class TestStoppingHalfway:
    async def test_turning_on_finishes_after_a_restart(
        self, world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        save = world.endpoints.save_bedrock_key

        async def dies(record: BedrockKeyRecord, audit: AuditEvent | None = None) -> Any:
            if world.vault.made_by_mosaic:
                raise RuntimeError("the process stopped here")
            return await save(record, audit)

        monkeypatch.setattr(world.endpoints, "save_bedrock_key", dies)
        with pytest.raises(RuntimeError):
            await world.service.turn_on(ACTOR, EAST, ROLE)
        monkeypatch.setattr(world.endpoints, "save_bedrock_key", save)

        world.service = world.start()
        world.clock.forward(minutes=16)
        await world.service.run_once()
        view = await world.view()
        assert (view.renewal, view.role_arn) == (RenewalSwitch.ON, ROLE)
        assert world.vault.made_by_mosaic == 1
        [turned_on] = [event for event in world.endpoints.audit_events.values()
                       if event.action == "bedrockKey.renewalTurnedOn"]
        assert turned_on.actor_object_id == ACTOR.object_id
        world.clock.now = START + timedelta(hours=6)
        await world.service.run_once()
        assert world.vault.made_by_mosaic == 2

    async def test_a_key_that_was_never_written_turns_nothing_on(
        self, world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        await world.add()
        world.vault.paste(LONG_TERM_KEY)

        async def dies(*_: Any, **__: Any) -> None:
            raise RuntimeError("the process stopped here")

        monkeypatch.setattr(world.vault, "put", dies)
        world.service = world.start()
        with pytest.raises(RuntimeError):
            await world.service.turn_on(ACTOR, EAST, ROLE)
        world.clock.forward(minutes=16)
        await world.service.run_once()
        view = await world.view()
        assert (view.renewal, view.key.origin) == (RenewalSwitch.OFF, KeyOrigin.PASTED)


class TestAnAnswerThatGetsLost:
    async def test_a_key_that_did_arrive_isnt_called_a_failure(self, world: World) -> None:  # noqa: F811
        await world.renewing()
        world.clock.forward(hours=6)
        world.vault.answer_lost = True
        await world.service.run_once()
        view = await world.view()
        assert (view.failure, view.status) == (None, BedrockKeyStatus.CURRENT)
        assert view.key.expires_at == world.clock() + timedelta(hours=12)
        assert world.vault.made_by_mosaic == 2

    async def test_turning_on_never_claims_that_nothing_changed(self, world: World) -> None:  # noqa: F811
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        world.vault.answer_lost = True
        put = world.vault.put

        async def lost(*args: Any, **kwargs: Any) -> None:
            world.vault.read_error = UpstreamError("down")
            await put(*args, **kwargs)

        world.vault.put = lost  # type: ignore[method-assign]
        world.service = world.start()
        with pytest.raises(UpstreamError, match="couldn't tell whether") as unsure:
            await world.service.turn_on(ACTOR, EAST, ROLE)
        assert "Nothing was changed" not in str(unsure.value)
        assert (await world.view()).renewal == RenewalSwitch.OFF

        world.vault.read_error = None
        world.clock.forward(minutes=3)
        await world.service.run_once()
        assert (await world.view()).renewal == RenewalSwitch.ON
        assert world.vault.made_by_mosaic == 1


class TestWhatCountsAsARead:
    async def test_a_read_in_the_same_second_proves_nothing(self, world: World) -> None:  # noqa: F811
        # Key Vault gives whole seconds, so this read may have come just before the write.
        await world.add()
        world.apim.prompt = False
        world.vault.paste(short_term(world.clock))
        world.apim.last_read = START
        await world.service.run_once()
        view = await world.view()
        assert view.gateways[0].read_since_stored is False
        assert len(world.apim.asked) == 1
        world.apim.last_read = START + timedelta(seconds=1)
        await world.service.refresh(ACTOR, EAST)
        assert (await world.view()).gateways[0].read_since_stored is True

    async def test_a_key_with_no_known_time_is_never_called_read(self, world: World) -> None:  # noqa: F811
        await world.add()
        world.apim.last_read = START - timedelta(days=30)
        world.apim.prompt = False
        world.vault.paste(short_term(world.clock))
        newest = world.vault.versions[-1]
        world.vault.versions[-1] = SecretVersion(newest.value, newest.version)
        await world.service.run_once()
        view = await world.view()
        assert view.gateways[0].read_since_stored is False

    async def test_an_expiry_date_taken_off_the_secret_is_forgotten(self, world: World) -> None:  # noqa: F811
        await world.add(key_stored_by_mosaic=False)
        world.vault.paste(LONG_TERM_KEY, expires_at=START + timedelta(hours=8))
        await world.service.run_once()
        assert (await world.view()).key.expires_at is not None
        newest = world.vault.versions[-1]
        world.vault.versions[-1] = SecretVersion(newest.value, newest.version, newest.created_at)
        world.clock.forward(hours=9)
        await world.service.run_once()
        view = await world.view()
        assert (view.key.expires_at, view.key.expiry_source) == (None, None)
        assert view.status == BedrockKeyStatus.EXPIRY_UNKNOWN


async def test_a_pass_lists_what_is_published_once(
    world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    await world.add()
    for region in ("west", "north", "south"):
        await world.add(f"endpoint-{region}", published=False)
    world.vault.paste(short_term(world.clock))
    counts = {"list_publications": 0, "list_model_pools": 0}
    for name in counts:
        listed = getattr(world.gateways, name)

        async def counted(*args: Any, _name: str = name, _listed: Any = listed, **kw: Any) -> Any:
            counts[_name] += 1
            return await _listed(*args, **kw)

        monkeypatch.setattr(world.gateways, name, counted)
    await world.service.run_once()
    assert counts == {"list_publications": 1, "list_model_pools": 1}


async def test_turning_off_waits_for_a_store_that_has_begun(world: World) -> None:  # noqa: F811
    await world.renewing()
    await world.gateways.acquire_scope_lease(TENANT, f"endpoint:{EAST}", "store", lease_seconds=60)
    with pytest.raises(ConflictError):
        await world.service.turn_off(ACTOR, EAST)
    assert (await world.view()).renewal == RenewalSwitch.ON
