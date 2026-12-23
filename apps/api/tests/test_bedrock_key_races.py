"""Two things happening to one Bedrock key at the same moment, and a process that stops halfway.

Each race is held open on purpose: one action waits inside AWS or Key Vault until the other one has
finished, so the two really overlap.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import httpx
import mosaic_api.services.model_access as model_access
import pytest
from mosaic_api.bedrock_key_lifecycle import (
    LOOK_LASTS,
    BedrockKeyFacts,
    BedrockKeyRecord,
    BedrockKeyStatus,
    GatewayKeyEvidence,
    KeyOrigin,
    RenewalSwitch,
    key_status,
    same_key,
)
from mosaic_api.billing_pricing import BillingConnectionCreate, BillingConnectionUpdate
from mosaic_api.domain import (
    AuditEvent,
    ModelEndpoint,
    PublishedResource,
    PublishedResourceKind,
    utc_now,
)
from mosaic_api.errors import ConflictError, DomainError, UpstreamError
from mosaic_api.integrations.backend_keys import NAMED_VALUE_SUFFIX
from mosaic_api.integrations.key_vault import SecretMaybeStoredError
from mosaic_api.integrations.mcp.credentials import SecretVersion
from mosaic_api.model_pools import ModelPool, PoolMember, PoolModel
from mosaic_api.repositories.memory_pricing import InMemoryPricingRepository
from mosaic_api.services import bedrock_keys, pricing
from mosaic_api.services.aws_roles import ROLE_SCOPE
from mosaic_api.services.change_review import review_snapshot
from mosaic_api.services.model_access import SCOPE_LEASE_SECONDS, endpoint_mutation_scope
from mosaic_api.services.pricing import PricingService
from pydantic import SecretStr
from test_bedrock_keys import (
    ACTOR,
    LONG_TERM_KEY,
    NAMED_VALUE,
    ROLE,
    SECRET_URI,
    START,
    TENANT,
    World,
    _event,
    short_term,
    world,  # noqa: F401 - a fixture
)

EAST = "endpoint-east"
SECOND_ROLE = ROLE.replace("mosaic-bedrock-keys", "billing-reader")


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

        await during(held, world.service.look(ACTOR, EAST), paste)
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


def audited(world: World) -> list[str]:  # noqa: F811
    return [event.action for event in world.endpoints.audit_events.values()]


def let_the_lease_run_out(world: World) -> None:  # noqa: F811
    """What a slow Key Vault does: whoever holds the endpoint still works, and no longer owns it."""

    key = (TENANT, endpoint_mutation_scope(EAST))
    owner, _ = world.gateways.scope_leases[key]
    world.gateways.scope_leases[key] = (owner, utc_now() - timedelta(seconds=1))


class TestALeaseThatRunsOut:
    async def test_a_slow_read_never_leads_to_a_write_someone_overtook(
        self, world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        await world.renewing()
        world.clock.forward(hours=6)
        held, read = Held(), world.vault.read_version

        async def slow(uri: str) -> SecretVersion:
            found = await read(uri)
            if (TENANT, endpoint_mutation_scope(EAST)) in world.gateways.scope_leases:
                await held.wait()
            return found

        monkeypatch.setattr(world.vault, "read_version", slow)
        world.service = world.start()

        async def turn_off() -> None:
            let_the_lease_run_out(world)
            await world.service.turn_off(ACTOR, EAST)

        await during(held, world.service.run_once(), turn_off)
        assert held.arrived.is_set()
        assert world.vault.made_by_mosaic == 1
        view = await world.view()
        assert (view.renewal, view.failure) == (RenewalSwitch.OFF, None)

    async def test_a_turning_on_that_lost_it_leaves_no_plan_behind(
        self, world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        await world.add()
        await world.add("endpoint-west", published=False)
        world.vault.paste(LONG_TERM_KEY)
        read = world.vault.read_version

        async def slow(uri: str) -> SecretVersion:
            found = await read(uri)
            if (TENANT, endpoint_mutation_scope(EAST)) in world.gateways.scope_leases:
                let_the_lease_run_out(world)
            return found

        monkeypatch.setattr(world.vault, "read_version", slow)
        world.service = world.start()
        with pytest.raises(ConflictError, match="Nothing was changed"):
            await world.service.turn_on(ACTOR, EAST, ROLE)
        assert (await world.record()).turning_on is None
        assert world.vault.made_by_mosaic == 0
        # So its role is free for another endpoint at once.
        monkeypatch.setattr(world.vault, "read_version", read)
        world.service = world.start()
        view = await world.service.turn_on(ACTOR, "endpoint-west", ROLE)
        assert view.renewal == RenewalSwitch.ON

    async def test_a_slow_write_never_turns_on_what_someone_turned_off(
        self, world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        held, put = Held(), world.vault.put

        async def slow(*args: Any, **kwargs: Any) -> None:
            await put(*args, **kwargs)
            await held.wait()

        monkeypatch.setattr(world.vault, "put", slow)
        world.service = world.start()

        async def turn_off() -> None:
            let_the_lease_run_out(world)
            await world.service.turn_off(ACTOR, EAST)

        result = await during(held, world.service.turn_on(ACTOR, EAST, ROLE), turn_off)
        assert held.arrived.is_set()
        assert isinstance(result, ConflictError)
        # The key did reach Key Vault, so nothing may claim otherwise.
        assert "Nothing was changed" not in str(result)
        view = await world.view()
        assert (view.renewal, view.key.origin) == (RenewalSwitch.OFF, KeyOrigin.MOSAIC)
        # Key Vault holds a key MOSAIC wrote, so the audit log says so.
        assert audited(world).count("bedrockKey.found") == 1
        assert "bedrockKey.renewalTurnedOn" not in audited(world)

    async def test_a_key_pasted_during_a_slow_write_is_the_one_recorded(
        self, world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        await world.renewing()
        endpoint = await endpoint_of(world)
        world.clock.forward(hours=6)
        held, put = Held(), world.vault.put

        async def slow(*args: Any, **kwargs: Any) -> None:
            await put(*args, **kwargs)
            await held.wait()

        monkeypatch.setattr(world.vault, "put", slow)
        world.service = world.start()

        async def paste() -> None:
            let_the_lease_run_out(world)
            world.vault.paste(LONG_TERM_KEY)
            await world.service.key_changed(endpoint)

        await during(held, world.service.run_once(), paste)
        view = await world.view()
        assert (view.key.origin, view.check, view.failure) == (KeyOrigin.PASTED, None, None)
        # MOSAIC's own version is under the pasted one, and the audit log knows about it.
        assert audited(world).count("bedrockKey.storedAndReplaced") == 1


class TestALeaseAnsweredLate:
    @pytest.mark.parametrize(("how", "late"), [("renew", 1), ("turn on", 2), ("turn on", 4)])
    async def test_nothing_is_written_once_a_renewed_lease_may_be_short(
        self, world: World, how: str, late: int,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """It was renewed, but by the time MOSAIC hears so, too little of it may be left."""

        monkeypatch.setattr(bedrock_keys, "LEASE_LIMIT_SECONDS", 0.05, raising=False)
        if how == "renew":
            await world.renewing()
            world.clock.forward(hours=6)
        else:
            await world.add()
            world.vault.paste(LONG_TERM_KEY)
        written, calls = len(world.vault.versions), 0
        held, renew = Held(), world.gateways.renew_scope_lease

        async def answers_late(*args: Any, **kwargs: Any) -> None:
            nonlocal calls
            calls += 1
            await renew(*args, **kwargs)
            if calls == late:
                await held.wait()

        monkeypatch.setattr(world.gateways, "renew_scope_lease", answers_late)
        making = (
            world.service.renew_now(ACTOR, EAST) if how == "renew"
            else world.service.turn_on(ACTOR, EAST, ROLE)
        )
        await during(held, making, lambda: asyncio.sleep(0.2))
        assert calls >= late
        assert len(world.vault.versions) == written
        record = await world.endpoints.get_bedrock_key(TENANT, EAST)
        assert record is not None and record.turning_on is None
        assert record.renews == (how == "renew")


async def test_only_an_answer_moves_when_a_gateway_was_last_seen(world: World) -> None:  # noqa: F811
    # In the field that was there already: the release before refuses a record with one it
    # doesn't know, and would then show no key at all.
    await world.add()
    world.vault.paste(LONG_TERM_KEY)
    await world.service.look(ACTOR, EAST)
    world.apim.read_error = UpstreamError("no answer")
    world.clock.forward(minutes=5)
    await world.service.look(ACTOR, EAST)
    record = await world.endpoints.get_bedrock_key(TENANT, EAST)
    assert record is not None and record.observed_at == START + timedelta(minutes=5)
    assert record.gateways[0].observed_at == START
    assert record.gateways[0].observe_error is not None


def test_one_gateways_old_news_isnt_in_anothers_warning() -> None:
    now = START + timedelta(hours=5)
    late = GatewayKeyEvidence(gateway_id="late", named_value="key", observed_at=now)
    unseen = GatewayKeyEvidence(
        gateway_id="unseen", named_value="key", observed_at=START, other_secret=True
    )
    record = BedrockKeyRecord(
        id="record", tenant_id=TENANT, endpoint_id=EAST, observed_at=now, gateways=[late, unseen],
        key=BedrockKeyFacts(origin=KeyOrigin.PASTED, stored_at=START),
    )
    assert key_status(record, now) == BedrockKeyStatus.GATEWAY_LATE
    alone = record.model_copy(update={"gateways": [unseen]})
    assert key_status(alone, now) == BedrockKeyStatus.NEEDS_LOOK


class TestAGatewayThatNeverReads:
    @pytest.mark.parametrize("warning", [
        BedrockKeyStatus.GATEWAY_ELSEWHERE, BedrockKeyStatus.GATEWAY_LATE,
    ])
    async def test_seeing_only_the_key_keeps_no_warning_about_a_gateway(
        self, world: World, warning: BedrockKeyStatus  # noqa: F811
    ) -> None:
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        world.apim.deleted = warning == BedrockKeyStatus.GATEWAY_ELSEWHERE
        await world.service.look(ACTOR, EAST)
        world.clock.forward(hours=4, minutes=10)
        assert (await world.service.look(ACTOR, EAST)).status == warning
        # Key Vault answers each time, and the gateway no longer does. It may be fine by now.
        world.apim.read_error = UpstreamError("no answer")
        assert (await world.service.look(ACTOR, EAST)).status == warning
        world.clock.forward(seconds=LOOK_LASTS.total_seconds())
        view = await world.service.look(ACTOR, EAST)
        assert view.status == BedrockKeyStatus.NEEDS_LOOK
        # And the gateway's own line claims no more than the badge does.
        [gateway] = view.gateways
        assert (gateway.needs_look, gateway.other_secret) == (True, False)
        assert gateway.observe_error is not None
        world.apim.read_error = None
        assert (await world.service.look(ACTOR, EAST)).status == warning

    async def test_an_old_failed_read_goes_with_its_warning(self, world: World) -> None:  # noqa: F811
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        world.apim.code = "Forbidden"
        world.clock.forward(hours=4, minutes=10)
        view = await world.service.look(ACTOR, EAST)
        assert (view.status, view.gateways[0].read_error) == (
            BedrockKeyStatus.GATEWAY_LATE, "Forbidden"
        )
        world.apim.read_error = UpstreamError("no answer")
        world.clock.forward(seconds=LOOK_LASTS.total_seconds())
        view = await world.service.look(ACTOR, EAST)
        # It may have read the key since, so the page can't say that it failed to.
        assert view.status == BedrockKeyStatus.NEEDS_LOOK
        assert (view.gateways[0].needs_look, view.gateways[0].read_error) == (True, None)
        world.apim.read_error = None
        assert (await world.service.look(ACTOR, EAST)).gateways[0].read_error == "Forbidden"

    async def test_the_next_renewal_doesnt_hide_that_it_is_late(self, world: World) -> None:  # noqa: F811
        await world.renewing()
        world.apim.prompt = False
        # Renewed at 5 h 55 min, and again at 11 h 50 min. The gateway read only the first key.
        world.clock.forward(hours=5, minutes=55)
        await world.service.run_once()
        world.clock.forward(hours=4, minutes=5)
        await world.service.run_once()
        assert await world.status() == BedrockKeyStatus.GATEWAY_LATE
        world.clock.now = START + timedelta(hours=11, minutes=50)
        await world.service.run_once()
        assert world.vault.made_by_mosaic == 3
        assert await world.status() == BedrockKeyStatus.GATEWAY_LATE
        world.apim.last_read = world.clock() + timedelta(seconds=1)
        world.clock.forward(minutes=1)
        await world.service.run_once()
        assert await world.status() == BedrockKeyStatus.CURRENT

    async def test_reading_an_earlier_key_starts_the_wait_over(self, world: World) -> None:  # noqa: F811
        await world.renewing()
        world.apim.prompt = False
        world.clock.forward(hours=5, minutes=55)
        await world.service.run_once()
        # It read the second key, which MOSAIC hears about only after making the third.
        world.apim.last_read = world.clock() + timedelta(hours=1)
        world.apim.read_error = UpstreamError("down")
        world.clock.forward(hours=5, minutes=55)
        await world.service.run_once()
        world.apim.read_error = None
        world.clock.forward(minutes=1)
        await world.service.run_once()
        assert await world.status() == BedrockKeyStatus.WAITING_FOR_GATEWAY
        # The first key ends, and the gateway doesn't send it any more. It has the second one.
        world.clock.now = START + timedelta(hours=12, minutes=1)
        await world.service.run_once()
        view = await world.view()
        assert view.status == BedrockKeyStatus.WAITING_FOR_GATEWAY
        assert view.gateways[0].old_key_ends is None


async def test_a_key_that_loses_its_end_date_after_a_failure_is_left_alone(
    world: World  # noqa: F811
) -> None:
    await world.renewing()
    world.clock.forward(hours=1)
    world.vault.paste(LONG_TERM_KEY, expires_at=world.clock() + timedelta(hours=5))
    world.aws.sts_error = (403, "AccessDenied")
    await world.service.refresh(ACTOR, EAST)
    await world.service.run_once()
    assert (await world.view()).status == BedrockKeyStatus.RETRYING
    newest = world.vault.versions[-1]
    world.vault.versions[-1] = SecretVersion(newest.value, newest.version, newest.created_at)
    await world.service.refresh(ACTOR, EAST)
    world.aws.sts_error = None
    for _ in range(3):
        world.clock.forward(hours=1)
        await world.service.run_once()
    assert world.vault.made_by_mosaic == 1
    assert await world.status() == BedrockKeyStatus.EXPIRY_UNKNOWN


async def test_a_gateway_reading_another_secret_proves_nothing(
    world: World  # noqa: F811
) -> None:
    await world.add(key_stored_by_mosaic=False)
    world.vault.paste(short_term(world.clock))
    # What's published still names the secret from before the endpoint's was changed.
    world.apim.secret = SECRET_URI.replace("bedrock", "the-old-one")
    world.apim.last_read = START + timedelta(minutes=5)
    world.clock.forward(minutes=10)
    await world.service.refresh(ACTOR, EAST)
    view = await world.view()
    assert view.gateways[0].read_since_stored is False
    assert view.status != BedrockKeyStatus.CURRENT
    # Reading that secret again wouldn't help, so it isn't asked to.
    assert world.apim.asked == []
    assert "the-old-one" not in view.model_dump_json()


async def test_the_same_secret_counts_however_its_name_is_written(
    world: World  # noqa: F811
) -> None:
    await world.add()
    world.vault.paste(short_term(world.clock))
    # Not something API Management is known to do. If it ever names the version it read, that's
    # better proof, and never a reason to think that it reads something else.
    world.apim.secret = SECRET_URI.replace("mosaic-", "MOSAIC-") + "/" + "a" * 32
    newest = world.vault.versions[-1]
    world.vault.versions[-1] = SecretVersion(newest.value, "a" * 32, newest.created_at)
    world.apim.last_read = START + timedelta(seconds=5)
    await world.service.look(ACTOR, EAST)
    assert await world.status() == BedrockKeyStatus.CURRENT


async def test_a_gateway_on_another_version_is_asked_and_not_believed(
    world: World  # noqa: F811
) -> None:
    await world.add()
    await world.follow()
    world.vault.paste(short_term(world.clock))
    world.apim.prompt = False
    world.apim.secret = SECRET_URI + "/" + "b" * 32
    # After the key was stored, and before MOSAIC asks.
    world.apim.last_read = START + timedelta(seconds=5)
    world.clock.forward(minutes=1)
    await world.service.run_once()
    view = await world.view()
    assert view.gateways[0].read_since_stored is False
    assert view.status == BedrockKeyStatus.WAITING_FOR_GATEWAY
    assert len(world.apim.asked) == 1
    # No sign that it read again, so nothing shows that the version is fixed. It's asked again, and
    # called late once its own refresh is.
    world.clock.forward(minutes=15)
    await world.service.run_once()
    assert await world.status() == BedrockKeyStatus.WAITING_FOR_GATEWAY
    assert len(world.apim.asked) == 2
    world.clock.forward(hours=4)
    await world.service.run_once()
    assert await world.status() == BedrockKeyStatus.GATEWAY_LATE


async def test_a_gateway_fixed_to_an_old_version_is_told_to_apply_again(
    world: World  # noqa: F811
) -> None:
    await world.add()
    await world.follow()
    world.vault.paste(short_term(world.clock))
    # Someone pinned the version by hand. Refreshing reads that same version again.
    world.apim.secret = SECRET_URI + "/" + "b" * 32
    await world.service.run_once()
    view = await world.view()
    assert len(world.apim.asked) == 1
    assert world.apim.last_read is not None
    assert view.status == BedrockKeyStatus.GATEWAY_ELSEWHERE
    assert view.gateways[0].fixed_version is True
    assert view.gateways[0].other_secret is False
    # No refresh is promised, and none is asked for again.
    assert view.gateways[0].refresh_by is None
    for _ in range(3):
        world.clock.forward(minutes=20)
        await world.service.run_once()
    assert len(world.apim.asked) == 1

    # Applying again writes the name without a version, and the gateway reads the key.
    world.apim.secret = SECRET_URI
    world.apim.last_read = world.clock()
    await world.service.run_once()
    view = await world.view()
    assert (view.status, view.gateways[0].fixed_version) == (BedrockKeyStatus.CURRENT, False)


async def test_a_version_that_was_current_counts_only_until_the_next_key(
    world: World  # noqa: F811
) -> None:
    await world.renewing()
    newest = world.vault.versions[-1]
    world.vault.versions[-1] = SecretVersion(
        newest.value, "a" * 32, newest.created_at, newest.expires_at, newest.tags
    )
    world.apim.secret = SECRET_URI + "/" + "a" * 32
    await world.service.refresh(ACTOR, EAST)
    assert await world.status() == BedrockKeyStatus.CURRENT
    world.clock.forward(hours=5, minutes=55)
    await world.service.run_once()
    assert world.vault.made_by_mosaic == 2
    view = await world.view()
    assert view.status == BedrockKeyStatus.GATEWAY_ELSEWHERE
    assert view.gateways[0].read_since_stored is False


async def test_a_gateway_mosaic_cant_ask_shows_a_fixed_version_when_it_reads_by_itself(
    world: World  # noqa: F811
) -> None:
    await world.add()
    await world.follow()
    world.vault.paste(short_term(world.clock))
    world.apim.secret = SECRET_URI + "/" + "b" * 32
    world.apim.refresh_error = UpstreamError("no")
    await world.service.run_once()
    await world.service.run_once()
    assert await world.status() == BedrockKeyStatus.WAITING_FOR_GATEWAY
    world.apim.last_read = START + timedelta(hours=2)
    world.clock.forward(hours=2, minutes=1)
    await world.service.run_once()
    assert await world.status() == BedrockKeyStatus.GATEWAY_ELSEWHERE


async def test_a_renewal_someone_overtook_isnt_reported_as_done(world: World) -> None:  # noqa: F811
    await world.renewing()
    world.clock.forward(hours=1)
    result = await during(
        hold_sign_in(world), world.service.renew_now(ACTOR, EAST),
        lambda: world.service.turn_off(ACTOR, EAST),
    )
    assert world.vault.made_by_mosaic == 1
    assert result.outcome == "overtaken"


class TestASlowLookAtKeyVault:
    async def test_after_a_lost_answer_it_never_turns_renewal_back_on(
        self, world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        world.vault.answer_lost = True
        held, read = Held(), world.vault.read_version

        async def slow(uri: str) -> SecretVersion:
            found = await read(uri)
            if world.vault.made_by_mosaic:
                await held.wait()
            return found

        monkeypatch.setattr(world.vault, "read_version", slow)
        world.service = world.start()

        async def turn_off() -> None:
            let_the_lease_run_out(world)
            await world.service.turn_off(ACTOR, EAST)

        result = await during(held, world.service.turn_on(ACTOR, EAST, ROLE), turn_off)
        assert held.arrived.is_set()
        assert isinstance(result, ConflictError)
        assert "Nothing was changed" not in str(result)
        view = await world.view()
        assert (view.renewal, view.role_arn) == (RenewalSwitch.OFF, None)
        # What Key Vault holds is still told as it is.
        assert view.key.origin == KeyOrigin.MOSAIC

    async def test_a_look_at_a_government_vault_is_given_up_too(
        self, world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        monkeypatch.setattr(bedrock_keys, "READ_LIMIT_SECONDS", 0.02)
        await world.add(azure_cloud="government", key_stored_by_mosaic=False)

        async def never(*_: Any) -> Any:
            await asyncio.sleep(60)
            raise AssertionError("unreachable")

        monkeypatch.setattr(world.service, "_government_facts", never)
        view = await asyncio.wait_for(world.service.refresh(ACTOR, EAST), timeout=5)
        assert view.observe_error is not None

    async def test_a_look_that_never_ends_is_given_up(
        self, world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        assert bedrock_keys.READ_LIMIT_SECONDS <= SCOPE_LEASE_SECONDS / 2
        monkeypatch.setattr(bedrock_keys, "READ_LIMIT_SECONDS", 0.02)
        await world.add()

        async def never(_uri: str) -> SecretVersion:
            await asyncio.sleep(60)
            raise AssertionError("unreachable")

        monkeypatch.setattr(world.vault, "read_version", never)
        world.service = world.start()
        view = await world.service.refresh(ACTOR, EAST)
        assert "couldn't reach Key Vault" in view.observe_error


class TestAPoolThatChangedButWasntApplied:
    async def _pool(self, world: World, *, reviewed: bool) -> ModelPool:  # noqa: F811
        """A pool whose only Bedrock member is live, on a gateway that reads this endpoint's key."""

        backend = NAMED_VALUE.removesuffix(NAMED_VALUE_SUFFIX)
        await world.add(published=False)
        await world.add_gateway()
        pool = ModelPool(
            id="pool", tenant_id=TENANT, gateway_id="gateway", display_name="Claude",
            api_name="pool", api_path="pool", fragment_name="pool", product_name="pool",
            subscription_name="pool",
            models=[PoolModel(
                id="model", public_name="claude", display_name="Claude", backend_pool_name="p",
                members=[PoolMember(
                    model_endpoint_id=EAST, deployment_name="m", backend_name=backend
                )],
            )],
            resources=[PublishedResource(
                kind=PublishedResourceKind.NAMED_VALUE, name=NAMED_VALUE, resource_id="r",
            )],
        )
        if reviewed:
            pool = pool.model_copy(update={"applied_review": review_snapshot(pool, None)})
        await world.gateways.save_model_pool(pool, _event("pool"))
        return pool

    @pytest.mark.parametrize("reviewed", [True, False])
    async def test_a_member_taken_out_is_followed_while_it_still_serves(
        self, world: World, reviewed: bool  # noqa: F811
    ) -> None:
        pool = await self._pool(world, reviewed=reviewed)
        await world.follow()
        world.vault.paste(short_term(world.clock))
        world.apim.last_read = START + timedelta(seconds=5)
        if not reviewed:
            # An apply that left no review behind: MOSAIC still knows the gateway from before.
            await world.service.run_once()
        await world.gateways.save_model_pool(
            pool.model_copy(update={"models": []}), _event("pool-emptied")
        )
        world.clock.forward(minutes=20)
        world.vault.paste(short_term(world.clock))
        world.apim.asked.clear()
        await world.service.run_once()
        [gateway] = (await world.view()).gateways
        assert gateway.gateway_id == "gateway"
        assert len(world.apim.asked) == 1

        # Applied, so the gateway holds nothing of this endpoint's any more.
        await world.gateways.save_model_pool(
            pool.model_copy(update={"models": [], "resources": [], "applied_review": None}),
            _event("pool-applied"),
        )
        world.clock.forward(minutes=20)
        await world.service.run_once()
        assert (await world.view()).gateways == []


class TestWhichKeyItIs:
    @pytest.mark.parametrize(("one", "other", "same"), [
        (("v1", "r1"), ("v1", "r1"), True),
        (("v1", None), ("v1", None), True),
        # MOSAIC's own name stands in only while a version isn't known.
        ((None, "r1"), ("v1", "r1"), True),
        (("v1", "r1"), ("v2", "r1"), False),
        ((None, "r1"), ("v1", None), False),
        ((None, None), ("v1", None), False),
    ])
    def test_a_version_decides_and_a_name_only_stands_in(
        self, one: tuple[str | None, str | None], other: tuple[str | None, str | None], same: bool
    ) -> None:
        def key(version: str | None, renewal_id: str | None) -> BedrockKeyFacts:
            return BedrockKeyFacts(
                version=version, renewal_id=renewal_id, origin=KeyOrigin.VAULT
            )

        assert same_key(key(*one), key(*other)) is same
        assert same_key(None, key(*other)) is False

    async def test_a_slow_save_of_the_plan_never_leads_to_a_write(
        self, world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        save = world.endpoints.save_bedrock_key

        async def slow(record: BedrockKeyRecord, audit: AuditEvent | None = None) -> Any:
            saved = await save(record, audit)
            if record.turning_on is not None and not world.vault.made_by_mosaic:
                let_the_lease_run_out(world)
            return saved

        monkeypatch.setattr(world.endpoints, "save_bedrock_key", slow)
        with pytest.raises(ConflictError, match="Nothing was changed"):
            await world.service.turn_on(ACTOR, EAST, ROLE)
        assert world.vault.made_by_mosaic == 0
        assert (await world.record()).turning_on is None

    async def test_a_gateways_answer_about_one_key_is_never_saved_for_the_next(
        self, world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        await world.add()
        endpoint = await endpoint_of(world)
        first = "a" * 32
        world.vault.paste(short_term(world.clock))
        newest = world.vault.versions[-1]
        world.vault.versions[-1] = SecretVersion(newest.value, first, newest.created_at)
        # Someone pinned the gateway to the first key, and it did read that one.
        world.apim.secret = f"{SECRET_URI}/{first}"
        world.apim.last_read = START + timedelta(seconds=5)
        held, read = Held(), world.apim.get_named_value

        async def slow(name: str) -> dict[str, Any]:
            found = await read(name)
            await held.wait()
            return found

        monkeypatch.setattr(world.apim, "get_named_value", slow)

        async def paste() -> None:
            # In the same second, as far as Key Vault's dates can say.
            world.vault.paste(short_term(world.clock))
            await world.service.key_changed(endpoint)

        await during(held, world.service.refresh(ACTOR, EAST), paste)
        view = await world.view()
        assert view.gateways[0].read_since_stored is False

    async def test_a_read_of_the_secret_before_proves_nothing_about_another(
        self, world: World  # noqa: F811
    ) -> None:
        await world.add(key_stored_by_mosaic=False)
        endpoint = await endpoint_of(world)
        # The other secret's key was stored long before, so any read looks later than it.
        world.vault.paste(LONG_TERM_KEY)
        other = world.vault.versions.pop()
        world.clock.forward(hours=1)
        world.vault.paste(short_term(world.clock))
        world.apim.last_read = world.clock() + timedelta(seconds=5)
        await world.service.refresh(ACTOR, EAST)
        assert (await world.view()).gateways[0].read_since_stored is True

        world.vault.versions.append(SecretVersion(other.value, "another", other.created_at))
        world.apim.secret = ""  # The gateway doesn't say which secret it reads.
        await world.service.key_changed(endpoint)
        view = await world.view()
        assert view.gateways[0].read_since_stored is False
        assert view.gateways[0].last_read_at is None

    async def test_a_late_write_is_never_called_no_change(self, world: World) -> None:  # noqa: F811
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        put, late = world.vault.put, []

        async def slow(*args: Any, **kwargs: Any) -> None:
            late.append((args, kwargs))
            raise SecretMaybeStoredError("MOSAIC lost touch with Key Vault.")

        world.vault.put = slow  # type: ignore[method-assign]
        world.service = world.start()
        with pytest.raises(UpstreamError) as unsure:
            await world.service.turn_on(ACTOR, EAST, ROLE)
        assert "Nothing was changed" not in str(unsure.value)

        # It arrives after all, and what was asked for is finished.
        [(args, kwargs)] = late
        await put(*args, **kwargs)
        world.clock.forward(minutes=3)
        await world.service.run_once()
        assert (await world.view()).renewal == RenewalSwitch.ON

    async def test_a_refused_write_is_called_no_change(self, world: World) -> None:  # noqa: F811
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        world.vault.put_error = UpstreamError("Key Vault refused.")
        with pytest.raises(UpstreamError, match="Nothing was changed"):
            await world.service.turn_on(ACTOR, EAST, ROLE)
        assert (await world.record()).turning_on is None

    @pytest.mark.parametrize("wrong", ["expired", "refused"])
    async def test_a_failed_rescue_never_says_that_the_key_works(
        self, world: World, wrong: str  # noqa: F811
    ) -> None:
        await world.add()
        world.vault.paste(short_term(world.clock))
        if wrong == "expired":
            world.clock.forward(hours=13)
        world.aws.count_status = 401
        if wrong == "refused":
            await world.service.check_key(ACTOR, EAST)
        with pytest.raises(UpstreamError) as failed:
            await world.service.turn_on(ACTOR, EAST, ROLE)
        assert "Nothing was changed." in str(failed.value)
        assert "works" not in str(failed.value)
        assert await world.status() == wrong

    async def test_a_view_says_which_save_of_the_record_it_shows(
        self, world: World  # noqa: F811
    ) -> None:
        await world.renewing()
        before = await world.view()
        # Put together before the setting changed, and answered long after: the clock can't tell.
        after = await world.service.turn_off(ACTOR, EAST)
        assert after.checked_at == before.checked_at
        assert after.revision > before.revision
        assert (await world.view()).revision == after.revision
        assert (await world.service.look(ACTOR, EAST)).revision > after.revision

    async def test_a_view_says_which_record_its_revision_counts_in(
        self, world: World  # noqa: F811
    ) -> None:
        await world.renewing()
        before = await world.service.look(ACTOR, EAST)
        assert before.recorded_since == START
        world.clock.forward(minutes=5)
        # An endpoint's ID comes from its host, so this is the same one with a record of its own.
        await world.endpoints.delete_endpoint(await endpoint_of(world), _event("removed"))
        await world.add(published=False)
        fresh = await world.view()
        assert (fresh.renewal, fresh.recorded_since) == (RenewalSwitch.OFF, None)
        # Known before there is a record, so the first save can't be mistaken for an older one.
        assert fresh.registered_at == (await endpoint_of(world)).created_at > before.registered_at
        after = await world.service.look(ACTOR, EAST)
        assert after.recorded_since == START + timedelta(minutes=5)
        assert after.revision < before.revision
        world.clock.forward(minutes=5)
        assert (await world.service.look(ACTOR, EAST)).recorded_since == after.recorded_since

    async def test_a_list_never_gives_an_old_record_to_a_new_registration(
        self, world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        await world.renewing()
        old = await endpoint_of(world)
        reads = 0

        def registered_again_after_the_first(read: Any) -> Any:
            async def reading(*args: Any) -> Any:
                nonlocal reads
                found = await read(*args)
                reads += 1
                if reads == 1:
                    await world.endpoints.delete_endpoint(old, _event("removed"))
                    await world.add(published=False)
                return found
            return reading

        for name in ("list_bedrock_keys", "list_endpoints"):
            read = getattr(world.endpoints, name)
            monkeypatch.setattr(world.endpoints, name, registered_again_after_the_first(read))
        mixed = await world.view()
        assert reads == 2
        # Either half may be old. The page keeps the later registration, so only its label matters.
        assert mixed.registered_at == old.created_at or mixed.recorded_since is None

    async def test_a_view_tells_two_keys_stored_in_one_second_apart(
        self, world: World  # noqa: F811
    ) -> None:
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        first = await world.service.look(ACTOR, EAST)
        assert (await world.service.look(ACTOR, EAST)).key_serial == first.key_serial
        world.vault.paste(short_term(world.clock))
        second = await world.service.look(ACTOR, EAST)
        assert second.key.stored_at == first.key.stored_at
        assert second.key_serial > first.key_serial

    async def test_a_rotation_that_copies_the_tags_is_another_key(
        self, world: World  # noqa: F811
    ) -> None:
        await world.renewing()
        assert (await world.view()).check is not None
        made = world.vault.versions[-1]
        world.clock.forward(minutes=1)
        world.vault.paste(short_term(world.clock), tags=made.tags, expires_at=made.expires_at)
        view = await world.service.refresh(ACTOR, EAST)
        # AWS never answered about this one, and MOSAIC didn't make it.
        assert (view.check, view.failure) == (None, None)
        assert view.key.origin == KeyOrigin.PASTED


class TestWhatCountsAsARead:
    @pytest.mark.parametrize("gone", ["deleted", "plain"])
    async def test_a_named_value_that_names_no_secret_any_more_proves_nothing(
        self, world: World, gone: str  # noqa: F811
    ) -> None:
        await world.renewing()
        assert await world.status() == BedrockKeyStatus.CURRENT
        asked = len(world.apim.asked)
        setattr(world.apim, gone, True)
        view = await world.service.refresh(ACTOR, EAST)
        assert (view.gateways[0].read_since_stored, view.gateways[0].last_read_at) == (False, None)
        # Only applying again brings it the key, and reading nothing again wouldn't.
        assert view.status == BedrockKeyStatus.GATEWAY_ELSEWHERE
        assert len(world.apim.asked) == asked

    @pytest.mark.parametrize("answer", [
        {}, {"properties": None}, {"properties": {"keyVault": "?"}},
        {"properties": {"keyVault": {}}},
    ])
    async def test_an_answer_that_doesnt_say_which_secret_proves_nothing(
        self, world: World, monkeypatch: pytest.MonkeyPatch, answer: Any  # noqa: F811
    ) -> None:
        await world.renewing()

        async def named(_: str) -> Any:
            return answer

        monkeypatch.setattr(world.apim, "get_named_value", named)
        view = await world.service.refresh(ACTOR, EAST)
        assert view.gateways[0].read_since_stored is False
        assert view.status == BedrockKeyStatus.WAITING_FOR_GATEWAY
        # That isn't an answer that it reads some other secret, or none.
        assert view.gateways[0].other_secret is False
        assert "didn't say" in view.gateways[0].observe_error

    async def test_no_answer_at_all_leaves_what_was_proven(self, world: World) -> None:  # noqa: F811
        await world.renewing()
        world.apim.read_error = UpstreamError("no")
        view = await world.service.refresh(ACTOR, EAST)
        assert view.gateways[0].read_since_stored is True
        assert view.gateways[0].observe_error is not None

    async def test_a_read_from_the_second_it_was_asked_doesnt_show_a_fixed_version(
        self, world: World  # noqa: F811
    ) -> None:
        await world.add()
        await world.follow()
        world.vault.paste(short_term(world.clock))
        newest = world.vault.versions[-1]
        world.vault.versions[-1] = SecretVersion(newest.value, "a" * 32, newest.created_at)
        # It names the version it read last, and it did that just before it was asked.
        world.clock.forward(minutes=1, seconds=0.6)
        world.apim.prompt = False
        world.apim.secret = SECRET_URI + "/" + "b" * 32
        world.apim.last_read = world.clock()
        view = await world.service.refresh(ACTOR, EAST)
        assert view.gateways[0].fixed_version is False
        assert view.status == BedrockKeyStatus.WAITING_FOR_GATEWAY
        # So it's still asked, and seen when it does read the key.
        world.clock.forward(minutes=16)
        await world.service.run_once()
        assert len(world.apim.asked) == 2
        world.apim.secret = SECRET_URI + "/" + "a" * 32
        world.apim.last_read = world.clock() + timedelta(seconds=2)
        await world.service.refresh(ACTOR, EAST)
        assert await world.status() == BedrockKeyStatus.CURRENT

    async def test_a_failed_read_doesnt_show_a_fixed_version(self, world: World) -> None:  # noqa: F811
        await world.add()
        world.vault.paste(short_term(world.clock))
        world.apim.secret = SECRET_URI + "/" + "b" * 32
        world.apim.code = "AccessDenied"
        view = await world.service.refresh(ACTOR, EAST)
        assert view.gateways[0].fixed_version is False
        assert view.gateways[0].read_error == "AccessDenied"

    async def test_a_read_in_the_same_second_proves_nothing(self, world: World) -> None:  # noqa: F811
        # Key Vault gives whole seconds, so this read may have come just before the write.
        await world.add()
        await world.follow()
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
        await world.follow()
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
        await world.service.refresh(ACTOR, EAST)
        assert (await world.view()).key.expires_at is not None
        newest = world.vault.versions[-1]
        world.vault.versions[-1] = SecretVersion(newest.value, newest.version, newest.created_at)
        world.clock.forward(hours=9)
        await world.service.look(ACTOR, EAST)
        view = await world.view()
        assert (view.key.expires_at, view.key.expiry_source) == (None, None)
        assert view.status == BedrockKeyStatus.EXPIRY_UNKNOWN


async def test_renewal_that_is_on_is_never_reported_as_failed(
    world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    await world.add()
    world.vault.paste(LONG_TERM_KEY)

    async def fails(*_: Any, **__: Any) -> None:
        raise ConflictError("Someone else saved this first.")

    # The key is stored and renewal is on by the time gateways are looked at.
    monkeypatch.setattr(world.service, "_observe_gateways", fails)
    assert (await world.service.turn_on(ACTOR, EAST, ROLE)).renewal == RenewalSwitch.ON
    world.clock.forward(minutes=1)
    assert (await world.service.renew_now(ACTOR, EAST)).outcome == "stored"


class TestWhichKeysAreReadInTheBackground:
    async def test_a_key_mosaic_doesnt_renew_is_read_only_when_someone_looks(
        self, world: World  # noqa: F811
    ) -> None:
        await world.add()
        world.vault.paste(short_term(world.clock))
        for _ in range(3):
            await world.service.run_once()
            world.clock.forward(minutes=20)
        assert (world.vault.reads, world.apim.asked) == (0, [])
        assert await world.status() == BedrockKeyStatus.NOT_READ

        view = await world.service.look(ACTOR, EAST)
        assert view.key.expires_at is not None
        assert view.status == BedrockKeyStatus.WAITING_FOR_GATEWAY
        # Opening a page changes nothing in Azure, however long it's been.
        world.clock.forward(hours=1)
        await world.service.look(ACTOR, EAST)
        assert world.apim.asked == []
        await world.service.refresh(ACTOR, EAST)
        assert len(world.apim.asked) == 1

    async def test_a_key_is_followed_until_its_renewal_is_turned_off(
        self, world: World  # noqa: F811
    ) -> None:
        await world.renewing()
        reads = world.vault.reads
        world.clock.forward(minutes=20)
        await world.service.run_once()
        assert world.vault.reads == reads + 1
        await world.service.turn_off(ACTOR, EAST)
        reads = world.vault.reads
        world.clock.forward(minutes=20)
        await world.service.run_once()
        assert world.vault.reads == reads

    async def test_an_unfinished_turning_on_is_followed_until_its_settled(
        self, world: World  # noqa: F811
    ) -> None:
        await world.add()
        world.vault.paste(LONG_TERM_KEY)

        async def lost(*_: Any, **__: Any) -> None:
            raise SecretMaybeStoredError("MOSAIC lost touch with Key Vault.")

        world.vault.put = lost  # type: ignore[method-assign]
        world.service = world.start()
        with pytest.raises(UpstreamError):
            await world.service.turn_on(ACTOR, EAST, ROLE)
        assert (await world.record()).followed
        world.clock.forward(minutes=3)
        await world.service.run_once()
        assert (await world.record()).turning_on is None
        # Nothing was stored, so there's nothing left to follow.
        reads = world.vault.reads
        world.clock.forward(minutes=20)
        await world.service.run_once()
        assert world.vault.reads == reads

    async def test_nobody_is_told_a_key_expired_that_may_have_been_replaced(
        self, world: World  # noqa: F811
    ) -> None:
        await world.add(key_stored_by_mosaic=False)
        world.vault.paste(short_term(world.clock))
        world.apim.last_read = START + timedelta(seconds=5)
        await world.service.look(ACTOR, EAST)
        assert await world.status() == BedrockKeyStatus.CURRENT
        # Their own automation stores the next one, and nobody opens the page.
        world.clock.forward(hours=11)
        world.vault.paste(short_term(world.clock))
        world.apim.last_read = world.clock() + timedelta(seconds=5)
        world.clock.forward(hours=2)
        assert await world.status() == BedrockKeyStatus.NEEDS_LOOK
        # A look that can't see the vault doesn't say that nobody replaced it, either.
        world.vault.read_error = UpstreamError("down")
        view = await world.service.look(ACTOR, EAST)
        assert (view.status, view.observe_error is None) == (BedrockKeyStatus.NEEDS_LOOK, False)
        world.vault.read_error = None
        assert (await world.service.look(ACTOR, EAST)).status == BedrockKeyStatus.CURRENT

    async def test_a_key_only_mosaic_replaces_does_expire_unseen(
        self, world: World  # noqa: F811
    ) -> None:
        await world.add()
        world.vault.paste(short_term(world.clock))
        await world.service.look(ACTOR, EAST)
        world.clock.forward(hours=13)
        assert await world.status() == BedrockKeyStatus.EXPIRED

    async def test_a_replaced_key_is_never_left_waiting_for_a_read_that_happened(
        self, world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        await world.add()
        endpoint = await endpoint_of(world)

        async def at_once(_: str) -> None:
            world.apim.asked.append(world.clock())
            world.apim.last_read = world.clock()

        monkeypatch.setattr(world.apim, "refresh_named_value", at_once)
        # Stored, looked at and asked for within one second. Nobody asks a second time.
        world.clock.forward(seconds=0.2)
        world.vault.paste(short_term(world.clock))
        world.clock.forward(seconds=0.3)
        await world.service.key_changed(endpoint)
        assert len(world.apim.asked) == 1
        assert await world.status() == BedrockKeyStatus.CURRENT

    async def test_a_gateway_nobody_looked_at_since_isnt_called_late(
        self, world: World  # noqa: F811
    ) -> None:
        await world.add()
        endpoint = await endpoint_of(world)
        world.apim.prompt = False
        world.vault.paste(short_term(world.clock))
        await world.service.key_changed(endpoint)
        assert await world.status() == BedrockKeyStatus.WAITING_FOR_GATEWAY
        world.clock.forward(hours=4, minutes=6)
        assert await world.status() == BedrockKeyStatus.NEEDS_LOOK
        assert (await world.service.look(ACTOR, EAST)).status == BedrockKeyStatus.GATEWAY_LATE


class TestOneRoleForOneUse:
    @pytest.fixture
    def billing(self, world: World) -> PricingService:  # noqa: F811
        prices = InMemoryPricingRepository()
        service = PricingService(
            prices, endpoint_repository=world.endpoints, gateway_repository=world.gateways,
            clock=world.clock,
        )

        async def roles(tenant_id: str) -> set[str]:
            return {
                str(item.aws_role_arn) for item in await prices.list_billing_connections(tenant_id)
            }

        world.service._billing_roles = roles
        return service

    def request(self, role: str = ROLE) -> BillingConnectionCreate:
        return BillingConnectionCreate.model_validate({
            "name": "AWS costs", "provider": "aws", "pricingCloud": "aws",
            "awsAccountId": "111122223333", "awsRoleArn": role,
            "awsAudience": "api://AzureADTokenExchange", "awsRegion": "us-east-1",
            "awsCurBucket": "contoso-cur", "awsCurPrefix": "cur", "awsExportName": "mosaic",
            "costNoticeAcknowledged": True,
        })

    @pytest.mark.parametrize("written", [ROLE, ROLE.replace("mosaic", "Mosaic")])
    async def test_a_connection_cant_take_a_role_that_makes_keys(
        self, world: World, billing: PricingService, written: str  # noqa: F811
    ) -> None:
        await world.renewing()
        with pytest.raises(ConflictError, match="Bedrock") as refused:
            await billing.create_billing_connection(ACTOR, self.request(written))
        assert refused.value.details["reason"] == "roleInUse"
        assert await billing._repository.list_billing_connections(TENANT) == []

        other = await billing.create_billing_connection(ACTOR, self.request(SECOND_ROLE))
        with pytest.raises(ConflictError, match="Bedrock"):
            await billing.update_billing_connection(
                ACTOR, other.id, BillingConnectionUpdate.model_validate({"awsRoleArn": written})
            )
        [kept] = await billing._repository.list_billing_connections(TENANT)
        assert kept.aws_role_arn == SECOND_ROLE

        await world.service.turn_off(ACTOR, EAST)
        await billing.create_billing_connection(ACTOR, self.request(written))

    async def test_a_connection_cant_take_a_role_while_its_first_key_is_stored(
        self, world: World, billing: PricingService, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        monkeypatch.setattr(model_access, "SCOPE_LEASE_BACKOFF_SECONDS", 0)
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        held, put = Held(), world.vault.put

        async def slow(*args: Any, **kwargs: Any) -> None:
            await held.wait()
            await put(*args, **kwargs)

        monkeypatch.setattr(world.vault, "put", slow)

        async def connect() -> None:
            with pytest.raises(ConflictError):
                await billing.create_billing_connection(ACTOR, self.request())

        await during(held, world.service.turn_on(ACTOR, EAST, ROLE), connect)
        assert (await world.view()).renewal == RenewalSwitch.ON
        assert await billing._repository.list_billing_connections(TENANT) == []

    async def test_renewal_cant_take_a_role_while_a_connection_is_saved(
        self, world: World, billing: PricingService, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        monkeypatch.setattr(model_access, "SCOPE_LEASE_BACKOFF_SECONDS", 0)
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        held, create = Held(), billing._repository.create_billing_connection

        async def slow(*args: Any, **kwargs: Any) -> Any:
            await held.wait()
            return await create(*args, **kwargs)

        monkeypatch.setattr(billing._repository, "create_billing_connection", slow)

        async def turn_on() -> None:
            with pytest.raises(ConflictError):
                await world.service.turn_on(ACTOR, EAST, ROLE)

        await during(held, billing.create_billing_connection(ACTOR, self.request()), turn_on)
        assert world.vault.made_by_mosaic == 0
        assert (await world.view()).renewal == RenewalSwitch.OFF

    async def save(self, billing: PricingService, how: str, **fields: Any) -> Any:
        """Give a connection ``ROLE``: a new one, or one that has another role."""

        if how == "create":
            request = self.request().model_copy(update=fields)
            return await billing.create_billing_connection(ACTOR, request)
        [saved] = await billing._repository.list_billing_connections(TENANT)
        change = BillingConnectionUpdate(aws_role_arn=ROLE, **fields)
        return await billing.update_billing_connection(ACTOR, saved.id, change)

    @pytest.mark.parametrize("how", ["create", "update"])
    async def test_a_save_that_outlasts_its_lease_never_shares_a_role(
        self, world: World, billing: PricingService, how: str,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The same proportions as the real ones, a hundred times faster.
        monkeypatch.setattr(pricing, "SCOPE_LEASE_SECONDS", 0.6)
        monkeypatch.setattr(pricing, "ROLE_SAVE_SECONDS", 0.3, raising=False)
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        if how == "update":
            await billing.create_billing_connection(ACTOR, self.request(SECOND_ROLE))
        name = f"{'create' if how == 'create' else 'save'}_billing_connection"
        held, write = Held(), getattr(billing._repository, name)

        async def slow(*args: Any, **kwargs: Any) -> Any:
            await held.wait()
            return await write(*args, **kwargs)

        monkeypatch.setattr(billing._repository, name, slow)

        async def turn_on() -> None:
            await asyncio.sleep(0.7)
            await world.service.turn_on(ACTOR, EAST, ROLE)

        saving = await during(held, self.save(billing, how), turn_on)
        assert (await world.view()).renewal == RenewalSwitch.ON
        roles = [
            item.aws_role_arn for item in await billing._repository.list_billing_connections(TENANT)
        ]
        assert ROLE not in roles, "one role does two things"
        assert isinstance(saving, UpstreamError)
        assert "couldn't tell whether" in str(saving)

    @pytest.mark.parametrize("how", ["create", "update"])
    async def test_a_save_whose_answer_is_late_keeps_what_it_may_need(
        self, world: World, billing: PricingService, how: str,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(pricing, "ROLE_SAVE_SECONDS", 0.05, raising=False)
        if how == "update":
            await billing.create_billing_connection(ACTOR, self.request(SECOND_ROLE))
        name = f"{'create' if how == 'create' else 'save'}_billing_connection"
        held, write = Held(), getattr(billing._repository, name)

        async def answers_late(*args: Any, **kwargs: Any) -> Any:
            saved = await write(*args, **kwargs)
            await held.wait()
            return saved

        monkeypatch.setattr(billing._repository, name, answers_late)
        saving = await during(
            held, self.save(billing, how, credential_secret=SecretStr("a-fictional-credential")),
            lambda: asyncio.sleep(0.2),
        )
        # It was saved, and MOSAIC can't know. So it says that, and keeps the credential.
        assert isinstance(saving, UpstreamError)
        assert "couldn't tell whether" in str(saving)
        [saved] = await billing._repository.list_billing_connections(TENANT)
        assert saved.aws_role_arn == ROLE
        assert await billing._default_secret_store.read(saved.credential_secret_uri)

    async def test_a_lease_that_is_slow_to_renew_saves_nothing(
        self, world: World, billing: PricingService, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        monkeypatch.setattr(pricing, "ROLE_LEASE_SECONDS", 0.05, raising=False)
        held = Held()

        async def slow(*args: Any, **kwargs: Any) -> None:
            await held.wait()

        monkeypatch.setattr(world.gateways, "renew_scope_lease", slow)
        credential = SecretStr("a-fictional-credential")
        saving = await during(
            held, self.save(billing, "create", credential_secret=credential),
            lambda: asyncio.sleep(0.2),
        )
        assert isinstance(saving, ConflictError)
        assert await billing._repository.list_billing_connections(TENANT) == []
        assert billing._default_secret_store.values == {}

    @pytest.mark.parametrize("how", ["create", "update"])
    @pytest.mark.parametrize("fails", ["release", "late save and release", "answer"])
    async def test_a_failure_after_a_save_never_deletes_its_credential(
        self, world: World, billing: PricingService, how: str, fails: str,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        if how == "update":
            await billing.create_billing_connection(ACTOR, self.request(SECOND_ROLE))
        name = f"{'create' if how == 'create' else 'save'}_billing_connection"
        write = getattr(billing._repository, name)

        async def broken(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("the database went away")

        async def saves_first(*args: Any, **kwargs: Any) -> Any:
            await write(*args, **kwargs)
            if fails == "answer":
                raise RuntimeError("the database went away")
            await asyncio.sleep(5)

        if fails != "answer":
            monkeypatch.setattr(world.gateways, "release_scope_lease", broken)
        if fails != "release":
            monkeypatch.setattr(pricing, "ROLE_SAVE_SECONDS", 0.05)
            monkeypatch.setattr(billing._repository, name, saves_first)
        [result] = await asyncio.gather(
            self.save(billing, how, credential_secret=SecretStr("a-fictional-credential")),
            return_exceptions=True,
        )
        [saved] = await billing._repository.list_billing_connections(TENANT)
        assert saved.aws_role_arn == ROLE
        assert saved.credential_secret_uri in billing._default_secret_store.values
        if fails == "release":
            assert result.id == saved.id
        elif fails == "late save and release":
            assert "couldn't tell whether" in str(result)

    @pytest.mark.parametrize("how", ["create", "update"])
    async def test_a_save_that_never_began_leaves_no_credential_behind(
        self, world: World, billing: PricingService, how: str,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        if how == "update":
            await billing.create_billing_connection(ACTOR, self.request(SECOND_ROLE))

        async def broken(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("the database went away")

        monkeypatch.setattr(world.endpoints, "list_bedrock_keys", broken)
        with pytest.raises(RuntimeError):
            await self.save(billing, how, credential_secret=SecretStr("a-fictional-credential"))
        assert billing._default_secret_store.values == {}

    async def test_a_refused_save_leaves_no_credential_behind(
        self, billing: PricingService, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def refused(*args: Any, **kwargs: Any) -> None:
            raise ConflictError("A billing connection with this ID already exists")

        monkeypatch.setattr(billing._repository, "create_billing_connection", refused)
        credential = SecretStr("a-fictional-credential")
        with pytest.raises(ConflictError):
            await self.save(billing, "create", credential_secret=credential)
        assert billing._default_secret_store.values == {}

    async def test_a_change_to_anything_else_waits_for_nobody(
        self, world: World, billing: PricingService  # noqa: F811
    ) -> None:
        saved = await billing.create_billing_connection(ACTOR, self.request(SECOND_ROLE))
        await world.gateways.acquire_scope_lease(TENANT, ROLE_SCOPE, "a-key", lease_seconds=60)
        renamed = await billing.update_billing_connection(
            ACTOR, saved.id, BillingConnectionUpdate.model_validate({"name": "Costs"})
        )
        assert renamed.name == "Costs"


async def test_a_pass_lists_what_is_published_once(
    world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    await world.add()
    await world.follow()
    for region in ("west", "north", "south"):
        await world.add(f"endpoint-{region}", published=False)
        await world.follow(f"endpoint-{region}")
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
