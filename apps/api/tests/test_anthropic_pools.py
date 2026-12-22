"""Pools with a member on the Anthropic API, beside Claude on Foundry and AWS Bedrock.

Foundry and AWS Bedrock serve the published ``/anthropic/v1`` paths, and Anthropic serves
``/v1``. API Management rewrites a path only before a pool chooses its member, so once a pool has an
Anthropic API member, every backend URL carries its provider's own prefix. These check the address
each member is really sent, and that US-only processing never follows a retry to another provider.
"""

import xml.etree.ElementTree as ET
from collections.abc import Iterable

import pytest
from key_vault_double import SECRET_URI
from mosaic_api.deployment_capacity import CapacityType, ProcessingScope
from mosaic_api.domain import (
    AnthropicSettings,
    ApiShape,
    DeclaredDeployment,
    EndpointAuthMode,
    ModelAccessSettings,
    ModelEndpoint,
    ModelEndpointStatus,
    ModelProvider,
    PublishRunStatus,
)
from mosaic_api.errors import ConflictError
from mosaic_api.integrations.anthropic import (
    ANTHROPIC_ORIGIN,
    ANTHROPIC_RESPONSE_HEADERS,
    CALLER_GEO_VARIABLE,
    KEY_NOT_CHECKED_MESSAGE,
    READDRESSED_WARNING,
    WORKSPACE_HEADER,
)
from mosaic_api.integrations.backend_keys import backend_key_name
from mosaic_api.model_pools import ModelPool
from mosaic_api.services.publishing import DENY_ALL_POLICY
from test_anthropic_api import _condition, _us_bodies, reached
from test_bedrock_endpoints import BEDROCK_ID, BEDROCK_URL, _add_bedrock
from test_model_pools import (
    ACTOR,
    TENANT,
    Estate,
    _candidate,
    _endpoint_id,
    _granted,
    _group,
    _member,
    _model,
    _policy,
    _xml,
)
from test_model_pools import _audit as _pool_audit
from test_pool_backend_keys import _api_policy, _fragment, _key_secret, _placements, _route
from test_pool_governed import GovernedEstate, _apply_failing

OPUS = "claude-opus-4-5"
ANTHROPIC_ID = "claude-opus-4-5-20251101"
FOUNDRY = _member("foundry-east", OPUS)
FOUNDRY_WEST = _member("foundry-west", OPUS)
BEDROCK = _member("bedrock-east", BEDROCK_ID)
DIRECT = _member("anthropic-api", ANTHROPIC_ID)
DIRECT_US = _member("anthropic-us", ANTHROPIC_ID)


async def _add_anthropic(
    estate: Estate, name: str = "anthropic-api", *, us_only: bool = False
) -> None:
    endpoint = ModelEndpoint(
        id=_endpoint_id(name),
        tenant_id=TENANT,
        name=name,
        provider=ModelProvider.ANTHROPIC,
        endpoint=ANTHROPIC_ORIGIN,
        environment="development",
        auth_mode=EndpointAuthMode.API_KEY,
        runtime_access=[_granted(estate.gateway_id)],
        anthropic=AnthropicSettings(us_processing_only=True) if us_only else None,
        declared_deployments=[
            DeclaredDeployment(
                deployment_name=ANTHROPIC_ID,
                model_name=OPUS,
                api_shape=ApiShape.ANTHROPIC_MESSAGES,
            )
        ],
    )
    await estate.endpoint_repository.save_endpoint(endpoint, _pool_audit())
    await estate.observe(name, [])
    await _key_secret(estate, name, SECRET_URI)


async def _claude_estate(built: Estate) -> Estate:
    await built.setup()
    await _add_bedrock(built)
    await _add_anthropic(built)
    await _add_anthropic(built, "anthropic-us", us_only=True)
    return built


@pytest.fixture
async def estate() -> Estate:
    return await _claude_estate(Estate())


async def _pool(
    estate: Estate, *members: dict[str, object], name: str = "Claude", **extra: object
) -> ModelPool:
    return await estate.create(name, _model(*members, public_name=OPUS), **extra)


def _urls(estate: Estate, pool: ModelPool) -> dict[str, str]:
    """Each member's backend URL, by its endpoint's name."""

    names = {_endpoint_id(name): name for name in (
        "foundry-east", "foundry-west", "bedrock-east", "anthropic-api", "anthropic-us"
    )}
    return {
        names[member.model_endpoint_id]: str(
            estate.apim.written[f"backends/{member.backend_name}"]["properties"]["url"]
        )
        for member in pool.models[0].members
    }


def _bodies(parent: ET.Element) -> list[str]:
    return [element.text or "" for element in parent.iter("set-body")]


def _attempts(route: ET.Element) -> list[ET.Element]:
    """The element that sets up each attempt, in the order they're made."""

    if route.find("set-backend-service") is not None:
        return [route]
    return [when for when in route.findall("choose/when") if when.find("set-backend-service")
            is not None]


def _restores(parents: Iterable[ET.Element]) -> list[bool]:
    return [any('body.Remove("inference_geo")' in body for body in _bodies(p)) for p in parents]


async def test_the_anthropic_api_joins_the_models_it_shares_a_name_with(estate: Estate) -> None:
    candidates = await estate.service.candidates(ACTOR, estate.gateway_id)

    claude = _group(candidates, OPUS, ApiShape.ANTHROPIC_MESSAGES)
    assert claude.model_format == "Anthropic"
    direct = _candidate(claude, "anthropic-api", ANTHROPIC_ID)
    assert direct.eligible is True, direct.reason
    assert (direct.readiness, direct.provider) == ("notConfirmed", ModelProvider.ANTHROPIC)
    assert (direct.capacity_type, direct.processing_scope) == (
        CapacityType.PAY_AS_YOU_GO,
        ProcessingScope.GLOBAL,
    )
    us = _candidate(claude, "anthropic-us", ANTHROPIC_ID)
    assert us.processing_scope == ProcessingScope.DATA_ZONE


async def test_every_member_is_sent_its_providers_own_path(estate: Estate) -> None:
    pool = await _pool(estate, FOUNDRY, BEDROCK, DIRECT)
    await estate.publish(pool.id)
    assert estate.apim.dangling_references == []

    urls = _urls(estate, pool)
    assert urls["bedrock-east"] == f"{BEDROCK_URL}/anthropic/v1"
    assert urls["anthropic-api"] == "https://api.anthropic.com/v1"
    fragment = _xml(_fragment(estate, pool))
    sent = {name: reached(fragment, url) for name, url in urls.items()}
    assert sent["anthropic-api"] == {
        "messages": "https://api.anthropic.com/v1/messages",
        "count-tokens": "https://api.anthropic.com/v1/messages/count_tokens",
    }
    assert sent["bedrock-east"]["messages"] == f"{BEDROCK_URL}/anthropic/v1/messages"
    assert sent["foundry-east"]["messages"].endswith("/anthropic/v1/messages")
    assert sent["foundry-east"]["messages"].count("/anthropic/v1") == 1
    assert [
        header.get("exists-action")
        for header in fragment.iter("set-header")
        if header.get("name") == WORKSPACE_HEADER
    ] == ["delete"]
    # Each published route is rewritten once, before a member is chosen.
    assert len(list(fragment.iter("rewrite-uri"))) == 2
    assert list(_api_policy(estate, pool).iter("rewrite-uri")) == []


async def test_each_keyed_member_gets_only_its_own_key(estate: Estate) -> None:
    pool = await _pool(estate, FOUNDRY, BEDROCK, DIRECT)
    await estate.publish(pool.id)
    _, bedrock, direct = pool.models[0].members

    placed = {
        backend: headers
        for _, backend, headers in _placements(_route(_api_policy(estate, pool), pool.models[0].id))
    }

    for member in (bedrock, direct):
        key = f"{{{{{backend_key_name(member.backend_name)}}}}}"
        assert placed[member.backend_name] == [
            ("Authorization", "delete", None),
            ("x-api-key", "override", key),
        ]


async def test_members_are_told_apart_only_by_mosaic(estate: Estate) -> None:
    pool = await _pool(estate, FOUNDRY, DIRECT)
    await estate.publish(pool.id)

    removed = {
        (header.get("name") or "").casefold()
        for header in _api_policy(estate, pool).findall("outbound/set-header")
        if header.get("exists-action") == "delete"
    }
    assert set(ANTHROPIC_RESPONSE_HEADERS) <= removed


async def test_the_review_informs_and_never_blocks(estate: Estate) -> None:
    pool = await _pool(estate, FOUNDRY, DIRECT, DIRECT_US)

    detail = await estate.service.detail(ACTOR, pool.id)

    assert detail.problems == []
    [anywhere] = [item for item in detail.warnings if item.startswith(
        f"{ANTHROPIC_ID} on anthropic-api is on the Anthropic API")]
    assert "outside Azure" in anywhere and "outside the United States" in anywhere
    [us] = [item for item in detail.warnings if item.startswith(
        f"{ANTHROPIC_ID} on anthropic-us is on the Anthropic API")]
    assert "US-only processing, which costs 10% more" in us
    assert "outside the United States" not in us
    views = {member.endpoint_name: member for member in detail.models[0].members}
    assert (views["anthropic-api"].readiness, views["anthropic-api"].readiness_message) == (
        "notConfirmed",
        KEY_NOT_CHECKED_MESSAGE,
    )


async def test_a_member_is_ready_once_anthropic_accepted_its_key(estate: Estate) -> None:
    pool = await _pool(estate, FOUNDRY, DIRECT, DIRECT_US)
    for name, accepted, message in (
        ("anthropic-api", True, "Anthropic accepted the API key."),
        ("anthropic-us", False, "Anthropic refused the API key (HTTP 401)."),
    ):
        endpoint = await estate.endpoint_repository.get_endpoint(
            ACTOR.tenant_id, _endpoint_id(name)
        )
        assert endpoint is not None
        access = endpoint.access.model_copy(update={"can_read": accepted, "message": message})
        status = ModelEndpointStatus.CONNECTED if accepted else ModelEndpointStatus.UNAUTHORIZED
        await estate.endpoint_repository.record_endpoint_state(
            endpoint.model_copy(update={"access": access, "status": status})
        )

    detail = await estate.service.detail(ACTOR, pool.id)

    views = {member.endpoint_name: member for member in detail.models[0].members}
    assert views["anthropic-api"].readiness == "ready"
    # A refused key is said plainly, and still doesn't stop the pool from being published.
    assert (views["anthropic-us"].readiness, views["anthropic-us"].readiness_message) == (
        "notConfirmed",
        "Anthropic refused the API key (HTTP 401).",
    )
    assert detail.problems == []


async def test_us_processing_is_asked_of_the_member_that_requires_it(estate: Estate) -> None:
    pool = await _pool(estate, DIRECT_US, BEDROCK, pool_type="linear")
    await estate.publish(pool.id)

    variables = {
        item.get("name"): item.get("value") or ""
        for item in _xml(_fragment(estate, pool)).iter("set-variable")
    }
    assert '["inference_geo"]' in variables[CALLER_GEO_VARIABLE]
    first, second = _attempts(_route(_api_policy(estate, pool), pool.models[0].id))
    assert len(_us_bodies(first)) == 1
    # AWS Bedrock doesn't take the field, so the retry puts back what the caller sent.
    assert _us_bodies(second) == []
    assert _restores([first, second]) == [False, True]


async def test_a_member_tried_before_it_never_sees_the_us_requirement(estate: Estate) -> None:
    pool = await _pool(estate, BEDROCK, DIRECT_US, pool_type="linear")
    await estate.publish(pool.id)

    first, second = _attempts(_route(_api_policy(estate, pool), pool.models[0].id))

    assert not any("inference_geo" in body for body in _bodies(first))
    assert len(_us_bodies(second)) == 1


async def test_what_a_caller_asks_for_passes_through_when_nothing_requires_it(
    estate: Estate,
) -> None:
    pool = await _pool(estate, FOUNDRY, DIRECT)
    await estate.publish(pool.id)
    assert "inference_geo" not in _fragment(estate, pool)
    assert "inference_geo" not in _policy(
        estate.apim, f"apis/{pool.api_name}/policies/policy"
    )


async def test_a_pool_without_the_anthropic_api_is_published_as_before(estate: Estate) -> None:
    pool = await _pool(estate, FOUNDRY, BEDROCK)
    await estate.publish(pool.id)

    urls = _urls(estate, pool)
    assert urls["bedrock-east"] == BEDROCK_URL
    assert "/anthropic" not in urls["foundry-east"]
    fragment = _xml(_fragment(estate, pool))
    assert list(fragment.iter("rewrite-uri")) == []
    policy = _policy(estate.apim, f"apis/{pool.api_name}/policies/policy")
    assert not any(header in policy for header in ANTHROPIC_RESPONSE_HEADERS)
    assert _condition("count-tokens") not in policy


async def test_joining_or_leaving_an_applied_pool_warns_that_addresses_change(
    estate: Estate,
) -> None:
    pool = await _pool(estate, FOUNDRY, BEDROCK)
    assert READDRESSED_WARNING not in (await estate.service.plan(ACTOR, pool.id)).warnings
    await estate.publish(pool.id)
    assert READDRESSED_WARNING not in (await estate.service.plan(ACTOR, pool.id)).warnings

    joined = await estate.update(
        pool.id,
        models=[_model(FOUNDRY, BEDROCK, DIRECT, public_name=OPUS)],
    )
    assert READDRESSED_WARNING in (await estate.service.plan(ACTOR, pool.id)).warnings
    await estate.publish(joined.id)
    assert _urls(estate, joined)["bedrock-east"] == f"{BEDROCK_URL}/anthropic/v1"
    assert READDRESSED_WARNING not in (await estate.service.plan(ACTOR, pool.id)).warnings

    await estate.update(
        pool.id, models=[_model(FOUNDRY, BEDROCK, public_name=OPUS)]
    )
    assert READDRESSED_WARNING in (await estate.service.plan(ACTOR, pool.id)).warnings


async def test_changing_us_processing_makes_a_reviewed_plan_stale(estate: Estate) -> None:
    pool = await _pool(estate, FOUNDRY, DIRECT)
    plan = await estate.service.plan(ACTOR, pool.id)
    await estate.update_endpoint(
        "anthropic-api", anthropic=AnthropicSettings(us_processing_only=True)
    )

    with pytest.raises(ConflictError):
        await estate.service.apply(ACTOR, pool.id, plan.id)


async def test_a_failed_governed_apply_restores_the_route_and_the_us_requirement() -> None:
    governed = GovernedEstate()
    await _claude_estate(governed)
    await governed.set_gateway_sku("StandardV2")
    pool = await _pool(governed, FOUNDRY, DIRECT_US)
    pool = await governed.update(pool.id, governed_access=ModelAccessSettings())
    await governed.grant(pool, await governed.principal("Ada"))
    await governed.publish(pool.id)
    api_policy = f"apis/{pool.api_name}/policies/policy"
    applied = _policy(governed.apim, api_policy)
    assert 'body["inference_geo"] = "us"' in applied
    await governed.grant(pool, await governed.principal("Grace"))
    governed.apim.fail_write(f"products/{pool.product_name}")

    run = await _apply_failing(governed, pool)

    assert run.status == PublishRunStatus.FAILED
    restored = _policy(governed.apim, api_policy)
    assert restored != DENY_ALL_POLICY
    # The members keep the addresses the apply wrote, so the restored policy has to match them.
    assert 'body["inference_geo"] = "us"' in restored
    fragment = _xml(_fragment(governed, pool))
    assert reached(fragment, _urls(governed, pool)["anthropic-us"])["messages"] == (
        "https://api.anthropic.com/v1/messages"
    )
