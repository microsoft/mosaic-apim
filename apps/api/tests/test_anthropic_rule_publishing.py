"""A model isn't published with the Anthropic sign-in rule MOSAIC reads billing figures with.

Neither side can save the other's rule, so only a record that was written without that guard, such
as one of an earlier API, gets here. ``_share`` writes such a record. Nothing is sent to Anthropic,
Microsoft Entra or Azure.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import replace
from functools import partial

import pytest
from apim_double import APIM_PRINCIPAL_ID
from mosaic_api.billing_pricing import AnthropicBillingSignIn
from mosaic_api.domain import ModelEndpointUpdate, PublicationUpdate, PublishRunStatus
from mosaic_api.errors import ConflictError
from mosaic_api.integrations import generative_protocols
from mosaic_api.services.anthropic_rules import billing_connections_with_rule
from test_anthropic_api import SONNET
from test_anthropic_billing_connection import BODY, PATH, SIGN_IN, World, _app
from test_anthropic_federation import _create, _federation, _harness
from test_key_endpoints import ACTOR
from test_key_publishing import KeyHarness

# The endpoint's, as Anthropic takes it: whatever its capitals.
SHARED = SIGN_IN.model_copy(update={"rule_id": "fdrl_01FICTIONAL"})
WHY = (
    "The billing connection Claude signs in with this rule, which can manage the whole Anthropic "
    "organization. A gateway must never have it."
)
# The scope goes first. Once billing has left the rule, MOSAIC sees nothing wrong with it.
FREE_THE_RULE = (
    "first take the org:admin scope off this rule in the Claude Console, and only then give every "
    "billing connection that uses it another rule or delete the connection. Billing loses nothing "
    "by that order, because it already can't use a rule that an endpoint has. After both steps,"
)
# A publication keeps its endpoint from the start, so another one needs a publication of its own.
REFUSED = (
    f"{WHY} To publish this model, make a new publication from an endpoint with a rule of its own, "
    f"because this one keeps its endpoint. Or {FREE_THE_RULE} review this one again. But if a "
    "model was published with this rule before, from this endpoint or another, the gateway may "
    "still have a token from this rule. In that case, use an endpoint with a rule of its own, or "
    "don't apply until that token has run out, up to 24 hours after you take the scope off."
)
SETTINGS_REFUSED = (
    f"{WHY} To change this endpoint's Anthropic settings, {FREE_THE_RULE} try again. If a model "
    "from this endpoint is published, unpublish it to cut all access to it at once."
)
WAYS_OUT = (
    " This model is already published, so no change to it can be applied, not even one that takes "
    f"someone's access away. To cut all access at once, unpublish the model. To keep it, "
    f"{FREE_THE_RULE} apply again. The gateway can use a token it already has until that "
    "expires, up to 24 hours later. Applying doesn't change that, so there's no reason to wait "
    "before you apply."
)


def _prove(monkeypatch: pytest.MonkeyPatch) -> None:
    """Open Apply for this sign-in, as evidence from a real gateway would."""

    monkeypatch.setattr(
        generative_protocols,
        "RUNTIME_PROOFS",
        tuple(replace(p, record="offline-test") for p in generative_protocols.RUNTIME_PROOFS),
    )


@pytest.fixture
def world() -> World:
    return World()


async def _publisher(world: World) -> tuple[KeyHarness, str]:
    """A gateway, and a draft of a model on an endpoint that signs in without a key."""

    harness = await _harness(world=world.keys)
    look = partial(billing_connections_with_rule, world.repository)
    harness.service._billing_rule_users = look
    return harness, await harness.publish(SONNET)


async def _share(world: World, name: str = "Claude") -> str:
    connection = await world.connect(name)
    _move(world, connection.id, SHARED)
    return connection.id


def _move(world: World, connection_id: str, sign_in: AnthropicBillingSignIn) -> None:
    saved = world.repository.anthropic_billing_connections[(ACTOR.tenant_id, connection_id)]
    saved.sign_in = sign_in


def _token_keys(harness: KeyHarness) -> set[str]:
    """What the gateway keeps its Anthropic tokens under."""

    return set(re.findall(r"mosaic-exchange:[0-9a-f]{32}", json.dumps(harness.apim.written)))


async def _refused(ask: Callable[[], Awaitable[object]]) -> str:
    with pytest.raises(ConflictError) as raised:
        await ask()
    assert raised.value.details["reason"] == "ruleInUse"
    return raised.value.summary


@pytest.mark.parametrize("proven", [False, True])
async def test_a_review_refuses_the_rule_billing_uses(
    world: World, monkeypatch: pytest.MonkeyPatch, proven: bool
) -> None:
    if proven:
        _prove(monkeypatch)
    harness, publication_id = await _publisher(world)
    await _share(world)
    assert await _refused(lambda: harness.service.plan(ACTOR, publication_id)) == REFUSED
    assert harness.apim.written == {}


@pytest.mark.parametrize("way_out", ["another endpoint", "another rule", "delete"])
async def test_a_model_that_is_not_published_yet_has_its_ways_out(
    world: World, monkeypatch: pytest.MonkeyPatch, way_out: str
) -> None:
    _prove(monkeypatch)
    harness, publication_id = await _publisher(world)
    connection_id = await _share(world)
    review = partial(harness.service.plan, ACTOR, publication_id)
    assert await _refused(review) == REFUSED
    if way_out == "another endpoint":
        own = _federation((harness.gateway_id, APIM_PRINCIPAL_ID), ruleId="fdrl_01ItsOwn")
        second = await harness.world.service.register(ACTOR, _create(own, name="Second"))
        # The endpoint alone changes nothing for this one. A new publication is what works.
        assert await _refused(review) == REFUSED
        publication_id = await harness.publish(SONNET, model_endpoint_id=second.id)
    elif way_out == "another rule":
        _move(world, connection_id, SIGN_IN)
    else:
        await world.billing.delete(ACTOR, connection_id)
    run = await harness.apply(publication_id)
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors


@pytest.mark.parametrize("stale", [False, True])
async def test_a_reviewed_plan_is_not_applied_once_billing_has_its_rule(
    world: World, monkeypatch: pytest.MonkeyPatch, stale: bool
) -> None:
    _prove(monkeypatch)
    harness, publication_id = await _publisher(world)
    plan = await harness.service.plan(ACTOR, publication_id)
    await _share(world)
    if stale:
        # Said first: a new review, which a changed publication needs, would be refused too.
        change = PublicationUpdate(display_name="Another name")
        await harness.service.update(ACTOR, publication_id, change)
    apply = partial(harness.service.apply, ACTOR, publication_id, plan.id)
    assert await _refused(apply) == REFUSED
    assert harness.apim.written == {}


async def test_a_connection_that_turns_up_while_apply_runs_its_checks_stops_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prove(monkeypatch)
    harness, publication_id = await _publisher(world)
    plan = await harness.service.plan(ACTOR, publication_id)
    shared: list[str] = []

    async def meanwhile() -> None:
        shared.append(await _share(world))

    apply = partial(harness.service.apply, ACTOR, publication_id, plan.id)
    assert await _refused(partial(apply, authorize=meanwhile)) == REFUSED
    assert len(shared) == 1
    assert harness.apim.written == {}
    # Nothing was started, so a later Apply isn't held up.
    await world.billing.delete(ACTOR, shared[0])
    run = await harness.apply(publication_id)
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors


async def test_billing_cannot_take_the_rule_between_the_review_and_the_apply(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Why Apply doesn't hold the lease on rules: the endpoint is saved, so billing sees it."""

    _prove(monkeypatch)
    harness, publication_id = await _publisher(world)
    plan = await harness.service.plan(ACTOR, publication_id)
    refusals: list[str] = []

    async def meanwhile() -> None:
        with pytest.raises(ConflictError, match="Claude without a key sign in with this") as said:
            await world.connect(signIn=SHARED.model_dump(by_alias=True))
        refusals.append(said.value.summary)

    run = await harness.service.apply(ACTOR, publication_id, plan.id, authorize=meanwhile)
    await harness.service.wait_for_idle()
    finished = await harness.service.get_run(ACTOR, run.id)
    assert (len(refusals), finished.status) == (1, PublishRunStatus.SUCCEEDED)


@pytest.mark.parametrize("way_out", ["another rule", "delete", "unpublish"])
async def test_a_published_model_that_came_to_share_the_rule_has_its_ways_out(
    world: World, monkeypatch: pytest.MonkeyPatch, way_out: str
) -> None:
    _prove(monkeypatch)
    harness, publication_id = await _publisher(world)
    service = harness.service
    assert (await harness.apply(publication_id)).status == PublishRunStatus.SUCCEEDED
    plan = await service.plan(ACTOR, publication_id)
    connection_id = await _share(world)
    written, kept_under = dict(harness.apim.written), _token_keys(harness)
    assert await _refused(lambda: service.plan(ACTOR, publication_id)) == WHY + WAYS_OUT
    apply = partial(service.apply, ACTOR, publication_id, plan.id)
    assert await _refused(apply) == WHY + WAYS_OUT
    assert harness.apim.written == written

    if way_out == "unpublish":
        review = await service.plan_unpublish(ACTOR, publication_id)
        run = await service.unpublish(ACTOR, publication_id, review.id)
        await service.wait_for_idle()
        assert (await service.get_run(ACTOR, run.id)).status == PublishRunStatus.SUCCEEDED
        publication = await service.get_publication(ACTOR, publication_id)
        assert not publication.may_own_gateway_state()
        # It's a draft again, so what's said about a published model is gone.
        assert await _refused(lambda: service.plan(ACTOR, publication_id)) == REFUSED
        # Why it says to wait now: published again, the gateway looks for the same old token.
        await world.billing.delete(ACTOR, connection_id)
        harness.apim.written.clear()
        assert (await harness.apply(publication_id)).status == PublishRunStatus.SUCCEEDED
        assert _token_keys(harness) == kept_under and len(kept_under) == 1
        return
    if way_out == "delete":
        await world.billing.delete(ACTOR, connection_id)
    else:
        _move(world, connection_id, SIGN_IN)
    assert (await harness.apply(publication_id)).status == PublishRunStatus.SUCCEEDED
    # Why there's no reason to wait before applying: the old token is found as before.
    assert _token_keys(harness) == kept_under and len(kept_under) == 1


async def test_endpoints_with_the_same_sign_in_settings_share_the_gateways_token(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Why the wait is for the rule, also for an endpoint that nothing was published from."""

    _prove(monkeypatch)
    harness, publication_id = await _publisher(world)

    async def key_of(publication_id: str) -> str:
        harness.apim.written.clear()
        assert (await harness.apply(publication_id)).status == PublishRunStatus.SUCCEEDED
        [key] = _token_keys(harness)
        return key

    async def key_from(name: str, **overrides: object) -> str:
        settings = _federation((harness.gateway_id, APIM_PRINCIPAL_ID), **overrides)
        endpoint = await harness.world.service.register(ACTOR, _create(settings, name=name))
        return await key_of(await harness.publish(SONNET, model_endpoint_id=endpoint.id))

    first = await key_of(publication_id)
    assert await key_from("Same settings") == first
    assert await key_from("Its own rule", ruleId="fdrl_01ItsOwn") != first


async def test_every_connection_with_the_rule_is_named_and_has_to_go(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prove(monkeypatch)
    harness, publication_id = await _publisher(world)
    assert (await harness.apply(publication_id)).status == PublishRunStatus.SUCCEEDED
    shared = [await _share(world, name) for name in ("Claude", "Research", "Sales")]
    review = partial(harness.service.plan, ACTOR, publication_id)
    for named in (
        "The billing connections Claude, Research and Sales sign in with this rule, which can ",
        "The billing connections Research and Sales sign in with this rule, which can ",
        "The billing connection Sales signs in with this rule, which can ",
    ):
        said = await _refused(review)
        assert said.startswith(named) and said.endswith(WAYS_OUT)
        await world.billing.delete(ACTOR, shared.pop(0))
    assert (await harness.apply(publication_id)).status == PublishRunStatus.SUCCEEDED


async def test_a_saved_endpoint_needs_its_rule_freed_and_a_new_one_another_rule(
    world: World,
) -> None:
    harness, _ = await _publisher(world)
    endpoints = harness.world.service
    endpoints._billing_rule_users = partial(billing_connections_with_rule, world.repository)
    connection_id = await _share(world)
    changes = [
        ModelEndpointUpdate.model_validate({"anthropic": change})
        for change in ({"usProcessingOnly": True}, {"gateways": []})
    ]
    # Its rule can't change, and another endpoint wouldn't change this one.
    for change in changes:
        update = partial(endpoints.update, ACTOR, harness.endpoint_id, change)
        assert await _refused(update) == SETTINGS_REFUSED
    new = _create(_federation(ruleId=SHARED.rule_id), name="Second")
    said = await _refused(lambda: endpoints.register(ACTOR, new))
    assert said == f"{WHY} Create a rule for this endpoint."
    _move(world, connection_id, SIGN_IN)
    for change in changes:
        saved = await endpoints.update(ACTOR, harness.endpoint_id, change)
    assert saved.anthropic is not None and saved.anthropic.us_processing_only
    assert saved.anthropic.federation is not None and not saved.anthropic.federation.gateways


def test_the_api_gives_publishing_the_same_look_at_billings_rules() -> None:
    with _app(["Admin"]) as client:
        assert client.post(PATH, json=BODY).status_code == 201
        look = client.app.state.publishing_service._billing_rule_users  # type: ignore[attr-defined]
        assert asyncio.run(look(ACTOR.tenant_id, SIGN_IN.rule_id)) == ["Claude"]
        assert asyncio.run(look(ACTOR.tenant_id, "fdrl_01Another")) == []
