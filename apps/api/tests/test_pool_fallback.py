"""Fallback pools: ordered tiers of different models behind one pool model (ADR 0032)."""

import xml.etree.ElementTree as ET
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from mosaic_api.domain import ApiShape, ModelProvider, PublishRunStatus
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.pool_policy import (
    MODEL_TIER_HEADER,
    SERVED_MODEL_HEADER,
    UNAVAILABLE_BODY,
    PoolRoute,
    render_pool_policy,
)
from mosaic_api.model_pools import (
    BreakerPreset,
    ModelPoolType,
    PoolMember,
    PoolMemberView,
    PoolModelSpec,
    circuit_breaker,
)
from mosaic_api.services.model_pools import intent_digest
from mosaic_api.services.pool_health import _overflow
from pool_targets import azure_target
from pydantic import ValidationError as SchemaError
from test_model_pools import (
    ACTOR,
    Estate,
    _deployment,
    _member,
    _model,
    _policy,
)


def _chain(*tiers: tuple[str, str], **extra: Any) -> dict[str, Any]:
    """A pool model whose members are (endpoint, deployment) pairs, each in its own tier."""

    return _model(
        *(
            _member(endpoint, deployment, tier=tier)
            for tier, (endpoint, deployment) in enumerate(tiers, start=1)
        ),
        **{"public_name": "contoso-chat", "display_name": "Contoso Chat", **extra},
    )


def _gpt_chain(**extra: Any) -> dict[str, Any]:
    """gpt-4o in two regions first, then gpt-4o-mini."""

    return _model(
        _member("aoai-east", "gpt-4o", tier=1),
        _member("aoai-sweden", "gpt-4o", tier=1),
        _member("aoai-east", "gpt-4o-mini", tier=2),
        **{"public_name": "contoso-chat", "display_name": "Contoso Chat", **extra},
    )


@pytest.fixture
async def estate() -> Estate:
    built = Estate()
    await built.setup()
    return built


async def test_a_fallback_pool_keeps_each_tiers_model_and_tries_tiers_in_order(
    estate: Estate,
) -> None:
    # Saved out of order: the pool keeps tier 1 first and the administrator's order within it.
    spec = _model(
        _member("aoai-east", "gpt-4o-mini", tier=2),
        _member("aoai-sweden", "gpt-4o", tier=1),
        _member("aoai-east", "gpt-4o", tier=1),
        public_name="contoso-chat",
    )
    pool = await estate.create("Chat chain", spec, pool_type="fallback")

    assert pool.pool_type == ModelPoolType.FALLBACK
    [model] = pool.models
    assert [(m.model_endpoint_id, m.deployment_name, m.tier) for m in model.members] == [
        ("ep-aoai-sweden", "gpt-4o", 1),
        ("ep-aoai-east", "gpt-4o", 1),
        ("ep-aoai-east", "gpt-4o-mini", 2),
    ]
    assert [(item.tier, item.model_name, item.expected_version) for item in model.tier_models] == [
        (1, "gpt-4o", "2024-08-06"),
        (2, "gpt-4o-mini", "2024-07-18"),
    ]
    assert (model.model_name, model.expected_version) == ("gpt-4o", "2024-08-06")
    assert model.backend_pool_name

    detail = await estate.service.detail(ACTOR, pool.id)
    [view] = detail.models
    assert [(item.tier, item.model_name) for item in view.tier_models] == [
        (1, "gpt-4o"),
        (2, "gpt-4o-mini"),
    ]
    assert [(m.deployment_name, m.tier, m.order, m.priority) for m in view.members] == [
        ("gpt-4o", 1, 1, None),
        ("gpt-4o", 1, 2, None),
        ("gpt-4o-mini", 2, 3, None),
    ]
    assert all(member.circuit_breaker for member in view.members)
    assert view.backend_pool_name is None
    assert any("falls back from gpt-4o to gpt-4o-mini" in item for item in detail.warnings)


async def test_other_pools_store_no_tiers(estate: Estate) -> None:
    pool = await estate.create("Breaker", _model(_member("aoai-east", "gpt-4o")))

    [model] = pool.models
    assert model.tier_models == []
    assert "tierModels" not in model.model_dump(by_alias=True, mode="json")
    assert [member.tier for member in model.members] == [1]


@pytest.mark.parametrize(
    ("members", "message"),
    [
        (
            [("aoai-east", "gpt-4o", 1), ("aoai-east", "gpt-4o-mini", 3)],
            "must run from 1 with none skipped",
        ),
        (
            [("aoai-east", "gpt-4o", 1), ("aoai-sweden", "gpt-4o", 2)],
            "Tiers 1 and 2 of contoso-chat both serve gpt-4o",
        ),
        (
            [("aoai-east", "gpt-4o", 1), ("aoai-east", "gpt-4o-mini", 1)],
            "Every deployment of contoso-chat must serve the same model",
        ),
        (
            [("aoai-east", "gpt-4o", 1), ("aoai-sweden", "gpt-4o-1120", 1)],
            "serve different versions",
        ),
        (
            [("aoai-east", "gpt-4o", 1), ("foundry-east", "llama-3-3-70b", 2)],
            "from the same vendor",
        ),
    ],
)
async def test_a_fallback_pool_refuses_tiers_it_cant_route(
    estate: Estate, members: list[tuple[str, str, int]], message: str
) -> None:
    spec = _model(
        *(_member(endpoint, name, tier=tier) for endpoint, name, tier in members),
        public_name="contoso-chat",
    )

    with pytest.raises(ValidationError, match=message):
        await estate.create("Chain", spec, pool_type="fallback")


async def test_a_tiers_mixed_versions_are_allowed_when_the_administrator_accepts_them(
    estate: Estate,
) -> None:
    spec = _model(
        _member("aoai-east", "gpt-4o", tier=1),
        _member("aoai-sweden", "gpt-4o-1120", tier=1),
        _member("aoai-east", "gpt-4o-mini", tier=2),
        public_name="contoso-chat",
        allow_mixed_versions=True,
    )

    pool = await estate.create("Chain", spec, pool_type="fallback")

    assert pool.models[0].tier_models[0].expected_version is None


async def test_only_a_fallback_pool_has_later_tiers(estate: Estate) -> None:
    with pytest.raises(ValidationError, match="Only a fallback pool chains models in tiers"):
        await estate.create(
            "Linear",
            _model(_member("aoai-east", "gpt-4o", tier=2), public_name="gpt-4o"),
            pool_type="linear",
        )

    pool = await estate.create("Chain", _gpt_chain(), pool_type="fallback")
    with pytest.raises(ValidationError, match="Only a fallback pool chains models in tiers"):
        await estate.update(pool.id, pool_type="linear")
    assert (await estate.pool(pool.id)).pool_type == ModelPoolType.FALLBACK

    # A chain of one tier can become any type, and its members stay in tier 1.
    single = await estate.create(
        "Single",
        _model(_member("aoai-east", "gpt-4o"), _member("aoai-sweden", "gpt-4o")),
        pool_type="fallback",
    )
    linear = await estate.update(single.id, pool_type="linear")
    assert [member.tier for member in linear.models[0].members] == [1, 1]


async def test_a_pool_that_isnt_a_chain_puts_every_member_in_tier_one() -> None:
    spec = PoolModelSpec.model_validate(
        {"members": [{"model_endpoint_id": "ep", "deployment_name": "gpt-4o"}]}
    )
    assert spec.members[0].tier == 1
    with pytest.raises(SchemaError):
        PoolModelSpec.model_validate(
            {"members": [{"model_endpoint_id": "ep", "deployment_name": "gpt-4o", "tier": 11}]}
        )


async def test_a_fallback_pool_tries_at_most_ten_deployments(estate: Estate) -> None:
    names = [f"gpt-4o-{index:02d}" for index in range(1, 11)]
    await estate.add_endpoint(
        "aoai-many",
        provider=ModelProvider.AZURE_OPENAI,
        location="eastus2",
        deployments=[_deployment(name, "gpt-4o") for name in names],
    )
    members = [_member("aoai-many", name, tier=1) for name in names]
    members.append(_member("aoai-east", "gpt-4o-mini", tier=2))

    with pytest.raises(ValidationError, match="A fallback pool tries at most 10"):
        await estate.create(
            "Chain", _model(*members, public_name="contoso-chat"), pool_type="fallback"
        )

    members[0]["drained"] = True
    pool = await estate.create(
        "Chain", _model(*members, public_name="contoso-chat"), pool_type="fallback"
    )
    assert len(pool.models[0].active_members()) == 10


async def test_publishing_a_fallback_pool_gives_each_member_its_own_breaker(
    estate: Estate,
) -> None:
    pool = await estate.create("Chat chain", _gpt_chain(), pool_type="fallback")
    model = pool.models[0]
    east, sweden, mini = model.members

    run = await estate.publish(pool.id)

    assert run.status == PublishRunStatus.SUCCEEDED
    fake = estate.apim
    assert fake.dangling_references == []
    # No backend pool: each member is a target of its own, with its own circuit breaker.
    assert f"backends/{model.backend_pool_name}" not in fake.written
    for member in (east, sweden, mini):
        backend = fake.written[f"backends/{member.backend_name}"]["properties"]
        assert backend["circuitBreaker"] == circuit_breaker(BreakerPreset.THROTTLING)
    assert (
        fake.written[f"backends/{mini.backend_name}"]["properties"]["url"]
        == "https://aoai-east.openai.azure.com/openai/deployments/gpt-4o-mini"
    )

    policy = ET.fromstring(_policy(fake, f"apis/{pool.api_name}/policies/policy"))
    retry = policy.find("backend/retry")
    assert retry is not None
    assert retry.get("count") == "2"
    # A tripped member answers 503 itself, and the request still moves on to the next one.
    assert "Backend pool" not in retry.get("condition", "")
    backends = [item.get("backend-id") for item in policy.iter("set-backend-service")]
    assert backends == [east.backend_name, sweden.backend_name, mini.backend_name]
    served = [
        (item.get("value"))
        for item in policy.iter("set-variable")
        if item.get("name") == "mosaic-pool-served-model"
    ]
    assert served == ['@("gpt-4o")', '@("gpt-4o")', '@("gpt-4o-mini")']
    tiers = [
        item.get("value")
        for item in policy.iter("set-variable")
        if item.get("name") == "mosaic-pool-tier"
    ]
    assert tiers == ["@(1)", "@(1)", "@(2)"]
    answered = policy.find("outbound/choose")
    assert answered is not None
    assert answered.find("when/set-body").text == UNAVAILABLE_BODY
    named = {item.get("name") for item in answered.findall("otherwise/set-header")}
    assert named == {SERVED_MODEL_HEADER, MODEL_TIER_HEADER}
    # The response names the model, never the deployment or region that served it.
    deleted = {
        item.get("name")
        for item in policy.findall("outbound/set-header")
        if item.get("exists-action") == "delete"
    }
    assert {"x-ms-region", "x-ms-deployment-name"} <= deleted


async def test_a_consumption_gateway_runs_a_fallback_pool_without_breakers(
    estate: Estate,
) -> None:
    await estate.set_gateway_sku("Consumption")

    pool = await estate.create("Chat chain", _gpt_chain(), pool_type="fallback")
    detail = await estate.service.detail(ACTOR, pool.id)

    assert not detail.problems
    assert any("has no circuit breakers" in item for item in detail.warnings)
    assert not any(member.circuit_breaker for member in detail.models[0].members)
    candidates = await estate.service.candidates(ACTOR, estate.gateway_id)
    assert candidates.pool_types["fallback"] is None

    await estate.publish(pool.id)
    for member in pool.models[0].members:
        backend = estate.apim.written[f"backends/{member.backend_name}"]["properties"]
        assert backend.get("circuitBreaker") is None


async def test_a_body_routed_chain_rewrites_the_model_for_each_tier(estate: Estate) -> None:
    await estate.add_endpoint(
        "foundry-sonnet",
        provider=ModelProvider.AZURE_AI_FOUNDRY,
        location="eastus2",
        deployments=[
            _deployment(
                "claude-sonnet-4-5",
                "claude-sonnet-4-5",
                version="1",
                model_format="Anthropic",
                sku="GlobalStandard",
            )
        ],
    )
    spec = _chain(("foundry-east", "claude-opus-4-5"), ("foundry-sonnet", "claude-sonnet-4-5"))
    pool = await estate.create("Claude chain", spec, pool_type="fallback")

    assert pool.api_shape == ApiShape.ANTHROPIC_MESSAGES
    await estate.publish(pool.id)
    policy = ET.fromstring(_policy(estate.apim, f"apis/{pool.api_name}/policies/policy"))
    backend = policy.find("backend")
    assert backend is not None
    bodies = [item.text or "" for item in backend.iter("set-body")]
    assert len(bodies) == 2
    assert r'\"model\":\"claude-opus-4-5\"' in bodies[0]
    assert r'\"model\":\"claude-sonnet-4-5\"' in bodies[1]


async def test_tiers_are_part_of_what_a_fallback_pool_asks_the_gateway_to_run(
    estate: Estate,
) -> None:
    pool = await estate.create("Chat chain", _gpt_chain(), pool_type="fallback")
    before = intent_digest(pool)
    reordered = await estate.update(
        pool.id,
        models=[
            _model(
                _member("aoai-east", "gpt-4o-mini", tier=1),
                _member("aoai-east", "gpt-4o", tier=2),
                _member("aoai-sweden", "gpt-4o", tier=2),
                public_name="contoso-chat",
            )
        ],
    )
    assert intent_digest(reordered) != before
    assert [item.model_name for item in reordered.models[0].tier_models] == [
        "gpt-4o-mini",
        "gpt-4o",
    ]


async def test_the_plan_warns_where_a_later_tier_falls_short_of_the_first(
    estate: Estate,
) -> None:
    await estate.observe(
        "aoai-east",
        [
            _deployment(
                "gpt-4o",
                "gpt-4o",
                capabilities={
                    "chatCompletion": "true",
                    "jsonSchemaResponse": "true",
                    "maxContextToken": "128000",
                    "maxOutputToken": "16384",
                },
            ),
            _deployment(
                "gpt-4o-mini",
                "gpt-4o-mini",
                version="2024-07-18",
                capabilities={
                    "chatCompletion": "true",
                    "maxContextToken": "64000",
                    "maxOutputToken": "16384",
                },
            ),
        ],
    )
    pool = await estate.create(
        "Chat chain",
        _chain(("aoai-east", "gpt-4o"), ("aoai-east", "gpt-4o-mini")),
        pool_type="fallback",
    )

    plan = await estate.service.plan(ACTOR, pool.id)

    assert any("falls back from gpt-4o to gpt-4o-mini" in item for item in plan.warnings)
    assert any(
        "takes up to 64,000 context tokens, fewer than gpt-4o's 128,000" in item
        for item in plan.warnings
    )
    assert not any("output tokens" in item for item in plan.warnings)
    assert any("doesn't report jsonSchemaResponse" in item for item in plan.warnings)


async def test_the_plan_says_when_it_cant_compare_tiers(estate: Estate) -> None:
    await estate.observe(
        "aoai-sweden",
        [_deployment("gpt-4o-1120", "gpt-4o-mini", version="2024-07-18", capabilities={})],
    )
    pool = await estate.create(
        "Chat chain",
        _chain(("aoai-east", "gpt-4o"), ("aoai-sweden", "gpt-4o-1120")),
        pool_type="fallback",
    )

    detail = await estate.service.detail(ACTOR, pool.id)

    assert any(
        "MOSAIC can't compare what gpt-4o and gpt-4o-mini" in item
        and "gpt-4o-1120 on aoai-sweden" in item
        for item in detail.warnings
    )


class _Prices:
    """A pricer that knows a token price for each deployment, keyed as the pricer keys them."""

    def __init__(self, prices: dict[str, tuple[float, float] | None]) -> None:
        self.prices = {key.casefold(): value for key, value in prices.items()}

    def rate(self, key: str, day: date) -> Any:
        found = self.prices.get(key.casefold())
        if found is None:
            return SimpleNamespace(kind="unpriced", entry=None)
        return SimpleNamespace(
            kind="tokens",
            entry=SimpleNamespace(input_per_million=found[0], output_per_million=found[1]),
        )


async def test_the_plan_warns_when_a_later_tier_costs_more(estate: Estate) -> None:
    prices = _Prices(
        {
            "ep-aoai-east/gpt-4o-mini": (0.15, 0.6),
            "ep-aoai-east/gpt-4o": (2.5, 10.0),
            "ep-aoai-sweden/gpt-4o": (3.025, 12.1),
        }
    )
    asked: list[list[str]] = []

    async def pricer(tenant_id: str, endpoint_ids: Any) -> Any:
        asked.append(list(endpoint_ids))
        return prices

    estate.service.use_pricer(pricer)
    cheap_first = await estate.create(
        "Cheap first",
        _model(
            _member("aoai-east", "gpt-4o-mini", tier=1),
            _member("aoai-east", "gpt-4o", tier=2),
            _member("aoai-sweden", "gpt-4o", tier=2),
            public_name="contoso-chat",
        ),
        pool_type="fallback",
    )

    detail = await estate.service.detail(ACTOR, cheap_first.id)

    [warning] = [item for item in detail.warnings if "costs more per token" in item]
    # The dearest member of a tier is what its calls may cost.
    assert "Tier 2 of contoso-chat, gpt-4o, costs more per token than gpt-4o-mini" in warning
    assert "3.025 in and 12.1 out per million tokens, against 0.15 and 0.6" in warning
    assert "cost center budgets rise faster" in warning
    assert asked == [["ep-aoai-east", "ep-aoai-sweden"]]

    cheaper_later = await estate.create("Cheaper later", _gpt_chain(), pool_type="fallback")
    detail = await estate.service.detail(ACTOR, cheaper_later.id)
    assert not any("costs more per token" in item for item in detail.warnings)

    # A tier MOSAIC can't price isn't compared, and a pricer that fails never stops a plan.
    prices.prices.pop("ep-aoai-east/gpt-4o")
    detail = await estate.service.detail(ACTOR, cheap_first.id)
    assert not any("costs more per token" in item for item in detail.warnings)

    async def broken(tenant_id: str, endpoint_ids: Any) -> Any:
        raise RuntimeError("price list unavailable")

    estate.service.use_pricer(broken)
    plan = await estate.service.plan(ACTOR, cheap_first.id)
    assert not any("costs more per token" in item for item in plan.warnings)


async def test_a_drained_tier_is_skipped_and_said_so(estate: Estate) -> None:
    spec = _model(
        _member("aoai-east", "gpt-4o", tier=1),
        _member("aoai-east", "gpt-4o-mini", tier=2, drained=True),
        public_name="contoso-chat",
    )
    pool = await estate.create("Chain", spec, pool_type="fallback")

    detail = await estate.service.detail(ACTOR, pool.id)

    assert any(
        "Tier 2 of contoso-chat (gpt-4o-mini) has no active deployments" in item
        for item in detail.warnings
    )
    await estate.publish(pool.id)
    policy = ET.fromstring(_policy(estate.apim, f"apis/{pool.api_name}/policies/policy"))
    assert [item.get("backend-id") for item in policy.iter("set-backend-service")] == [
        pool.models[0].members[0].backend_name
    ]


async def test_a_member_whose_tier_model_changes_blocks_the_plan(estate: Estate) -> None:
    pool = await estate.create(
        "Chain",
        _chain(("aoai-east", "gpt-4o"), ("aoai-east", "gpt-4o-mini")),
        pool_type="fallback",
    )
    await estate.observe(
        "aoai-east",
        [
            _deployment("gpt-4o", "gpt-4o"),
            _deployment("gpt-4o-mini", "gpt-35-turbo", version="0125"),
        ],
    )

    detail = await estate.service.detail(ACTOR, pool.id)

    assert "gpt-4o-mini on aoai-east now serves gpt-35-turbo, not gpt-4o-mini." in detail.problems


def test_overflow_in_a_fallback_chain_follows_the_order_requests_try_members() -> None:
    def view(tier: int, **extra: Any) -> PoolMemberView:
        return PoolMemberView(
            model_endpoint_id="ep",
            deployment_name=f"d{tier}",
            backend_name=f"b{tier}",
            tier=tier,
            **extra,
        )

    assert not _overflow(ModelPoolType.FALLBACK, view(1, order=1))
    # A key doesn't move a member: the chain tries keyed and identity members in one order.
    assert not _overflow(ModelPoolType.FALLBACK, view(1, order=1, api_key=True))
    assert _overflow(ModelPoolType.FALLBACK, view(1, order=2))
    assert _overflow(ModelPoolType.FALLBACK, view(2, order=3))
    assert not _overflow(ModelPoolType.FALLBACK, view(2, order=3, drained=True))


def test_a_fallback_route_must_name_every_targets_model_and_keep_tiers_in_order() -> None:
    with pytest.raises(ValueError, match="names the model it serves"):
        PoolRoute(
            model_id="m",
            public_name="chat",
            targets=(
                azure_target("a", "gpt-4o", served_model="gpt-4o", tier=1),
                azure_target("b", "gpt-4o-mini"),
            ),
            attempts=2,
        )
    with pytest.raises(ValueError, match="tries its tiers in order"):
        PoolRoute(
            model_id="m",
            public_name="chat",
            targets=(
                azure_target("b", "gpt-4o-mini", served_model="gpt-4o-mini", tier=2),
                azure_target("a", "gpt-4o", served_model="gpt-4o", tier=1),
            ),
            attempts=2,
        )
    with pytest.raises(ValueError, match="both its model and its tier"):
        azure_target("a", "gpt-4o", served_model="gpt-4o")


def test_only_a_chain_names_the_serving_model() -> None:
    plain = render_pool_policy(
        pool_id="pool",
        fragment_name="fragment",
        shape=ApiShape.AZURE_OPENAI,
        routes=[
            PoolRoute(
                model_id="m",
                public_name="gpt-4o",
                targets=(azure_target("a", "gpt-4o"), azure_target("b", "gpt-4o")),
                attempts=2,
            )
        ],
        preset=BreakerPreset.THROTTLING,
        safeguard=None,
    )
    assert SERVED_MODEL_HEADER not in plain.api_policy_xml
    plain_retry = ET.fromstring(plain.api_policy_xml).find("backend/retry")
    assert plain_retry is not None and "Backend pool" in plain_retry.get("condition", "")

    chained = render_pool_policy(
        pool_id="pool",
        fragment_name="fragment",
        shape=ApiShape.AZURE_OPENAI,
        routes=[
            PoolRoute(
                model_id="m",
                public_name="chat",
                targets=(
                    azure_target("a", "gpt-4o", served_model="gpt-4o", tier=1),
                    azure_target("b", "gpt-4o-mini", served_model="gpt-4o-mini", tier=2),
                ),
                attempts=2,
            )
        ],
        preset=BreakerPreset.THROTTLING_AND_ERRORS,
        safeguard=None,
    )
    assert SERVED_MODEL_HEADER in chained.api_policy_xml
    assert MODEL_TIER_HEADER in chained.api_policy_xml
    chained_retry = ET.fromstring(chained.api_policy_xml).find("backend/retry")
    assert chained_retry is not None and "Backend pool" not in chained_retry.get("condition", "")
    assert not chained.unrecognized_elements


def test_a_route_with_several_targets_makes_exactly_their_attempts() -> None:
    target = azure_target("a", "m", served_model="m", tier=1)
    PoolRoute(model_id="m", public_name="m", targets=(target, target), attempts=2)
    with pytest.raises(ValueError, match="makes exactly their attempts"):
        PoolRoute(model_id="m", public_name="m", targets=(target, target), attempts=3)


def test_a_first_tier_member_stores_no_tier() -> None:
    member = PoolMember(model_endpoint_id="ep", deployment_name="d", backend_name="b")
    assert "tier" not in member.model_dump(mode="json", by_alias=True)
    later = member.model_copy(update={"tier": 2})
    assert later.model_dump(mode="json", by_alias=True)["tier"] == 2
