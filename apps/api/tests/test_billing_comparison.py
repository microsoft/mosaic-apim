"""Anthropic's figures beside MOSAIC's in the review of a billing run.

Nothing here calls Anthropic or a gateway. Each test imports a fictional month, seeds the usage
MOSAIC would have rolled up for it, and reads the run as the console does.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast

import pytest
from mosaic_api.billing_pricing import (
    BillingCandidateMapping,
    BillingComparison,
    BillingMappingsUpdateRequest,
    BillingModelComparison,
    BillingPublishRequest,
    BillingReviewIssue,
    BillingRunDetailView,
)
from mosaic_api.domain import (
    AnthropicSettings,
    ApiShape,
    AuditEvent,
    DeclaredDeployment,
    Gateway,
    GatewayCapabilities,
    ModelApi,
    ModelEndpoint,
    ModelProvider,
    Publication,
)
from mosaic_api.integrations.anthropic import ANTHROPIC_ORIGIN
from mosaic_api.integrations.billing_anthropic import (
    Combination,
    Line,
    MonthFigures,
    _why_left_out,
    no_charge,
    template_csv,
)
from mosaic_api.pricing import EndpointPricingUpdate, PriceCreate
from mosaic_api.repositories import (
    InMemoryDirectoryRepository,
    InMemoryEntitlementRepository,
    InMemoryGatewayRepository,
    InMemoryModelEndpointRepository,
    InMemoryPricingRepository,
)
from mosaic_api.repositories.memory_usage import InMemoryUsageRollupRepository
from mosaic_api.services.analytics import AnalyticsService
from mosaic_api.services.analytics.cost import CostBook
from mosaic_api.services.analytics.models import AnalyticsFilters
from mosaic_api.services.billing_ingestion import OTHER_PROVIDER_ISSUE, ingest_billing_bytes
from mosaic_api.services.directory import Actor
from mosaic_api.services.pricing import PricingService
from mosaic_api.services.usage_rollup import summary_items
from mosaic_api.usage_telemetry import (
    MemberUsage,
    RolledUpApi,
    RolledUpMember,
    UsageMetrics,
    UsageSummaryEntry,
)
from structlog.testing import capture_logs

MONTH, FIRST = "2026-11", date(2026, 11, 1)
NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)
OPUS, SONNET = "claude-opus-5-6", "claude-sonnet-5-6"
ACTOR = Actor(object_id="admin-1", tenant_id="tenant-1")
M = 1_000_000
WEB_SEARCH = "Web search. It's billed for each search, not for tokens."
NO_TOKENS = "Anthropic reported this cost without tokens."
NO_CHARGE = "Anthropic reported these tokens without a cost."


def _audit() -> AuditEvent:
    return AuditEvent(
        id="audit-1",
        tenant_id=ACTOR.tenant_id,
        action="test.seed",
        resource_type="seed",
        resource_id="seed",
        actor_object_id=ACTOR.object_id,
    )


def _line(
    kind: str,
    tokens: int,
    charged: float,
    *,
    model: str | None = OPUS,
    tier: str = "standard",
    geo: str | None = "global",
    left_out: str | None = None,
) -> Line:
    combination = Combination(model, tier, "0-200k", geo, "standard")
    amount = Decimal(str(charged))
    return Line(combination, kind, tokens, amount, amount, left_out)


def _tokens(
    uncached: int = 0,
    output: int = 0,
    read: int = 0,
    write: int = 0,
    *,
    rate: float = 1.0,
    model: str = OPUS,
    geo: str = "global",
) -> list[Line]:
    """A model's tokens at $4 and $20 a million, $0.20 for a cache read and $5 for a write."""

    kinds = (
        ("uncached_input_tokens", uncached, 4.0),
        ("cache_read_input_tokens", read, 0.2),
        ("cache_creation.ephemeral_5m_input_tokens", write, 5.0),
        ("output_tokens", output, 20.0),
    )
    return [
        _line(kind, count, round(count / M * price * rate, 6), model=model, geo=geo)
        for kind, count, price in kinds
        if count
    ]


def _served(
    calls: int,
    prompt: int = 0,
    completion: int = 0,
    *,
    counted: int | None = None,
    refused: int = 0,
) -> UsageMetrics:
    return UsageMetrics(
        requests=calls + refused,
        ok=calls,
        client_errors=refused,
        metered_requests=calls if counted is None else counted,
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=prompt + completion,
    )


class Estate:
    """One organization: its endpoints, its gateways and what MOSAIC measured on them."""

    def __init__(self, **settings: Any) -> None:
        self.endpoints = InMemoryModelEndpointRepository()
        self.gateways = InMemoryGatewayRepository()
        self.rollups = InMemoryUsageRollupRepository()
        self.pricing = PricingService(
            InMemoryPricingRepository(),
            endpoint_repository=self.endpoints,
            gateway_repository=self.gateways,
            rollup_repository=self.rollups,
            clock=lambda: NOW,
            **settings,
        )

    async def endpoint(
        self, name: str, *models: str, us: bool = False, provider: Any = None
    ) -> ModelEndpoint:
        endpoint = ModelEndpoint(
            id=name,
            tenant_id=ACTOR.tenant_id,
            name=f"Claude {name}",
            provider=provider or ModelProvider.ANTHROPIC,
            endpoint=ANTHROPIC_ORIGIN if provider is None else "https://fictional.example.com",
            anthropic=AnthropicSettings(us_processing_only=us) if provider is None else None,
            declared_deployments=[
                DeclaredDeployment(
                    deployment_name=model, model_name=model, api_shape=ApiShape.ANTHROPIC_MESSAGES
                )
                for model in models or (OPUS,)
            ],
        )
        await self.endpoints.save_endpoint(endpoint, _audit())
        return endpoint

    async def gateway(self, gateway_id: str, sku: str) -> None:
        await self.gateways.create_gateway(
            Gateway(
                id=gateway_id,
                tenant_id=ACTOR.tenant_id,
                name=f"Contoso {gateway_id}",
                azure_resource_id=(
                    "/subscriptions/00000000-0000-0000-0000-000000000001/resourceGroups/rg"
                    f"/providers/Microsoft.ApiManagement/service/{gateway_id}"
                ),
                subscription_id="00000000-0000-0000-0000-000000000001",
                resource_group="rg",
                service_name=gateway_id,
                capabilities=GatewayCapabilities(sku_name=sku),
            ),
            _audit(),
        )

    async def measured(
        self,
        usage: dict[str, UsageMetrics],
        *,
        day: int | None = None,
        gateway: str = "gw-1",
        runtime: str | None = None,
    ) -> None:
        """What a rollup stored for a month, or for one of its days, by endpoint and model.

        Every call is also counted under the API ``claude``, which is what a cost report prices.
        """

        total = UsageMetrics()
        for metrics in usage.values():
            total.add(metrics)
        start = (FIRST if day is None else FIRST.replace(day=day)).isoformat()
        await self.rollups.upsert_rollups(
            summary_items(
                ACTOR.tenant_id,
                "month" if day is None else "day",
                start,
                gateway,
                {
                    "total": {"": UsageSummaryEntry(key="", metrics=total)},
                    "api": {"claude": UsageSummaryEntry(key="claude", metrics=total)},
                    "deployment": {
                        key: UsageSummaryEntry(key=key, metrics=metrics)
                        for key, metrics in usage.items()
                    },
                },
                ttl=-1,
                runtime_id=runtime,
            )
        )

    async def pool(
        self,
        whole: UsageMetrics,
        placed: dict[str, UsageMetrics],
        *,
        members: Sequence[str] = ("main",),
        day: int | None = None,
        runtime: str | None = None,
    ) -> None:
        """A model pool's month as a rollup keeps it: every call, and the ones it could place."""

        def named(state: Any) -> Any:
            api = RolledUpApi(
                api_name="claude-pool",
                resource_id="pool-1",
                kind="pool",
                display_name="Claude everywhere",
                members=[
                    RolledUpMember(
                        model_endpoint_id=item, deployment_name=OPUS, backend_name=f"claude-{item}"
                    )
                    for item in members
                ],
                first_seen_at=NOW,
            )
            return state.model_copy(update={"apis": [api]})

        await self.rollups.update_rollup_state(ACTOR.tenant_id, "gw-1", named, runtime)
        served = {
            key: MemberUsage(
                requests=metrics.requests,
                prompt_tokens=metrics.prompt_tokens,
                completion_tokens=metrics.completion_tokens,
                total_tokens=metrics.total_tokens,
            )
            for key, metrics in placed.items()
        }
        whole = whole.model_copy(update={"members": served})
        await self.rollups.upsert_rollups(
            summary_items(
                ACTOR.tenant_id,
                "month" if day is None else "day",
                (FIRST if day is None else FIRST.replace(day=day)).isoformat(),
                "gw-1",
                {
                    "total": {"": UsageSummaryEntry(key="", metrics=whole)},
                    "api": {"claude-pool": UsageSummaryEntry(key="claude-pool", metrics=whole)},
                    "deployment": {
                        key: UsageSummaryEntry(key=key, metrics=metrics)
                        for key, metrics in placed.items()
                    },
                },
                ttl=-1,
                runtime_id=runtime,
            )
        )

    async def price(
        self, *, given: float = 4.0, output: float = 20.0, model: str = OPUS, since: date = FIRST
    ) -> None:
        await self.pricing.add_price(
            ACTOR,
            PriceCreate(
                cloud="anthropic",
                model=model,
                input_per_million=given,
                output_per_million=output,
                effective_from=since,
                source_url="https://example.com/prices",
                note="Fictional.",
            ),
        )

    async def imported(self, lines: Iterable[Line], *, month: str = MONTH) -> BillingRunDetailView:
        figures = MonthFigures("wrkspc_01Fictional", month, NOW, tuple(lines))
        return await self.pricing.import_billing_data(
            ACTOR,
            provider="mosaicTemplate",
            pricing_cloud="anthropic",
            source_month=month,
            file_name=f"anthropic-{month}.csv",
            content=template_csv(figures).encode(),
        )

    async def compared(self, lines: Iterable[Line]) -> BillingComparison:
        run = await self.imported(lines)
        read = await self.pricing.get_billing_run(ACTOR, run.id)
        assert read.comparison is not None
        # The import's own answer shows the same thing.
        assert run.comparison == read.comparison
        return read.comparison

    async def one(self, lines: Iterable[Line]) -> BillingModelComparison:
        [model] = (await self.compared(lines)).models
        return model


@pytest.fixture
async def estate() -> Estate:
    estate = Estate()
    await estate.gateway("gw-1", "StandardV2")
    await estate.endpoint("main")
    return estate


KEY = f"main/{OPUS}"


# -- what a difference shows ------------------------------------------------------------------


async def test_figures_that_agree_say_only_that(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(900, 9_900_000, 995_000)})

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert (model.findings, model.tokens, model.cost) == (["matches"], "same", "same")
    assert (model.token_difference, model.cost_difference_usd) == (None, None)
    assert model.reported.charged_usd == pytest.approx(60)
    assert model.measured is not None
    assert model.measured.estimate_usd == pytest.approx(59.5)
    assert [(item.name, item.current) for item in model.measured.endpoints] == [
        ("Claude main", True)
    ]


async def test_more_tokens_at_anthropic_is_a_difference_and_never_a_cost(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 6 * M, 500_000)})

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert (model.findings, model.tokens) == (["anthropicMore"], "anthropicMore")
    assert (model.token_difference, model.token_difference_at_least) == (4_500_000, False)
    # The estimate is for fewer tokens, so comparing it with the charge would show nothing.
    assert (model.cost, model.cost_difference_usd) == (None, None)


async def test_more_tokens_at_mosaic_is_a_case_of_its_own(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 15 * M, 1 * M)})

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert (model.findings, model.token_difference) == (["mosaicMore"], 5 * M)


@pytest.mark.parametrize("prompt", [2 * M, 12 * M], ids=["cached left out", "cached counted"])
async def test_cached_tokens_match_whichever_way_a_gateway_counts_them(
    estate: Estate, prompt: int
) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, prompt, 1 * M)})

    model = await estate.one(_tokens(2 * M, 1 * M, read=9 * M, write=1 * M))

    assert (model.findings, model.tokens) == (["cache"], "same")
    # $8 + $20 + $1.80 + $5 was charged. The direction is whatever the figures show.
    estimate = prompt / M * 4 + 20
    assert model.cost == ("anthropicMore" if estimate < 34.8 else "mosaicMore")
    assert model.cost_difference_usd == pytest.approx(abs(34.8 - estimate))


async def test_a_count_between_the_two_ways_is_not_explained(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 7 * M, 1 * M)})

    model = await estate.one(_tokens(2 * M, 1 * M, read=9 * M, write=1 * M))

    assert (model.findings, model.tokens, model.cost) == (["unclear", "cache"], "unclear", None)


@pytest.mark.parametrize(("prompt", "verdict"), [(1 * M, "anthropicMore"), (20 * M, "mosaicMore")])
async def test_a_difference_beside_cached_tokens_is_the_least_it_can_be(
    estate: Estate, prompt: int, verdict: str
) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, prompt, 1 * M)})

    model = await estate.one(_tokens(2 * M, 1 * M, read=9 * M, write=1 * M))

    assert (model.tokens, model.token_difference_at_least) == (verdict, True)
    assert model.token_difference == {"anthropicMore": 1 * M, "mosaicMore": 8 * M}[verdict]


async def test_close_totals_never_hide_output_that_differs(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 100_500_000, 500_000)})

    model = await estate.one(_tokens(100 * M, 1 * M))

    assert (model.findings, model.cost) == (["unclear"], None)


@pytest.mark.parametrize(
    ("prompt", "output", "other", "tokens"),
    [
        # One token of another kind can't be the half million of output that's missing.
        (100_500_000, 500_000, 1, "unclear"),
        (99_500_000, 1_500_000, 1, "unclear"),
        # Two million others can be output, or can be none of it.
        (100 * M, 3 * M, 2 * M, "same"),
        (102 * M, 1 * M, 2 * M, "same"),
        (99 * M, 4 * M, 2 * M, "unclear"),
    ],
)
async def test_output_is_checked_beside_tokens_of_another_kind_too(
    estate: Estate, prompt: int, output: int, other: int, tokens: str
) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, prompt, output)})
    long_prompts = _line("output_tokens", other, 1, left_out="Over 200,000 tokens.")

    model = await estate.one([*_tokens(100 * M, 1 * M), long_prompts])

    assert model.tokens == tokens


@pytest.mark.parametrize("required", [False, True])
async def test_us_processing_explains_a_dearer_charge_unless_the_endpoint_requires_it(
    required: bool,
) -> None:
    estate = Estate()
    await estate.gateway("gw-1", "StandardV2")
    await estate.endpoint("main", us=required)
    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})

    model = await estate.one(_tokens(10 * M, 1 * M, rate=1.1, geo="us"))

    assert model.reported.us_tokens == 11 * M
    assert model.findings == (["matches"] if required else ["usProcessing"])
    assert model.cost_difference_usd == (None if required else pytest.approx(6))


async def test_us_processing_never_explains_a_lower_charge(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})

    model = await estate.one(_tokens(10 * M, 1 * M, rate=0.7, geo="us"))

    assert (model.findings, model.cost) == (["priceDiffers"], "mosaicMore")


@pytest.mark.parametrize(
    ("rate", "findings", "left"),
    [(10, ["usProcessing", "priceDiffers"], 534), (1.11, ["usProcessing"], None)],
)
async def test_us_processing_explains_a_tenth_and_no_more(
    estate: Estate, rate: float, findings: list[str], left: float | None
) -> None:
    """$60 at MOSAIC's price. The surcharge explains $6 of whatever was charged."""

    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})

    model = await estate.one(_tokens(10 * M, 1 * M, rate=rate, geo="us"))

    assert (model.findings, model.cost) == (findings, "anthropicMore")
    assert model.unexplained_usd == (None if left is None else pytest.approx(left))


async def test_cached_tokens_explain_only_what_they_were_charged(estate: Estate) -> None:
    """Every other token cost twice MOSAIC's price, though the whole charge is lower."""

    await estate.price()
    await estate.measured({KEY: _served(500, 11 * M, 1 * M)})

    model = await estate.one(_tokens(2 * M, 1 * M, read=9 * M, rate=2))

    assert (model.findings, model.cost) == (["cache", "priceDiffers"], "mosaicMore")
    assert model.cost_difference_usd == pytest.approx(64 - 59.6)
    # $56 was charged for tokens that are $28 at MOSAIC's price.
    assert model.unexplained_usd == pytest.approx(28)


@pytest.mark.parametrize(("rate", "left"), [(1.1, None), (2, 25.2)])
async def test_us_processing_is_named_wherever_it_was_taken_off(
    estate: Estate, rate: float, left: float | None
) -> None:
    """Cached tokens make the whole charge lower, and the surcharge makes the rest dearer."""

    await estate.price()
    await estate.measured({KEY: _served(500, 11 * M, 1 * M)})

    model = await estate.one(_tokens(2 * M, 1 * M, read=9 * M, rate=rate, geo="us"))

    assert model.cost == "mosaicMore"
    assert model.findings == ["cache", "usProcessing", *(["priceDiffers"] if left else [])]
    assert model.unexplained_usd == (left and pytest.approx(left))


async def test_tokens_at_other_prices_explain_only_what_they_were_charged(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 14 * M, 1 * M)})
    long_prompts = _line("uncached_input_tokens", 4 * M, 32, left_out="Over 200,000 tokens.")

    model = await estate.one([*_tokens(10 * M, 1 * M, rate=0.5), long_prompts])

    assert (model.findings, model.cost) == (["otherPrices", "priceDiffers"], "mosaicMore")
    assert model.unexplained_usd == pytest.approx(-30)


async def test_one_model_can_have_two_findings_and_one_difference(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 2 * M, 1 * M)})

    model = await estate.one(
        [
            *_tokens(1 * M, 500_000, read=9 * M),
            *_tokens(1 * M, 500_000, rate=1.1, geo="us"),
        ]
    )

    assert (model.findings, model.unexplained_usd) == (["cache", "usProcessing"], None)
    assert model.cost_difference_usd == pytest.approx(1.8 + 1.4)


async def test_a_discount_is_a_price_that_differs(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})

    model = await estate.one(_tokens(10 * M, 1 * M, rate=0.8))

    assert (model.findings, model.cost) == (["priceDiffers"], "mosaicMore")
    assert model.cost_difference_usd == pytest.approx(12)


async def test_a_model_without_a_price_still_compares_its_tokens(estate: Estate) -> None:
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert (model.findings, model.tokens, model.cost) == (["noPrice"], "same", None)
    assert model.measured is not None and model.measured.estimate_usd is None


async def test_without_a_price_nothing_is_said_about_how_mosaic_prices_tokens(
    estate: Estate,
) -> None:
    """The usual first import: Claude's calls mostly use its cache, and MOSAIC has no price yet."""

    await estate.measured({KEY: _served(500, 14 * M, 1 * M)})
    long_prompts = _line("uncached_input_tokens", 2 * M, 16, left_out="Over 200,000 tokens.")

    model = await estate.one([*_tokens(3 * M, 1 * M, read=9 * M), long_prompts])

    assert (model.findings, model.tokens, model.cost) == (["noPrice"], "same", None)


async def test_batches_are_apart_because_no_gateway_carries_one(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    batch = _line("output_tokens", 3 * M, 30, tier="batch", left_out="Service tier batch.")

    model = await estate.one([*_tokens(10 * M, 1 * M), batch])

    assert (model.findings, model.tokens, model.cost) == (["batch"], "same", "same")
    assert (model.reported.batch_tokens, model.reported.batch_charged_usd) == (3 * M, 30)
    assert model.reported.charged_usd == pytest.approx(60)


async def test_only_batches_leaves_nothing_to_compare(estate: Estate) -> None:
    await estate.measured({"other/model": _served(1, 10, 10)})
    batch = _line("output_tokens", 3 * M, 30, tier="batch", left_out="Service tier batch.")

    model = await estate.one([batch])

    assert (model.findings, model.tokens) == (["batch"], None)


async def test_tokens_that_cant_become_a_price_still_count(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 14 * M, 1 * M)})
    long_prompts = _line("uncached_input_tokens", 4 * M, 32, left_out="Over 200,000 tokens.")

    model = await estate.one([*_tokens(10 * M, 1 * M), long_prompts])

    assert model.reported.other_tokens == 4 * M
    assert (model.findings, model.tokens, model.cost) == (["otherPrices"], "same", "anthropicMore")
    assert model.cost_difference_usd == pytest.approx(16)


async def test_charges_that_arent_for_tokens_are_left_out(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    search = _line("web_search", 0, 55, left_out=WEB_SEARCH)

    model = await estate.one([*_tokens(10 * M, 1 * M), search])

    assert model.findings == ["matches"]
    assert model.reported.charged_usd == pytest.approx(60)


async def test_a_charge_without_its_tokens_is_never_left_out_of_a_match(estate: Estate) -> None:
    """$40 of counted input beside a $40 estimate, and $20 of output nobody counted."""

    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M)})
    uncounted = _line("output_tokens", 0, 20, left_out=NO_TOKENS)

    model = await estate.one([*_tokens(10 * M), uncounted])

    assert (model.findings, model.tokens, model.cost) == (["chargeWithoutTokens"], None, None)
    assert model.reported.charged_usd == pytest.approx(40)
    assert model.reported.uncounted_charged_usd == pytest.approx(20)


async def test_a_charge_without_its_tokens_never_makes_mosaics_count_the_higher_one(
    estate: Estate,
) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})

    model = await estate.one(
        [*_tokens(10 * M), _line("output_tokens", 0, 20, left_out=NO_TOKENS)]
    )

    assert (model.findings, model.tokens) == (["chargeWithoutTokens"], None)


async def test_more_tokens_at_anthropic_stay_more_beside_a_charge_without_any(
    estate: Estate,
) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 6 * M)})

    model = await estate.one(
        [*_tokens(10 * M), _line("output_tokens", 0, 20, left_out=NO_TOKENS)]
    )

    assert (model.findings, model.tokens) == (
        ["anthropicMore", "chargeWithoutTokens"],
        "anthropicMore",
    )
    assert (model.token_difference, model.token_difference_at_least) == (4 * M, True)


async def test_a_model_with_only_a_charge_without_tokens_has_a_line(estate: Estate) -> None:
    await estate.measured({"other/model": _served(1, 10, 10)})

    model = await estate.one([_line("output_tokens", 0, 20, left_out=NO_TOKENS)])

    assert (model.findings, model.tokens) == (["chargeWithoutTokens"], None)


async def test_tokens_without_their_charge_never_make_mosaics_estimate_the_higher_one(
    estate: Estate,
) -> None:
    """$40 of charged input beside a $60 estimate, and a million output tokens at no charge."""

    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    uncharged = _line("output_tokens", 1 * M, 0, left_out=NO_CHARGE)

    model = await estate.one([*_tokens(10 * M), uncharged])

    assert (model.findings, model.tokens, model.cost) == (["tokensWithoutCharge"], "same", None)
    assert model.cost_difference_usd is None
    assert model.reported.uncharged_tokens == 1 * M
    # They aren't at another price. Anthropic gave none.
    assert model.reported.other_tokens == 0


async def test_tokens_without_their_charge_still_count_as_tokens(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 6 * M)})
    uncharged = _line("output_tokens", 1 * M, 0, left_out=NO_CHARGE)

    model = await estate.one([*_tokens(10 * M), uncharged])

    assert (model.findings, model.tokens) == (["anthropicMore"], "anthropicMore")
    assert (model.token_difference, model.token_difference_at_least) == (4 * M, True)


async def test_a_missing_charge_and_a_missing_price_are_both_said(estate: Estate) -> None:
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    uncharged = _line("output_tokens", 1 * M, 0, left_out=NO_CHARGE)

    model = await estate.one([*_tokens(10 * M), uncharged])

    assert (model.findings, model.cost) == (["tokensWithoutCharge", "noPrice"], None)


async def test_the_export_script_says_which_tokens_have_no_charge() -> None:
    """The reason the comparison looks for is the one the script writes."""

    ordinary = Combination(OPUS, "standard", "0-200k", "global", "standard")
    priority = Combination(OPUS, "priority", "0-200k", "global", "standard")
    without = [
        _why_left_out(of, "output_tokens", 5, Decimal()) for of in (ordinary, priority)
    ]

    assert without[0] == NO_CHARGE
    # A commitment pays for Priority Tier, so its rows aren't missing anything.
    assert [no_charge(reason) for reason in without] == [True, False]


AT_ANOTHER_PRICE = {
    "a long prompt": Combination(OPUS, "standard", "200k-1M", "global", "standard"),
    "fast mode": Combination(OPUS, "standard", "0-200k", "global", "fast"),
    "flex": Combination(OPUS, "flex", "0-200k", "global", "standard"),
}


@pytest.mark.parametrize("row", AT_ANOTHER_PRICE)
async def test_tokens_at_another_price_without_their_charge_are_missing_it_too(
    estate: Estate, row: str
) -> None:
    """Their price is another one, and that explains nothing when Anthropic gave no charge."""

    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    of = AT_ANOTHER_PRICE[row]

    def line(charged: str) -> Line:
        left_out = _why_left_out(of, "output_tokens", 1 * M, Decimal(charged))
        return Line(of, "output_tokens", 1 * M, Decimal(charged), Decimal(charged), left_out)

    without = await estate.one([*_tokens(10 * M), line("0")])

    assert (without.findings, without.tokens) == (["tokensWithoutCharge"], "same")
    assert (without.cost, without.cost_difference_usd) == (None, None)
    assert (without.reported.uncharged_tokens, without.reported.other_tokens) == (1 * M, 0)
    # With a charge they're at another price, as before.
    charged = _why_left_out(of, "output_tokens", 1 * M, Decimal(40))
    assert charged is not None and not no_charge(charged)


async def test_a_batch_charge_without_tokens_is_still_a_batch(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    batch = _line("output_tokens", 0, 30, tier="batch", left_out=NO_TOKENS)

    model = await estate.one([*_tokens(10 * M, 1 * M), batch])

    assert (model.findings, model.cost) == (["batch"], "same")
    assert (model.reported.batch_tokens, model.reported.batch_charged_usd) == (0, 30)


async def test_tokens_without_a_model_are_said_and_in_no_line(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    unnamed = _line("output_tokens", 7_000, 0.1, model=None, left_out="Anthropic didn't say.")

    comparison = await estate.compared([*_tokens(10 * M, 1 * M), unnamed])

    assert comparison.unnamed_tokens == 7_000
    assert comparison.unnamed_charged_usd == pytest.approx(0.1)
    assert [model.findings for model in comparison.models] == [["matches"]]


async def test_differences_come_first_and_matches_last(estate: Estate) -> None:
    await estate.endpoint("second", SONNET)
    await estate.price()
    await estate.price(model=SONNET)
    await estate.measured(
        {KEY: _served(500, 10 * M, 1 * M), f"second/{SONNET}": _served(5, 1 * M, 1_000)}
    )

    comparison = await estate.compared(
        [*_tokens(10 * M, 1 * M), *_tokens(3 * M, 1_000, model=SONNET)]
    )

    assert [(model.model, model.findings) for model in comparison.models] == [
        (SONNET, ["anthropicMore"]),
        (OPUS, ["matches"]),
    ]


# -- served calls, and gateways that count no tokens -------------------------------------------


async def test_refused_calls_never_make_a_month_partly_measured(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M, refused=90)})

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert model.findings == ["matches"]
    assert model.measured is not None
    assert (model.measured.served_calls, model.measured.counted_calls) == (500, 500)


async def test_calls_that_only_count_tokens_never_make_a_month_partly_measured(
    estate: Estate,
) -> None:
    """A published route also serves Claude's own token counting, which uses no tokens."""

    await estate.price()
    await estate.measured({KEY: _served(800, 10 * M, 1 * M, counted=500)})

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert model.findings == ["matches"]
    assert model.measured is not None and model.measured.counted_calls == 500


@pytest.mark.parametrize(
    ("sku", "tier"), [("Developer", "Developer"), ("StandardV2", None), (None, None)]
)
async def test_calls_without_any_count_are_never_zero_tokens(sku: str | None, tier: Any) -> None:
    """The tier is named only when it's the reason."""

    estate = Estate()
    await estate.endpoint("main")
    if sku:
        await estate.gateway("gw-1", sku)
    await estate.price()
    await estate.measured({KEY: _served(4_812, counted=0)})

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert (model.findings, model.tokens, model.cost) == (["notMeasured"], None, None)
    assert model.measured is not None and model.measured.served_calls == 4_812
    [gateway] = model.measured.uncounted_gateways
    assert (gateway.name, gateway.tier) == ("Contoso gw-1" if sku else None, tier)


@pytest.mark.parametrize(
    ("prompt", "findings"), [(6 * M, ["partlyMeasured"]), (10 * M, ["matches"])]
)
async def test_a_second_gateway_that_counts_nothing_can_be_the_whole_difference(
    estate: Estate, prompt: int, findings: list[str]
) -> None:
    await estate.gateway("gw-2", "Developer")
    await estate.price()
    await estate.measured({KEY: _served(500, prompt, 1 * M)})
    await estate.measured({KEY: _served(300, counted=0)}, gateway="gw-2")

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert model.findings == findings
    assert model.measured is not None
    assert [item.tier for item in model.measured.uncounted_gateways] == ["Developer"]


@pytest.mark.parametrize("sku", ["StandardV2", "Developer"])
async def test_one_runtimes_count_never_hides_another_that_counted_nothing(sku: str) -> None:
    """Self-hosted gateways share their API Management service's record and its name."""

    estate = Estate()
    await estate.endpoint("main")
    await estate.gateway("gw-1", sku)
    await estate.price()
    await estate.measured({KEY: _served(500, 6 * M, 1 * M)})
    await estate.measured({KEY: _served(300, counted=0)}, runtime="edge-1")
    await estate.measured({KEY: _served(100, counted=0)}, runtime="edge-2")

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert (model.findings, model.tokens) == (["partlyMeasured"], None)
    assert model.measured is not None
    # Named once. Its tier isn't the reason, because calls through it were counted.
    assert [(item.name, item.tier) for item in model.measured.uncounted_gateways] == [
        ("Contoso gw-1", None)
    ]


async def test_one_endpoints_count_never_hides_another_that_counted_nothing(
    estate: Estate,
) -> None:
    await estate.endpoint("second")
    await estate.price()
    await estate.measured(
        {KEY: _served(500, 6 * M, 1 * M), f"second/{OPUS}": _served(300, counted=0)}
    )

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert (model.findings, model.tokens) == (["partlyMeasured"], None)


@pytest.mark.parametrize(
    ("counted", "findings"),
    [(None, ["notMeasured"]), (6 * M, ["partlyMeasured"]), (10 * M, ["matches"])],
)
async def test_calls_whose_end_was_never_reported_are_a_gap_and_never_served(
    estate: Estate, counted: int | None, findings: list[str]
) -> None:
    """A self-hosted gateway can lose the end of a call. MOSAIC can't say how it was answered."""

    await estate.price()
    if counted:
        await estate.measured({KEY: _served(500, counted, 1 * M)})
    lost = UsageMetrics(requests=40, unknown_outcomes=40)
    await estate.measured({KEY: lost}, runtime="edge-1")

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert model.findings == findings
    assert model.tokens == ("same" if findings == ["matches"] else None)
    assert model.measured is not None
    assert (model.measured.served_calls, model.measured.unknown_calls) == (
        500 if counted else 0, 40,
    )
    assert [item.name for item in model.measured.uncounted_gateways] == ["Contoso gw-1"]


async def test_lost_calls_are_a_gap_on_a_gateway_that_counted_the_rest(estate: Estate) -> None:
    await estate.price()
    usage = _served(500, 6 * M, 1 * M).model_copy(update={"requests": 540, "unknown_outcomes": 40})
    await estate.measured({KEY: usage})

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert (model.findings, model.tokens) == (["partlyMeasured"], None)


PLACED = _served(500, 6 * M, 600_000)


@pytest.mark.parametrize(
    ("whole", "findings"),
    [
        (_served(500, 6 * M, 600_000), ["anthropicMore"]),
        # Refused before the pool chose a member, so it reached no endpoint.
        (_served(500, 6 * M, 600_000, refused=90), ["anthropicMore"]),
        (_served(800, 10 * M, 1 * M), ["partlyMeasured"]),
        # No more calls than its members have, because one of them refused some of theirs.
        (_served(500, 10 * M, 1 * M, refused=30), ["partlyMeasured"]),
        (_served(800, 6 * M, 600_000, counted=500), ["partlyMeasured"]),
        (
            _served(500, 6 * M, 600_000).model_copy(
                update={"requests": 540, "unknown_outcomes": 40}
            ),
            ["partlyMeasured"],
        ),
    ],
    ids=["all placed", "refused", "both unplaced", "tokens", "calls", "outcome unknown"],
)
async def test_a_pools_calls_that_no_member_has_support_no_conclusion(
    estate: Estate, whole: UsageMetrics, findings: list[str]
) -> None:
    await estate.price()
    await estate.pool(whole, {KEY: PLACED})

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert model.findings == findings
    unplaced = findings == ["partlyMeasured"]
    assert model.tokens == (None if unplaced else "anthropicMore")
    assert model.measured is not None
    assert model.measured.unplaced_pools == (["Claude everywhere"] if unplaced else [])


@pytest.mark.parametrize(
    ("day", "runtime"),
    [(None, None), (4, None), (None, "edge-1")],
    ids=["in its month", "in one of its days", "on a self-hosted gateway"],
)
async def test_a_pool_that_placed_nothing_is_never_a_model_without_calls(
    estate: Estate, day: int | None, runtime: str | None
) -> None:
    whole = _served(800, 10 * M, 1 * M)
    await estate.pool(whole, {}, members=("main", "second"), day=day, runtime=runtime)

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert (model.findings, model.tokens) == (["partlyMeasured"], None)


async def test_a_match_beside_a_pools_unplaced_calls_isnt_one(estate: Estate) -> None:
    await estate.price()
    await estate.pool(_served(900, 14 * M, 2 * M), {KEY: _served(500, 10 * M, 1 * M)})

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert (model.findings, model.tokens, model.cost) == (["partlyMeasured"], None, None)


async def test_a_pool_of_other_endpoints_leaves_a_model_as_it_was(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    await estate.pool(_served(800, 9 * M, 1 * M), {}, members=("second",), runtime="edge-1")

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert model.findings == ["matches"]


# -- a month MOSAIC holds, and one it doesn't ----------------------------------------------------


async def test_a_month_that_was_never_measured_is_not_a_month_without_usage(
    estate: Estate,
) -> None:
    await estate.price()

    comparison = await estate.compared(_tokens(10 * M, 1 * M))

    assert (comparison.month_measured, comparison.models) == (False, [])


@pytest.mark.parametrize("day", [None, 9], ids=["the month's record", "only a day"])
async def test_an_endpoint_without_an_entry_in_a_measured_month_had_no_calls(
    estate: Estate, day: int | None
) -> None:
    await estate.price()
    await estate.measured({"other/gpt": _served(10, 100, 100)}, day=day)

    comparison = await estate.compared(_tokens(6 * M, 1 * M, read=4 * M))

    assert comparison.month_measured
    [model] = comparison.models
    # The cached tokens are no reason for it, so they aren't given as one.
    assert (model.findings, model.token_difference) == (["anthropicMore"], 7 * M)
    assert model.measured is not None and model.measured.served_calls == 0


# -- one source for every count -------------------------------------------------------------------


async def _cost_report(estate: Estate, **settings: Any) -> float | None:
    """What Analytics > Cost shows over 12 months for the same usage, behind a published API."""

    await estate.gateways.save_publication(
        Publication(
            id="publication-1",
            tenant_id=ACTOR.tenant_id,
            gateway_id="gw-1",
            model_endpoint_id="main",
            deployment_name=OPUS,
            provider=ModelProvider.ANTHROPIC,
            display_name="Claude",
            api_name="claude",
            api_path="claude",
            backend_name="claude",
            fragment_name="claude",
            product_name="claude",
            subscription_name="claude",
            shape_version="v1",
            api_shape=ApiShape.ANTHROPIC_MESSAGES,
        ),
        _audit(),
    )
    await estate.gateways.save_model_api(
        ModelApi(
            id="model-api-1",
            tenant_id=ACTOR.tenant_id,
            gateway_id="gw-1",
            api_name="claude",
            display_name="Claude",
            path="claude",
            publication_id="publication-1",
        ),
        _audit(),
    )
    analytics = AnalyticsService(
        estate.rollups,
        gateway_repository=estate.gateways,
        entitlement_repository=InMemoryEntitlementRepository(),
        directory_repository=InMemoryDirectoryRepository(),
        endpoint_repository=estate.endpoints,
        pricing=estate.pricing,
        clock=lambda: NOW,
        **settings,
    )
    return (await analytics.cost(ACTOR, AnalyticsFilters(range="12m"))).cost.total


@pytest.mark.parametrize(
    ("price_changed", "kept_days", "findings", "shown"),
    [
        (False, 400, ["monthIncomplete"], 18),
        # A report reads a month by the day once a price changes in it, while its days are kept.
        (True, 400, ["matches"], 56),
        (True, 30, ["monthIncomplete"], 18),
    ],
    ids=["read as a month", "read by the day", "days no longer kept"],
)
async def test_a_month_behind_its_days_shows_the_cost_reports_figure_and_concludes_nothing(
    price_changed: bool, kept_days: int, findings: list[str], shown: float
) -> None:
    estate = Estate(rollup_retention_days=kept_days)
    await estate.gateway("gw-1", "StandardV2")
    await estate.endpoint("main")
    await estate.price()
    if price_changed:
        # The same price again, so that the figures differ only by what was read.
        await estate.price(since=date(2026, 11, 21))
    await estate.measured({KEY: _served(100, 2 * M, 500_000)})
    await estate.measured({KEY: _served(300, 6 * M, 500_000)}, day=3)
    await estate.measured({KEY: _served(200, 4 * M, 300_000)}, day=4)

    model = await estate.one(_tokens(10 * M, 800_000))

    assert model.findings == findings
    assert model.measured is not None
    assert model.measured.estimate_usd == pytest.approx(shown)
    assert await _cost_report(estate, retention_days=kept_days) == pytest.approx(shown)
    behind = findings == ["monthIncomplete"]
    assert (model.tokens, model.cost) == ((None, None) if behind else ("same", "same"))
    assert model.measured.behind == ("month" if behind else None)


async def test_days_behind_their_month_conclude_nothing_when_the_report_reads_days(
    estate: Estate,
) -> None:
    await estate.price()
    await estate.price(since=date(2026, 11, 21))
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    await estate.measured({KEY: _served(40, 1 * M, 100_000)}, day=30)

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert (model.findings, model.tokens) == (["monthIncomplete"], None)
    assert model.measured is not None and model.measured.behind == "days"
    assert model.measured.estimate_usd == pytest.approx(await _cost_report(estate))


@pytest.mark.parametrize(
    ("prompt", "output"), [(1 * M, 2 * M), (10_500_000, 300_000)], ids=["output", "prompt"]
)
async def test_a_record_behind_in_one_kind_of_token_is_behind(
    estate: Estate, prompt: int, output: int
) -> None:
    """The month holds more tokens in all, and its days still hold more of one kind."""

    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    await estate.measured({KEY: _served(400, prompt, output)}, day=3)

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert (model.findings, model.tokens) == (["monthIncomplete"], None)
    assert model.measured is not None and model.measured.behind == "month"


async def test_a_record_that_lost_sight_of_calls_is_behind(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    lost = _served(500, 5 * M, 500_000).model_copy(update={"unknown_outcomes": 30})
    await estate.measured({KEY: lost}, day=3)

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert model.findings == ["monthIncomplete"]


async def test_days_that_have_expired_leave_the_months_record_whole(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    await estate.measured({KEY: _served(40, 500_000, 600_000)}, day=30)

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert model.measured is not None
    assert (model.measured.served_calls, model.measured.behind) == (500, None)
    assert model.findings == ["matches"]


async def test_one_gateway_behind_its_days_is_enough_to_conclude_nothing(estate: Estate) -> None:
    await estate.gateway("gw-2", "StandardV2")
    await estate.price()
    await estate.measured({KEY: _served(500, 6 * M, 500_000)})
    await estate.measured({KEY: _served(10, 100, 100)}, gateway="gw-2")
    await estate.measured({KEY: _served(70, 4 * M, 500_000)}, gateway="gw-2", day=2)

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert model.findings == ["monthIncomplete"]
    assert model.measured is not None and model.measured.served_calls == 510


# -- the month's own prices ----------------------------------------------------------------------


def _report(pricer: Any, usage: Sequence[tuple[date, UsageMetrics]], *, period: Any) -> float:
    """The same usage as the cost report prices it."""

    book = CostBook(pricer, cast(Any, SimpleNamespace(apis={})), NOW.date(), {})
    return sum(book.price(KEY, period, day, metrics).amount or 0.0 for day, metrics in usage)


async def test_a_price_that_starts_after_the_month_is_never_used_for_it(estate: Estate) -> None:
    await estate.price()
    await estate.price(given=400, output=2_000, since=date(2026, 12, 5))
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert model.measured is not None
    assert model.measured.estimate_usd == pytest.approx(60)
    assert (model.measured.price_changed, model.measured.price_averaged) == (False, False)


@pytest.mark.parametrize("days_kept", [True, False])
async def test_a_price_that_changed_in_the_month_gives_the_cost_reports_figure(
    days_kept: bool,
) -> None:
    estate = Estate(rollup_retention_days=400 if days_kept else 30)
    await estate.gateway("gw-1", "StandardV2")
    await estate.endpoint("main")
    await estate.price()
    await estate.price(given=8, output=40, since=date(2026, 11, 21))
    whole = _served(500, 10 * M, 1 * M)
    days = [
        (date(2026, 11, 2), _served(100, 1 * M, 100_000)),
        (date(2026, 11, 28), _served(400, 9 * M, 900_000)),
    ]
    await estate.measured({KEY: whole})
    for day, metrics in days if days_kept else ():
        await estate.measured({KEY: metrics}, day=day.day)

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert model.measured is not None
    # $6 and $108 by day. Spread evenly, 20 of 30 days at $60 a month and 10 at $120.
    assert model.measured.estimate_usd == pytest.approx(114 if days_kept else 80)
    pricer = await estate.pricing.pricer(ACTOR.tenant_id)
    report = (
        _report(pricer, days, period="day")
        if days_kept
        else _report(pricer, [(FIRST, whole)], period="month")
    )
    assert model.measured.estimate_usd == pytest.approx(report)
    assert (model.measured.price_changed, model.measured.price_averaged) == (True, not days_kept)


@pytest.mark.parametrize("days_kept", [True, False])
async def test_a_price_for_part_of_the_month_is_never_the_months_estimate(days_kept: bool) -> None:
    estate = Estate(rollup_retention_days=400 if days_kept else 30)
    await estate.gateway("gw-1", "StandardV2")
    await estate.endpoint("main")
    await estate.price(since=date(2026, 11, 16))
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    if days_kept:
        for day in (3, 20):
            await estate.measured({KEY: _served(250, 5 * M, 500_000)}, day=day)

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert model.measured is not None
    assert (model.measured.estimate_usd, model.measured.estimate_partial) == (30, True)
    assert (model.findings, model.cost) == (["noPrice"], None)


# -- which endpoints a model's figures come from --------------------------------------------------


async def _map(
    estate: Estate, run: BillingRunDetailView, *choices: tuple[str, str, str | None]
) -> BillingRunDetailView:
    """Save mappings, as (region or model, scope, endpoint)."""

    mappings = [
        BillingCandidateMapping(
            candidate_id=rate.candidate_id, scope=cast(Any, scope), deployment_key=key,
            confirmed=True,
        )
        for name, scope, key in choices
        for rate in run.candidates
        if name in (rate.routing_mode, rate.model)
    ]
    assert len(mappings) == len(choices)
    return await estate.pricing.update_billing_mappings(
        ACTOR, run.id, BillingMappingsUpdateRequest(mappings=mappings)
    )


async def test_before_any_mapping_every_endpoint_that_serves_the_model_is_read(
    estate: Estate,
) -> None:
    """An import leaves every rate out of publishing at first, as the file names a workspace."""

    await estate.endpoint("second")
    await estate.endpoint("elsewhere", provider=ModelProvider.OPENAI_COMPATIBLE)
    await estate.price()
    await estate.measured(
        {
            KEY: _served(300, 6 * M, 500_000),
            f"second/{OPUS}": _served(200, 4 * M, 500_000),
            f"elsewhere/{OPUS}": _served(900, 90 * M, 9 * M),
        }
    )

    run = await estate.imported(_tokens(10 * M, 1 * M))

    assert {mapping.scope for mapping in run.mappings} == {"excluded"}
    assert run.comparison is not None
    [model] = run.comparison.models
    assert model.findings == ["matches"]
    assert model.measured is not None
    assert [item.name for item in model.measured.endpoints] == ["Claude main", "Claude second"]


async def test_saving_a_mapping_answers_with_the_comparison_worked_out_again(
    estate: Estate,
) -> None:
    await estate.endpoint("second")
    await estate.price()
    await estate.measured(
        {KEY: _served(300, 10 * M, 1 * M), f"second/{OPUS}": _served(200, 5 * M, 500_000)}
    )
    run = await estate.imported(_tokens(10 * M, 1 * M))
    assert run.comparison is not None
    assert run.comparison.models[0].findings == ["mosaicMore"]

    saved = await _map(estate, run, (OPUS, "deployment", KEY))

    assert saved.comparison is not None
    [model] = saved.comparison.models
    assert model.findings == ["matches"]
    assert model.measured is not None
    assert [item.key for item in model.measured.endpoints] == [KEY]
    assert (await estate.pricing.poll_billing_run(ACTOR, run.id)).comparison == saved.comparison
    # A whole cloud and model reads what publishing would price: both endpoints again.
    widened = await _map(estate, saved, (OPUS, "cloudModel", None))
    assert widened.comparison is not None
    assert widened.comparison.models[0].findings == ["mosaicMore"]


async def test_two_rates_of_one_model_count_their_endpoint_once(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(300, 10 * M, 1 * M)})
    run = await estate.imported(
        [*_tokens(6 * M, 600_000), *_tokens(4 * M, 400_000, geo="us")]
    )

    saved = await _map(
        estate, run, ("global", "deployment", KEY), ("us", "cloudModel", None)
    )

    assert saved.comparison is not None
    [model] = saved.comparison.models
    assert model.measured is not None
    assert (len(model.measured.endpoints), model.measured.prompt_tokens) == (1, 10 * M)
    assert model.tokens == "same"


async def test_an_endpoint_behind_two_models_supports_no_conclusion(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(300, 10 * M, 1 * M)})
    run = await estate.imported(
        [*_tokens(10 * M, 1 * M), *_tokens(3 * M, 300_000, model=SONNET)]
    )
    await _map(estate, run, (OPUS, "deployment", KEY))
    # The endpoint's administrator then says that the deployment serves the other model.
    [endpoint] = await estate.endpoints.list_endpoints(ACTOR.tenant_id)
    [declared] = endpoint.declared_deployments
    await estate.endpoints.save_endpoint(
        endpoint.model_copy(
            update={
                "declared_deployments": [declared.model_copy(update={"model_name": SONNET})]
            }
        ),
        _audit(),
    )

    read = await estate.pricing.get_billing_run(ACTOR, run.id)

    assert read.comparison is not None
    assert [(model.findings, model.tokens) for model in read.comparison.models] == [
        (["sharedEndpoint"], None),
        (["sharedEndpoint"], None),
    ]


async def _priced_as(estate: Estate, endpoint: str, cloud: str) -> None:
    """An administrator gives an endpoint another cloud's prices."""

    await estate.pricing.update_endpoint(ACTOR, endpoint, EndpointPricingUpdate(cloud=cloud))


async def test_an_anthropic_endpoint_with_another_clouds_prices_is_still_read(
    estate: Estate,
) -> None:
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    await _priced_as(estate, "main", "contoso")

    model = await estate.one(_tokens(10 * M, 1 * M))

    assert model.tokens == "same"
    assert model.measured is not None
    assert [item.name for item in model.measured.endpoints] == ["Claude main"]


async def test_an_endpoint_another_provider_bills_is_never_read_for_its_cloud(
    estate: Estate,
) -> None:
    """Its calls are on that provider's invoice, whatever prices MOSAIC uses for them."""

    await estate.endpoint("elsewhere", OPUS, SONNET, provider=ModelProvider.OPENAI_COMPATIBLE)
    await _priced_as(estate, "elsewhere", "anthropic")
    await estate.price()
    await estate.measured(
        {
            KEY: _served(500, 10 * M, 1 * M),
            f"elsewhere/{OPUS}": _served(900, 90 * M, 9 * M),
            f"elsewhere/{SONNET}": _served(9, 100, 100),
        }
    )

    comparison = await estate.compared(_tokens(10 * M, 1 * M))

    assert [model.findings for model in comparison.models] == [["matches"]]
    assert comparison.unread == []


async def test_a_mapping_to_a_cloud_still_reads_every_endpoint_with_its_prices(
    estate: Estate,
) -> None:
    """Someone chose the cloud for this rate, so publishing would price the endpoint too."""

    await estate.endpoint("elsewhere", provider=ModelProvider.OPENAI_COMPATIBLE)
    await _priced_as(estate, "elsewhere", "anthropic")
    await _priced_as(estate, "main", "contoso")
    await estate.measured(
        {
            KEY: _served(300, 6 * M, 500_000),
            f"elsewhere/{OPUS}": _served(500, 10 * M, 1 * M),
        }
    )
    run = await estate.imported(_tokens(10 * M, 1 * M))

    saved = await _map(estate, run, (OPUS, "cloudModel", None))

    assert saved.comparison is not None
    [model] = saved.comparison.models
    assert model.measured is not None
    assert [item.name for item in model.measured.endpoints] == ["Claude elsewhere"]
    # Anthropic bills this one, and the mapping leaves it out, so it's said.
    assert [item.name for item in saved.comparison.unread] == ["Claude main"]


async def test_a_saved_mapping_that_finds_no_endpoint_stays_empty(estate: Estate) -> None:
    """Publishing that rate would price no endpoint, so none is read in its place."""

    await estate.price()
    await _priced_as(estate, "main", "contoso")
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    run = await estate.imported(_tokens(10 * M, 1 * M))
    assert run.comparison is not None
    assert [model.tokens for model in run.comparison.models] == ["same"]

    saved = await _map(estate, run, (OPUS, "cloudModel", None))

    assert saved.comparison is not None
    [model] = saved.comparison.models
    # MOSAIC has an endpoint for the model, so it doesn't say that it has none.
    assert model.findings == ["mappingFindsNone"]
    assert (model.measured, model.tokens, model.cost) == (None, None, None)
    assert [item.name for item in saved.comparison.unread] == ["Claude main"]


async def test_one_rates_empty_mapping_is_the_models_only_when_no_other_finds_one(
    estate: Estate,
) -> None:
    await estate.price()
    await _priced_as(estate, "main", "contoso")
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    run = await estate.imported([*_tokens(6 * M, 600_000), *_tokens(4 * M, 400_000, geo="us")])

    # The other rate isn't mapped, and that's no reason to read what this one leaves out.
    empty = await _map(estate, run, ("us", "cloudModel", None))
    both = await _map(estate, run, ("global", "deployment", KEY))

    assert empty.comparison is not None and both.comparison is not None
    assert [model.findings for model in empty.comparison.models] == [["mappingFindsNone"]]
    [model] = both.comparison.models
    assert model.measured is not None
    assert [item.key for item in model.measured.endpoints] == [KEY]


async def test_a_suggestion_that_finds_no_endpoint_is_nobodys_choice(estate: Estate) -> None:
    """A template without an account gets one from the import, for an administrator to confirm."""

    await estate.price()
    await _priced_as(estate, "main", "contoso")
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    figures = MonthFigures("wrkspc_01Fictional", MONTH, NOW, tuple(_tokens(10 * M, 1 * M)))
    content = template_csv(figures).replace("wrkspc_01Fictional", "")

    run = await estate.pricing.import_billing_data(
        ACTOR,
        provider="mosaicTemplate",
        pricing_cloud="anthropic",
        source_month=MONTH,
        file_name="by-hand.csv",
        content=content.encode(),
    )

    assert [(item.scope, item.confirmed) for item in run.mappings] == [("cloudModel", False)]
    assert run.comparison is not None
    assert [model.tokens for model in run.comparison.models] == ["same"]


async def test_an_endpoint_with_only_lost_calls_is_said_and_never_as_served(
    estate: Estate,
) -> None:
    await estate.endpoint("second", SONNET)
    await estate.price()
    lost = UsageMetrics(requests=40, unknown_outcomes=40)
    await estate.measured({KEY: _served(500, 10 * M, 1 * M), f"second/{SONNET}": lost})

    comparison = await estate.compared(_tokens(10 * M, 1 * M))

    assert [(item.name, item.served) for item in comparison.unread] == [("Claude second", False)]


async def test_calls_under_another_name_are_said_when_no_line_reads_them(estate: Estate) -> None:
    """Anthropic's name for the model isn't the endpoint's, so its line has nothing to compare."""

    await estate.endpoint("idle", SONNET)
    await estate.endpoint("elsewhere", SONNET, provider=ModelProvider.OPENAI_COMPATIBLE)
    await estate.measured(
        {
            KEY: _served(300, 10 * M, 1 * M),
            f"elsewhere/{SONNET}": _served(9, 100, 100),
            f"idle/{SONNET}": UsageMetrics(requests=40),
        }
    )

    comparison = await estate.compared(_tokens(10 * M, 1 * M, model=f"{OPUS}-20261101"))

    assert [model.findings for model in comparison.models] == [["noEndpoint"]]
    # Not the endpoint whose calls were all refused, and not another provider's.
    assert [(item.model, item.name) for item in comparison.unread] == [(OPUS, "Claude main")]


async def test_a_model_billed_to_another_workspace_is_said_once_and_in_no_line(
    estate: Estate,
) -> None:
    await estate.endpoint("second", SONNET)
    await estate.price()
    await estate.measured(
        {KEY: _served(300, 10 * M, 1 * M), f"second/{SONNET}": _served(200, 5 * M, 500_000)}
    )

    comparison = await estate.compared(_tokens(10 * M, 1 * M))

    assert [(model.model, model.findings) for model in comparison.models] == [(OPUS, ["matches"])]
    assert [(item.model, item.name) for item in comparison.unread] == [(SONNET, "Claude second")]


async def test_an_endpoint_a_mapping_leaves_out_is_said_with_its_name(estate: Estate) -> None:
    await estate.endpoint("second")
    await estate.price()
    await estate.measured({KEY: _served(300, 10 * M, 1 * M)})
    await estate.measured({f"second/{OPUS}": _served(200, 5 * M, 500_000)}, day=9)
    run = await estate.imported(_tokens(10 * M, 1 * M))
    assert run.comparison is not None and run.comparison.unread == []

    saved = await _map(estate, run, (OPUS, "deployment", KEY))

    assert saved.comparison is not None
    assert [(item.model, item.name) for item in saved.comparison.unread] == [
        (OPUS, "Claude second")
    ]


async def test_a_model_mosaic_has_no_endpoint_for_has_no_measured_side(estate: Estate) -> None:
    await estate.measured({KEY: _served(300, 10 * M, 1 * M)})

    model = await estate.one(_tokens(3 * M, 300_000, model=SONNET))

    assert (model.findings, model.measured, model.tokens) == (["noEndpoint"], None, None)


async def test_an_endpoint_removed_since_keeps_its_figures_under_its_mapping(
    estate: Estate,
) -> None:
    await estate.price()
    await estate.measured({KEY: _served(300, 10 * M, 1 * M)})
    run = await estate.imported(_tokens(10 * M, 1 * M))
    await _map(estate, run, (OPUS, "deployment", KEY))
    [endpoint] = await estate.endpoints.list_endpoints(ACTOR.tenant_id)
    await estate.endpoints.delete_endpoint(endpoint, _audit())

    read = await estate.pricing.get_billing_run(ACTOR, run.id)

    assert read.comparison is not None
    [model] = read.comparison.models
    assert model.measured is not None
    assert [(item.name, item.current) for item in model.measured.endpoints] == [(OPUS, False)]
    assert (model.tokens, model.findings) == ("same", ["noPrice"])


# -- it only explains, so it never stands in the way ----------------------------------------------


@pytest.fixture
def failing(estate: Estate, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Makes every read of what MOSAIC measured fail, until it's undone."""

    async def refuse(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("The usage store didn't answer")

    def start() -> None:
        monkeypatch.setattr(estate.rollups, "list_summaries", refuse)

    return SimpleNamespace(start=start, stop=monkeypatch.undo)


async def test_an_import_is_answered_when_the_comparison_cant_be_worked_out(
    estate: Estate, failing: Any
) -> None:
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    failing.start()

    with capture_logs() as logs:
        run = await estate.imported(_tokens(10 * M, 1 * M))

    assert (run.comparison, run.comparison_unavailable) == (None, True)
    assert len(run.candidates) == 1
    [log] = [item for item in logs if item["event"] == "billing_comparison_failed"]
    assert (log["run_id"], log["log_level"], log["exc_info"]) == (run.id, "error", True)
    # Nothing was undone, and the run compares as soon as its usage can be read.
    failing.stop()
    read = await estate.pricing.get_billing_run(ACTOR, run.id)
    assert read.comparison is not None and not read.comparison_unavailable


async def test_saved_mappings_are_answered_when_the_comparison_cant_be_worked_out(
    estate: Estate, failing: Any
) -> None:
    run = await estate.imported(_tokens(10 * M, 1 * M))
    failing.start()

    saved = await _map(estate, run, (OPUS, "deployment", KEY))
    read = await estate.pricing.get_billing_run(ACTOR, run.id)

    for view in (saved, read):
        assert (view.comparison, view.comparison_unavailable) == (None, True)
        assert [(item.scope, item.deployment_key) for item in view.mappings] == [
            ("deployment", KEY)
        ]
    # A caller that saves again isn't refused for holding an old version.
    assert saved.preview_revision == read.preview_revision == run.preview_revision + 1


# -- reading is only reading ----------------------------------------------------------------------


async def test_reading_a_comparison_changes_nothing_that_is_stored(estate: Estate) -> None:
    await estate.price()
    await estate.measured({KEY: _served(500, 6 * M, 500_000)})
    run = await estate.imported(_tokens(10 * M, 1 * M))
    book = await estate.pricing.book(ACTOR.tenant_id)
    written = estate.rollups.upserted

    first = await estate.pricing.get_billing_run(ACTOR, run.id)
    second = await estate.pricing.get_billing_run(ACTOR, run.id)

    assert first == second
    assert (first.version, first.candidates, first.issues) == (
        run.version, run.candidates, run.issues,
    )
    assert (await estate.pricing.book(ACTOR.tenant_id)).entries == book.entries
    assert estate.rollups.upserted == written
    stored = await estate.pricing._repository.get_billing_run(ACTOR.tenant_id, run.id)
    assert stored is not None and "comparison" not in stored.model_dump()


async def test_a_publication_dated_into_the_month_moves_the_estimate(estate: Estate) -> None:
    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})
    run = await estate.imported(_tokens(10 * M, 1 * M, rate=0.8))
    saved = await _map(estate, run, (OPUS, "deployment", KEY))
    assert saved.comparison is not None
    assert saved.comparison.models[0].findings == ["noPrice"]

    await estate.pricing.publish_billing_run(
        ACTOR,
        run.id,
        BillingPublishRequest(effective_from=FIRST, acknowledge_backdate_impact=True),
    )

    read = await estate.pricing.get_billing_run(ACTOR, run.id)
    assert read.comparison is not None
    assert read.comparison.models[0].findings == ["matches"]


async def test_only_anthropics_own_figures_are_compared(estate: Estate) -> None:
    figures = MonthFigures("wrkspc_01Fictional", MONTH, NOW, tuple(_tokens(10 * M, 1 * M)))
    run = await estate.pricing.import_billing_data(
        ACTOR,
        provider="mosaicTemplate",
        pricing_cloud="contoso",
        source_month=MONTH,
        file_name="other.csv",
        content=template_csv(figures).encode(),
    )
    assert (run.comparison, run.comparison_unavailable) == (None, False)


async def _file(
    estate: Estate, *providers: str, cloud: str = "anthropic", month: str = MONTH
) -> BillingRunDetailView:
    """Import two rows of a MOSAIC template, each naming its own provider."""

    figures = MonthFigures("wrkspc_01Fictional", month, NOW, tuple(_tokens(10 * M, 1 * M)))
    content = template_csv(figures)
    given = "mosaic_billing_v1,anthropic,anthropic,"
    assert content.count(given) == len(providers) == 2
    for provider in providers:
        content = content.replace(given, f"mosaic_billing_v1,{provider},{cloud},", 1)
    return await estate.pricing.import_billing_data(
        ACTOR,
        provider="mosaicTemplate",
        pricing_cloud=cloud,
        source_month=month,
        file_name="other.csv",
        content=content.encode(),
    )


def _other_provider(run: BillingRunDetailView) -> list[str]:
    return [issue.message for issue in run.issues if issue.code == OTHER_PROVIDER_ISSUE]


@pytest.mark.parametrize("providers", [("aws", "aws"), ("anthropic", "AWS")])
async def test_a_file_from_another_provider_is_never_called_anthropics(
    estate: Estate, providers: tuple[str, str]
) -> None:
    """Any provider's template can be imported for the cloud ``anthropic``. That proves nothing."""

    run = await _file(estate, *providers)
    saved = await _map(estate, run, (OPUS, "deployment", KEY))

    for view in (run, saved):
        assert (view.comparison, view.comparison_unavailable) == (None, False)
        # Said once for the file, and it blocks nothing.
        assert _other_provider(view) == [
            "This file has rows that name aws as the provider, so it isn't compared with MOSAIC's "
            "own figures."
        ]
        assert view.blocker_count == 0


@pytest.mark.parametrize("provider", ["", " ", "mosaicTemplate", "Anthropic"])
async def test_a_file_that_names_nobody_else_is_anthropics(estate: Estate, provider: str) -> None:
    """Someone who fills in the template and imports it for Anthropic says whose figures it has."""

    await estate.measured({KEY: _served(500, 10 * M, 1 * M)})

    run = await _file(estate, provider, provider)

    assert run.comparison is not None
    assert [model.tokens for model in run.comparison.models] == ["same"]
    assert _other_provider(run) == []


def test_the_warning_names_a_few_providers_and_counts_the_rest() -> None:
    """A file with a wrong column can name thousands, and all of it is stored with the run."""

    figures = MonthFigures("wrkspc_01Fictional", MONTH, NOW, tuple(_tokens(10 * M, 1 * M)))
    head, row, *_ = template_csv(figures).splitlines()

    def warned(*providers: str) -> BillingReviewIssue:
        rows = [row.replace("v1,anthropic,", f"v1,{provider},", 1) for provider in providers]
        ingested = ingest_billing_bytes(
            "\n".join([head, *rows]).encode(),
            file_name="other.csv",
            provider="mosaicTemplate",
            pricing_cloud="anthropic",
            source_month=MONTH,
        )
        [warning] = [issue for issue in ingested.issues if issue.code == OTHER_PROVIDER_ISSUE]
        return warning

    assert "name aws and gcp as the provider" in warned("gcp", "aws", "gcp").message
    assert "name aws, azure and gcp as the provider" in warned("gcp", "azure", "aws").message
    many = warned(*(f"p{number:04}" for number in range(2_000)))
    assert "name p0000, p0001, p0002 and 1997 more as the provider" in many.message
    assert many.details == {"fileProviders": ["p0000", "p0001", "p0002"], "count": 2_000}


async def test_a_file_for_another_cloud_is_never_asked_who_its_provider_is(estate: Estate) -> None:
    assert _other_provider(await _file(estate, "azure", "gcp", cloud="contoso")) == []


# -- what an earlier version can still read -------------------------------------------------------

# Every field of a stored run on 29 December 2026. An earlier version refuses a document with one
# it doesn't know, and its Billing data page then loads nothing. A new field needs ``exclude_if``,
# so that only the runs that need it have it, a note in docs/upgrades.md, and its name here.
STORED = set(
    """
    acquisitionKind candidates completedAt connectionId connectionName contentFingerprint
    continuationToken costBasis createdAt createdBy currency derivationVersion
    duplicateOfRunId effectiveFromDefault eligibleRowCount entityType evidenceChunkCount
    evidenceItemCount excludedRowCount id invoiceMonths issues mappings operationId
    operationLocation pollAfter previewRevision pricingCloud provider publicationId
    publishedAt publishedBy rawRowCount sourceFileName sourceManifestId sourceMonth
    sourceScope startedAt status statusMessage tenantId totalEligibleCostUsd
    totalExcludedCostUsd totalReadBytes updatedAt
    """.split()
)


async def test_an_earlier_version_can_read_every_run_this_one_saves(estate: Estate) -> None:
    repository = estate.pricing._repository

    async def stored(run: BillingRunDetailView) -> dict[str, Any]:
        """As the Cosmos store writes it, which is with every field that's None."""

        saved = await repository.get_billing_run(ACTOR.tenant_id, run.id)
        assert saved is not None
        return saved.model_dump(mode="json", by_alias=True, exclude={"etag"})

    run = await estate.imported(_tokens(10 * M, 1 * M))
    documents = [await stored(run)]
    await _map(estate, run, (OPUS, "deployment", KEY))
    documents.append(await stored(run))
    await estate.pricing.publish_billing_run(
        ACTOR,
        run.id,
        BillingPublishRequest(effective_from=FIRST, acknowledge_backdate_impact=True),
    )
    documents.append(await stored(run))
    documents.append(await stored(await _file(estate, "aws", "aws", month="2026-10")))
    documents.append(await stored(await _file(estate, "aws", "aws", cloud="contoso")))

    assert [sorted(set(document) - STORED) for document in documents] == [[]] * 5
    assert {key for document in documents for issue in document["issues"] for key in issue} <= {
        "code", "details", "message", "model", "region", "severity", "sourceResourceId",
    }
