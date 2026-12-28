"""Pricing the Anthropic API: prices an administrator enters, and US-only processing's surcharge."""

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from mosaic_api.domain import (
    AnthropicSettings,
    DeclaredDeployment,
    ModelEndpoint,
    ModelProvider,
)
from mosaic_api.integrations.anthropic import ANTHROPIC_ORIGIN, US_PROCESSING_REASON
from mosaic_api.pricing import (
    BUILT_IN_CLOUDS,
    DeploymentFacts,
    PriceBook,
    Pricer,
    Unpriced,
    build_book,
    charged_entry,
    cloud_label,
    deployment_facts,
    detect_cloud,
    token_amount,
)
from mosaic_api.services.analytics.cost_report import _deployment_rows
from test_pricing import TENANT, _entry, _facts

DAY = date(2026, 12, 1)
MODEL = "claude-sonnet-4-6"


def _anthropic_facts(*, us_only: bool = False) -> DeploymentFacts:
    endpoint = ModelEndpoint(
        id="endpoint-1",
        tenant_id=TENANT,
        name="Claude production",
        provider=ModelProvider.ANTHROPIC,
        endpoint=ANTHROPIC_ORIGIN,
        anthropic=AnthropicSettings(us_processing_only=True) if us_only else None,
    )
    declared = DeclaredDeployment(
        deployment_name=MODEL, model_name=MODEL, api_shape="anthropicMessages"
    )
    return deployment_facts(endpoint, declared=declared)


def _price(**changes: object) -> PriceBook:
    values: dict[str, object] = {
        "cloud": "anthropic",
        "publisher": "Anthropic",
        "model": MODEL,
        "deployment_type": None,
        "input_per_million": 3.0,
        "cached_input_per_million": 0.3,
        "output_per_million": 15.0,
        **changes,
    }
    return PriceBook([_entry("sonnet", **values)])


def test_the_host_is_recognized_but_mosaic_ships_no_prices_for_it() -> None:
    assert detect_cloud(ANTHROPIC_ORIGIN) == "anthropic"
    assert detect_cloud("https://api.anthropic.com.evil.example") is None
    assert cloud_label("anthropic") == "Anthropic API"
    assert "anthropic" not in BUILT_IN_CLOUDS

    match = build_book().match(_anthropic_facts(), DAY)
    assert isinstance(match, Unpriced)
    # There are no deployment types to set here, so it asks for a price instead.
    assert (match.reason, match.message) == (
        "noPrice",
        f"No price for {MODEL} in Anthropic API.",
    )


def test_an_administrators_price_is_charged_as_entered_without_us_processing() -> None:
    facts = _anthropic_facts()
    rate = Pricer(_price(), {facts.key: facts}).rate(facts.key, DAY)

    assert rate.entry is not None
    assert (facts.price_multiplier, facts.price_multiplier_reason) == (1.0, None)
    assert token_amount(rate.entry, 1_000_000, 1_000_000) == pytest.approx(18.0)


def test_us_processing_adds_a_tenth_to_every_token_price() -> None:
    facts = _anthropic_facts(us_only=True)
    book = _price()
    rate = Pricer(book, {facts.key: facts}).rate(facts.key, DAY)

    assert rate.entry is not None
    assert facts.price_multiplier_reason == US_PROCESSING_REASON
    assert (
        rate.entry.input_per_million,
        rate.entry.cached_input_per_million,
        rate.entry.output_per_million,
    ) == pytest.approx((3.3, 0.33, 16.5))
    assert token_amount(rate.entry, 1_000_000, 1_000_000) == pytest.approx(19.8)
    # The price list itself still shows what the administrator entered.
    listed = book.match(facts, DAY)
    assert not isinstance(listed, Unpriced)
    assert (listed.entry.id, listed.entry.input_per_million) == (rate.entry.id, 3.0)


def test_a_billed_price_already_includes_the_surcharge() -> None:
    facts = _anthropic_facts(us_only=True)
    entry = _entry("billed", origin="billing", input_per_million=3.3, output_per_million=16.5)
    assert charged_entry(entry, facts) is entry


def test_a_missing_token_price_stays_missing() -> None:
    entry = _entry("no-cache", cached_input_per_million=None)
    assert charged_entry(entry, _anthropic_facts(us_only=True)).cached_input_per_million is None


def test_every_other_deployment_is_charged_what_is_listed() -> None:
    entry = _entry("gpt")
    assert charged_entry(entry, _facts()) is entry


@pytest.mark.parametrize(
    ("origin", "reason"), [("admin", US_PROCESSING_REASON), ("billing", None)]
)
def test_the_cost_report_says_ten_percent_is_added_only_where_it_is(
    origin: str, reason: str | None
) -> None:
    facts = _anthropic_facts(us_only=True)
    costs = SimpleNamespace(
        pricer=Pricer(_price(origin=origin), {facts.key: facts}),
        idle_keys=lambda: [facts.key],
        idle=lambda *_args: 0.0,
    )
    start = datetime(2026, 12, 1, tzinfo=UTC)
    context = SimpleNamespace(
        scope=SimpleNamespace(best_effort_deployments=lambda: frozenset()),
        window=SimpleNamespace(today=DAY, start=start, end=start, first_day=DAY, last_day=DAY),
        limit=10,
    )

    [row] = _deployment_rows(context, [], costs, start, None, {})  # type: ignore[arg-type]

    assert (row.price_origin, row.price_multiplier_reason) == (origin, reason)
    assert row.input_per_million == pytest.approx(3.3 if reason else 3.0)
