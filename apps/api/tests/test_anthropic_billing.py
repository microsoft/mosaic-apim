"""Anthropic's usage and cost figures as a file MOSAIC's billing review accepts.

Nothing here calls Anthropic. ``Reports`` stands in for its two reports, in the form their
documentation describes.
"""

from __future__ import annotations

import csv
import importlib
import io
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from mosaic_api.billing_pricing import BillingCandidateMapping, BillingMappingsUpdateRequest
from mosaic_api.domain import (
    AnthropicSettings,
    AuditEvent,
    DeclaredDeployment,
    ModelEndpoint,
    ModelProvider,
)
from mosaic_api.errors import UpstreamError, ValidationError
from mosaic_api.integrations import billing_anthropic
from mosaic_api.integrations.anthropic import ANTHROPIC_ORIGIN, US_PROCESSING_REASON
from mosaic_api.integrations.billing_anthropic import read_month, settles_on, template_csv
from mosaic_api.pricing import token_amount
from mosaic_api.repositories import (
    InMemoryGatewayRepository,
    InMemoryModelEndpointRepository,
    InMemoryPricingRepository,
)
from mosaic_api.services.billing_ingestion import BillingIngestionResult, ingest_billing_bytes
from mosaic_api.services.directory import Actor
from mosaic_api.services.pricing import PricingService

# The pytest console entry point doesn't put the repository root on sys.path.
sys.path.append(str(Path(__file__).parents[3]))
script = importlib.import_module("scripts.export_anthropic_billing")

WORKSPACE, MONTH, TOKEN = "wrkspc_01Fictional", "2026-11", "sk-ant-oat01-fictional"
OPUS, HAIKU = "claude-opus-5-6", "claude-haiku-5-5"
COMPLETE = "2026-12-01T04:02:11Z"
DIMENSIONS = ("model", "service_tier", "context_window", "inference_geo", "speed")
KINDS = (
    "uncached_input_tokens",
    "cache_read_input_tokens",
    "cache_creation.ephemeral_5m_input_tokens",
    "cache_creation.ephemeral_1h_input_tokens",
    "output_tokens",
)


class Reports(httpx.AsyncBaseTransport):
    """The usage and cost reports of one organization."""

    def __init__(
        self, *, refreshed: str | None = COMPLETE, cost_refreshed: str | None = ""
    ) -> None:
        self.refreshed = {
            "usage": refreshed,
            "cost": refreshed if cost_refreshed == "" else cost_refreshed,
        }
        self.rows: dict[str, list[dict[str, Any]]] = {"usage": [], "cost": []}
        self.page_rows = 1000
        # Answers given before the real ones, in order.
        self.first: list[httpx.Response] = []
        self.asked: list[httpx.Request] = []

    def add(
        self,
        model: str | None = OPUS,
        *,
        tokens: dict[str, int] | None = None,
        cents: dict[str, str] | None = None,
        others: dict[str, str] | None = None,
        **dimensions: str | None,
    ) -> Reports:
        """One combination of the five dimensions. Cost at list price is a quarter more."""

        group: dict[str, Any] = {
            "model": model,
            "service_tier": "standard",
            "context_window": "0-200k",
            "inference_geo": "global",
            "speed": "standard",
            "workspace_id": None,
            "actor": None,
            **dimensions,
        }
        if tokens is not None:
            counts = {kind: tokens.get(kind, 0) for kind in KINDS}
            usage = {
                **{kind: counts[kind] for kind in KINDS if "." not in kind},
                "cache_creation": {
                    kind.partition(".")[2]: counts[kind] for kind in KINDS if "." in kind
                },
                "total_tokens": sum(counts.values()),
                "server_tool_use": {"web_search_requests": 0},
                "requests": 7,
            }
            self.rows["usage"].append({"group": group, "usage": usage})
        # Anthropic lists every kind of token, at zero when there were none.
        amounts = {**dict.fromkeys(KINDS, "0.000000"), **(cents or {})} if cents is not None else {}
        for kind, amount in (*amounts.items(), *(others or {}).items()):
            token = kind in amounts
            self.rows["cost"].append(
                {
                    "group": {
                        **group,
                        "cost_type": "tokens" if token else kind,
                        "token_type": kind if token else None,
                    },
                    "cost": {
                        "currency": "USD",
                        "amount": amount,
                        "list_amount": str(Decimal(amount) * Decimal("1.25")),
                        "requests": None,
                    },
                }
            )
        return self

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        assert (request.method, request.url.scheme, request.url.host) == (
            "GET",
            "https",
            "api.anthropic.com",
        )
        assert request.headers["anthropic-beta"] == "analytics-usage-cost-2026-08-24"
        assert request.headers["anthropic-version"] == "2026-10-21"
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        report = request.url.path.removeprefix("/v1/organizations/analytics/")
        asked = request.url.params
        grouped = [*DIMENSIONS, *(["cost_type", "token_type"] if report == "cost" else [])]
        assert asked.get_list("group_by[]") == grouped
        assert asked.get_list("workspace_ids[]") == [WORKSPACE]
        assert (asked["starting_at"], asked["ending_at"]) == (
            "2026-11-01T00:00:00Z",
            "2026-12-01T00:00:00Z",
        )
        if self.first:
            return self.first.pop(0)
        start = int(asked.get("page", "page_0").removeprefix("page_"))
        rows, end = self.rows[report], start + self.page_rows
        more = end < len(rows)
        return httpx.Response(
            200,
            json={
                "data": rows[start:end] if self.refreshed[report] else [],
                "has_more": more,
                "next_page": f"page_{end}" if more else None,
                "data_refreshed_at": self.refreshed[report],
            },
        )


@pytest.fixture(autouse=True)
def waits(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    waited: list[float] = []

    async def sleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(billing_anthropic.asyncio, "sleep", sleep)
    yield waited


async def _read(reports: Reports, *, month: str = MONTH, credential: str = TOKEN) -> Any:
    async with httpx.AsyncClient(transport=reports) as http:
        return await read_month(http, credential, workspace_id=WORKSPACE, month=month)


# -- figures that aren't there yet --------------------------------------------------------------


async def test_no_figures_yet_is_not_zero_spend() -> None:
    with pytest.raises(UpstreamError, match="has no figures for November 2026 yet"):
        await _read(Reports(refreshed=None))


@pytest.mark.parametrize("late", ["usage", "cost"])
async def test_a_month_that_isnt_complete_says_so(late: str) -> None:
    early = "2026-11-30T20:00:00Z"
    reports = (
        Reports(refreshed=early, cost_refreshed=COMPLETE)
        if late == "usage"
        else Reports(cost_refreshed=early)
    ).add(tokens={"output_tokens": 10}, cents={"output_tokens": "1.000000"})

    with pytest.raises(UpstreamError, match="go only up to 30 November 2026, 20:00 UTC"):
        await _read(reports)


async def test_one_report_that_has_nothing_yet_is_not_free_usage() -> None:
    reports = Reports(cost_refreshed=None).add(tokens={"output_tokens": 10})

    with pytest.raises(UpstreamError, match="has no figures for November 2026 yet"):
        await _read(reports)


async def test_an_unknown_workspace_is_not_zero_spend() -> None:
    with pytest.raises(UpstreamError, match="gives the same answer for a workspace ID it doesn't"):
        await _read(Reports())


# -- what is asked, and of whom -----------------------------------------------------------------


async def test_it_reads_two_reports_and_never_asks_who_made_a_call() -> None:
    reports = Reports().add(tokens={"output_tokens": 10}, cents={"output_tokens": "1.000000"})

    await _read(reports)

    # The stand-in checks the host, the headers, the period, the workspace and every dimension.
    assert [request.url.path.rsplit("/", 1)[-1] for request in reports.asked] == ["usage", "cost"]
    assert "actor" not in "".join(str(request.url) for request in reports.asked)


async def test_every_page_is_read_and_an_expired_cursor_starts_again() -> None:
    reports = Reports()
    for number in range(5):
        reports.add(
            f"claude-{number}", tokens={"output_tokens": 10}, cents={"output_tokens": "1.000000"}
        )
    reports.page_rows = 2
    whole = await _read(reports)
    pages = len(reports.asked)

    reports.asked, reports.first = [], [httpx.Response(410)]
    again = await _read(reports)

    assert {line.combination.model for line in whole.lines} == {f"claude-{n}" for n in range(5)}
    assert again == whole
    assert len(reports.asked) == pages + 1


@pytest.mark.parametrize(
    "paging",
    [
        {"has_more": True, "next_page": None},
        {"has_more": False, "next_page": "page_1"},
        {"has_more": True, "next_page": 1},
        {"has_more": "yes", "next_page": "page_1"},
    ],
)
async def test_paging_that_contradicts_itself_is_never_the_last_page(
    paging: dict[str, object],
) -> None:
    class Cut(Reports):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            page = json.loads((await super().handle_async_request(request)).content)
            return httpx.Response(200, json={**page, **paging})

    reports = Cut().add(tokens={"output_tokens": 10}, cents={"output_tokens": "1.000000"})
    with pytest.raises(UpstreamError, match="usage report isn't in the form"):
        await _read(reports)
    assert len(reports.asked) == 1


class Refreshing(Reports):
    """Anthropic refreshes its figures after some of the requests."""

    def __init__(self, *after: int) -> None:
        super().__init__()
        self.after = after

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        times = sum(len(self.asked) >= number for number in self.after)
        self.refreshed = dict.fromkeys(self.refreshed, f"2026-12-0{2 + times}T04:00:00Z")
        # A cursor from before the refresh has expired.
        page = request.url.params.get("page")
        if page is not None and len(self.asked) in self.after:
            self.first = [httpx.Response(410)]
        return await super().handle_async_request(request)


async def test_tokens_and_costs_from_two_refreshes_are_never_paired() -> None:
    # Refreshed between the two reports, so both are read again.
    reports = Refreshing(1).add(tokens=BUSY, cents=BUSY_CENTS)

    figures = await _read(reports)

    assert [request.url.path.rsplit("/", 1)[-1] for request in reports.asked] == [
        "usage", "cost", "usage", "cost",
    ]
    assert figures.refreshed_at.day == 3


async def test_a_refresh_while_the_costs_are_read_starts_both_again() -> None:
    reports = Refreshing(2)
    reports.page_rows = 6
    reports.add(tokens=BUSY, cents=BUSY_CENTS).add(HAIKU, tokens=BUSY, cents=BUSY_CENTS)

    await _read(reports)

    names = [request.url.path.rsplit("/", 1)[-1] for request in reports.asked]
    assert names[:3] == ["usage", "cost", "cost"]
    # The costs started again from a newer refresh, so the tokens did too.
    assert names.count("usage") == 2


async def test_reports_that_never_agree_are_refused() -> None:
    reports = Refreshing(1, 2, 3, 4, 5).add(tokens=BUSY, cents=BUSY_CENTS)

    with pytest.raises(UpstreamError, match="tokens and costs from different refreshes"):
        await _read(reports)
    assert len(reports.asked) == 6


async def test_a_report_that_never_settles_stops() -> None:
    reports = Reports()
    reports.first = [httpx.Response(410)] * 5

    with pytest.raises(UpstreamError, match="kept changing"):
        await _read(reports)
    assert len(reports.asked) == 3


async def test_it_waits_as_long_as_anthropic_asks_and_then_gives_up(waits: list[float]) -> None:
    reports = Reports().add(tokens={"output_tokens": 10}, cents={"output_tokens": "1.000000"})
    reports.first = [
        httpx.Response(429, headers={"retry-after": "7"}),
        httpx.Response(429, headers={"retry-after": "99999"}),
        httpx.Response(429),
    ]
    await _read(reports)
    assert waits == [7, 60, 10]

    reports.first = [httpx.Response(429)] * 4
    with pytest.raises(UpstreamError, match="too many requests"):
        await _read(reports)


@pytest.mark.parametrize(
    ("status", "says"),
    [
        (400, "HIPAA readiness"),
        (401, "Sign in again"),
        (403, "org:admin"),
        (404, "may not have"),
        (307, "answered 307"),
        (500, "answered 500"),
    ],
)
async def test_a_refusal_is_explained_and_repeats_nothing_that_was_sent(
    status: int, says: str
) -> None:
    reports = Reports()
    reports.first = [
        httpx.Response(
            status,
            json={"error": {"message": f"bad {TOKEN}"}},
            headers={"request-id": "req_1", "location": "https://evil.example"},
        )
    ]

    with pytest.raises(UpstreamError, match=says) as refused:
        await _read(reports)
    assert "req_1" in refused.value.message
    assert TOKEN not in f"{refused.value.message}{refused.value.details}"
    assert len(reports.asked) == 1


@pytest.mark.parametrize("credential", ["", "two words", "sk-ant\n", "sk-ant-\u00e9"])
async def test_a_credential_with_a_stray_character_is_never_sent_or_quoted(
    credential: str,
) -> None:
    reports = Reports()

    with pytest.raises(ValidationError) as refused:
        await _read(reports, credential=credential)
    assert not credential or credential not in refused.value.message
    assert reports.asked == []


async def test_a_month_before_the_reports_begin_is_refused() -> None:
    reports = Reports()

    with pytest.raises(ValidationError, match="start in January 2026"):
        await _read(reports, month="2025-12")
    assert reports.asked == []


@pytest.mark.parametrize(
    "change",
    [
        lambda page: page.pop("data_refreshed_at"),
        lambda page: page["data"][0].pop("group"),
        lambda page: page["data"][0]["group"].pop("speed"),
        lambda page: page["data"][0].update(usage={}, cost={}),
        lambda page: page["data"][0].update(usage={"output_tokens": "10"}, cost={"amount": 5}),
        lambda page: page.update(data="none"),
    ],
)
async def test_an_answer_in_another_form_is_never_guessed_at(change: Any) -> None:
    class Changed(Reports):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            page = json.loads((await super().handle_async_request(request)).content)
            change(page)
            return httpx.Response(200, json=page)

    reports = Changed().add(tokens={"output_tokens": 10}, cents={"output_tokens": "1.000000"})
    with pytest.raises(UpstreamError, match="isn't in the form"):
        await _read(reports)


async def test_only_us_dollars_are_accepted() -> None:
    reports = Reports().add(tokens={"output_tokens": 10}, cents={"output_tokens": "1.000000"})
    reports.rows["cost"][0]["cost"]["currency"] = "EUR"

    with pytest.raises(UpstreamError, match="US dollars"):
        await _read(reports)


# -- the file, and what MOSAIC makes of it ------------------------------------------------------

BUSY = {
    "uncached_input_tokens": 2_000_000,
    "cache_read_input_tokens": 10_000_000,
    "cache_creation.ephemeral_5m_input_tokens": 400_000,
    "cache_creation.ephemeral_1h_input_tokens": 100_000,
    "output_tokens": 500_000,
}
# $4 and $20 a million, $0.20 for a cache read, $5 and $8 for a cache write.
BUSY_CENTS = {
    "uncached_input_tokens": "800.000000",
    "cache_read_input_tokens": "200.000000",
    "cache_creation.ephemeral_5m_input_tokens": "200.000000",
    "cache_creation.ephemeral_1h_input_tokens": "80.000000",
    "output_tokens": "1000.000000",
}


async def _file(reports: Reports) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(template_csv(await _read(reports)))))


async def _imported(reports: Reports) -> BillingIngestionResult:
    return ingest_billing_bytes(
        template_csv(await _read(reports)).encode(),
        file_name="anthropic.csv",
        provider="mosaicTemplate",
        pricing_cloud="anthropic",
        source_month=MONTH,
        today=date(2026, 12, 10),
    )


async def test_cents_become_dollars_once_and_exactly() -> None:
    reports = Reports().add(
        tokens={"uncached_input_tokens": 3, "output_tokens": 1},
        cents={"uncached_input_tokens": "41280.000000", "output_tokens": "0.000001"},
    )

    costs = {row["usage_category"]: row["eligible_cost_usd"] for row in await _file(reports)}

    assert {name: Decimal(cost) for name, cost in costs.items()} == {
        "inputTokens": Decimal("412.8"),
        "outputTokens": Decimal("0.00000001"),
    }
    assert not any("E" in cost for cost in costs.values())


async def test_a_month_becomes_one_rate_for_each_kind_of_token() -> None:
    result = await _imported(Reports().add(tokens=BUSY, cents=BUSY_CENTS))

    [rate] = result.candidates
    assert (rate.model, rate.publisher, rate.pricing_cloud) == (OPUS, "Anthropic", "anthropic")
    assert (rate.input_per_million, rate.output_per_million) == (4.0, 20.0)
    assert rate.cached_input_per_million == 0.2
    # Cache writes are kept as evidence. MOSAIC has no price for them.
    assert (rate.cache_write_tokens, rate.cache_write_cost_usd) == (500_000, 2.8)
    assert rate.publishable
    assert (rate.source_account_id, rate.routing_mode) == (WORKSPACE, "global")
    # The workspace isn't proof of which endpoint used it, so an administrator chooses.
    assert (rate.mapping_confidence, rate.suggested_scope) == ("unmatched", "excluded")
    assert result.total_eligible_cost_usd == pytest.approx(22.8)
    assert not [issue for issue in result.issues if issue.severity == "blocker"]
    assert not any("Observed" in warning for warning in rate.warnings)


async def test_us_processing_keeps_a_rate_of_its_own() -> None:
    dearer = {kind: str(Decimal(cents) * Decimal("1.1")) for kind, cents in BUSY_CENTS.items()}
    reports = Reports().add(tokens=BUSY, cents=BUSY_CENTS)
    reports.add(tokens=BUSY, cents=dearer, inference_geo="us")

    rates = {rate.routing_mode: rate for rate in (await _imported(reports)).candidates}

    assert {geo: rate.input_per_million for geo, rate in rates.items()} == {
        "global": 4.0,
        "us": 4.4,
    }
    assert any("us" in warning for warning in rates["us"].warnings)


@pytest.mark.parametrize(
    ("dimensions", "says"),
    [
        ({"service_tier": "batch"}, "Service tier batch"),
        ({"service_tier": "priority_on_demand"}, "Service tier priority_on_demand"),
        ({"service_tier": None}, "Service tier not given"),
        ({"speed": "fast"}, "The fast speed"),
        ({"context_window": "200k-1M"}, "Prompts over 200,000 tokens"),
        ({"model": None}, "didn't say which model"),
    ],
)
async def test_tokens_with_another_price_never_move_the_rate(
    dimensions: dict[str, str | None], says: str
) -> None:
    alone = (await _imported(Reports().add(tokens=BUSY, cents=BUSY_CENTS))).candidates
    reports = Reports().add(tokens=BUSY, cents=BUSY_CENTS)
    reports.add(tokens=BUSY, cents=dict.fromkeys(KINDS, "77.000000"), **dimensions)

    result = await _imported(reports)

    assert result.candidates == alone
    assert result.total_eligible_cost_usd == pytest.approx(22.8)
    assert result.total_excluded_cost_usd == pytest.approx(3.85)
    [left_out] = [item for item in result.evidence_items if item.usage_category == "excluded"]
    assert says in (left_out.excluded_reason or "")
    assert left_out.excluded_cost_usd == pytest.approx(3.85)


@pytest.mark.parametrize("missing", ["speed", "context_window", "inference_geo"])
async def test_tokens_without_a_value_count_and_the_summary_says_so(missing: str) -> None:
    reports = Reports().add(tokens=BUSY, cents=BUSY_CENTS, **{missing: None})

    [rate] = (await _imported(reports)).candidates
    assert (rate.input_per_million, rate.publishable) == (4.0, True)
    words = {"speed": "speed", "context_window": "prompt length", "inference_geo": "region"}
    said = script.summary(await _read(reports))
    assert f"Anthropic gave no {words[missing]} for tokens that cost $22.80. They count." in said


async def test_the_summary_says_nothing_about_values_that_are_there() -> None:
    figures = await _read(Reports().add(tokens=BUSY, cents=BUSY_CENTS))
    assert "Anthropic gave no" not in script.summary(figures)


async def test_priority_tier_tokens_are_never_free() -> None:
    result = await _imported(Reports().add(tokens=BUSY, cents={}, service_tier="priority"))

    assert result.candidates == []
    [left_out] = result.evidence_items
    assert "A commitment covers these tokens" in (left_out.excluded_reason or "")


@pytest.mark.parametrize("cents", [None, {}, {**BUSY_CENTS, "uncached_input_tokens": "0.000000"}])
async def test_tokens_without_a_cost_are_never_free(cents: dict[str, str] | None) -> None:
    result = await _imported(Reports().add(tokens=BUSY, cents=cents))

    assert not any(rate.publishable for rate in result.candidates)
    assert any("without a cost" in (item.excluded_reason or "") for item in result.evidence_items)


async def test_a_cost_without_tokens_isnt_a_rate() -> None:
    reports = Reports().add(tokens={**BUSY, "output_tokens": 0}, cents=BUSY_CENTS)

    result = await _imported(reports)

    [rate] = result.candidates
    assert not rate.publishable
    assert result.total_excluded_cost_usd == pytest.approx(10.0)


async def test_a_cost_without_tokens_is_never_hidden_among_tokens_at_another_price() -> None:
    reports = Reports().add(
        tokens={**BUSY, "output_tokens": 0}, cents=BUSY_CENTS, context_window="200k-1M"
    )

    rows = {row["excluded_reason"]: row for row in await _file(reports)}

    alone = rows["Anthropic reported this cost without tokens."]
    assert (alone["usage_quantity"], Decimal(alone["excluded_cost_usd"])) == ("0", 10)
    assert len(rows) == 2


async def test_a_charge_says_whether_it_was_for_tokens() -> None:
    reports = Reports().add(
        tokens={**BUSY, "output_tokens": 0},
        cents={**BUSY_CENTS, "a_new_kind_of_token": "30.000000"},
        others={"web_search": "1000.000000", "a_new_one": "2.000000"},
    )

    reasons = [row["excluded_reason"] for row in await _file(reports) if row["excluded_reason"]]

    assert len(reasons) == 4
    assert sorted(r for r in reasons if not billing_anthropic.not_for_tokens(r)) == [
        "Anthropic reported this cost without tokens.",
        "MOSAIC has no price for Anthropic's a_new_kind_of_token tokens.",
    ]


async def test_other_charges_are_shown_and_never_become_a_rate() -> None:
    reports = Reports().add(tokens=BUSY, cents=BUSY_CENTS, others={"web_search": "1000.000000"})
    reports.add(None, others={"code_execution": "50.000000", "session_usage": "8.000000"})
    reports.add(None, others={"a_new_one": "2.000000"})

    result = await _imported(reports)

    [rate] = result.candidates
    assert (rate.input_per_million, rate.output_per_million) == (4.0, 20.0)
    left_out = {
        item.excluded_reason: item.excluded_cost_usd
        for item in result.evidence_items
        if item.usage_category == "excluded"
    }
    assert sorted(left_out.values()) == [0.02, 0.08, 0.5, 10.0]
    assert any("a_new_one" in (reason or "") for reason in left_out)
    assert result.total_excluded_cost_usd == pytest.approx(10.6)


async def test_the_file_holds_figures_only_and_is_the_same_each_time() -> None:
    reports = Reports().add(tokens=BUSY, cents=BUSY_CENTS)
    reports.add(HAIKU, tokens=BUSY, cents=BUSY_CENTS)
    first = template_csv(await _read(reports))
    for rows in reports.rows.values():
        rows.reverse()
    reports.refreshed = dict.fromkeys(reports.refreshed, "2026-12-05T08:00:00Z")

    # The same bytes, so MOSAIC sees that it already has this month.
    assert template_csv(await _read(reports)) == first
    assert TOKEN not in first and "sk-ant" not in first and "@" not in first


async def test_a_file_imported_for_another_cloud_is_a_warning_in_the_review() -> None:
    text = template_csv(await _read(Reports().add(tokens=BUSY, cents=BUSY_CENTS)))

    def imported(cloud: str, content: str = text) -> BillingIngestionResult:
        return ingest_billing_bytes(
            content.encode(),
            file_name="anthropic.csv",
            provider="mosaicTemplate",
            pricing_cloud=cloud,
            source_month=MONTH,
        )

    other = imported("commercial")

    # Said once for the file, not for each row, and it blocks nothing.
    [warning] = [issue for issue in other.issues if issue.code == "pricingCloudDiffers"]
    assert warning.severity == "warning"
    assert "its prices are for anthropic" in warning.message
    assert "importing them for commercial" in warning.message
    assert [rate.pricing_cloud for rate in other.candidates] == ["commercial"]
    assert other.candidates[0].publishable

    unnamed = text.replace(",anthropic,anthropic,", ",anthropic,,")
    for same in (imported("anthropic"), imported("commercial", unnamed)):
        assert not [issue for issue in same.issues if issue.code == "pricingCloudDiffers"]


@pytest.mark.parametrize("first", ["the script", "its reader"])
def test_the_script_starts_with_nothing_loaded_before_it(first: str) -> None:
    """An administrator runs it alone. Here, other tests have already loaded what it needs."""

    alone = {name: value for name, value in os.environ.items() if "ANTHROPIC" not in name.upper()}
    command = {
        "the script": [str(Path(__file__).parents[3] / "scripts" / "export_anthropic_billing.py")],
        "its reader": ["-c", "import mosaic_api.integrations.billing_anthropic"],
    }[first]

    ran = subprocess.run(
        [sys.executable, *command], capture_output=True, text=True, check=False, env=alone
    )

    assert "Traceback" not in ran.stderr, ran.stderr
    # Without a sign-in it stops there, and so it asks nobody for anything.
    if first == "the script":
        assert ran.returncode != 0 and "ANTHROPIC_AUTH_TOKEN" in ran.stdout + ran.stderr
    else:
        assert ran.returncode == 0


def test_when_a_month_settles() -> None:
    assert settles_on("2026-10") == date(2026, 11, 8)
    assert settles_on("2026-12") == date(2027, 1, 8)


# -- the script an administrator runs -----------------------------------------------------------


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", f"{TOKEN}\n")
    monkeypatch.setattr(script, "today", lambda: date(2026, 12, 3))
    return tmp_path


def _run(monkeypatch: pytest.MonkeyPatch, reports: Reports, *options: str) -> int:
    monkeypatch.setattr(script, "client", lambda: httpx.AsyncClient(transport=reports))
    try:
        return int(script.run(script.parse(["--workspace-id", WORKSPACE, *options])))
    except SystemExit as stopped:
        return int(stopped.code or 0)


def test_the_script_writes_last_month_and_says_what_it_holds(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    reports = Reports().add(tokens=BUSY, cents=BUSY_CENTS, others={"web_search": "1000.000000"})

    assert _run(monkeypatch, reports) == 0

    said = capsys.readouterr()
    written = (folder / "anthropic-2026-11.csv").read_bytes()
    result = ingest_billing_bytes(
        written,
        file_name="anthropic-2026-11.csv",
        provider="mosaicTemplate",
        pricing_cloud="anthropic",
        source_month=MONTH,
    )
    assert [rate.input_per_million for rate in result.candidates] == [4.0]
    assert "claude-opus-5-6, global: $22.80 ($28.50 at list price)" in said.out
    assert "$10.00 ($12.50 at list price): Web search." in said.out
    assert "In all: $32.80 ($41.00 at list price)" in said.out
    # It's 3 December, and November can still change.
    assert "until about 8 December 2026" in said.out
    assert f"the source scope {WORKSPACE}" in said.out
    assert TOKEN not in f"{said.out}{said.err}{written.decode()}"


def test_the_script_never_replaces_a_file_and_asks_nothing_first(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (folder / "mine.csv").write_text("kept")
    reports = Reports().add(tokens=BUSY, cents=BUSY_CENTS)

    assert _run(monkeypatch, reports, "--output", "mine.csv") == 2
    assert (folder / "mine.csv").read_text() == "kept"
    said = capsys.readouterr().err
    assert "already exists" in said
    assert "mine" not in said
    assert reports.asked == []


@pytest.mark.parametrize(
    ("options", "says"),
    [
        (["--month", "2026-12"], "a finished month, as YYYY-MM, such as 2026-11"),
        (["--month", "November"], "a finished month, as YYYY-MM, such as 2026-11"),
        (["--month", "1999-01"], "a finished month, as YYYY-MM, such as 2026-11"),
        (["--workspace-id", "Default"], "starts with wrkspc_"),
        (["--output", "missing/november.csv"], "folder for that file doesn't exist"),
        (["--output", "november"], "ends in .csv"),
        # Left out, it has a name of its own. Given as nothing, it's a mistake.
        (["--output", ""], "ends in .csv"),
        (["--month", ""], "a finished month, as YYYY-MM, such as 2026-11"),
    ],
)
def test_the_script_refuses_what_it_cant_use_before_it_asks(
    options: list[str],
    says: str,
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    reports = Reports()

    assert _run(monkeypatch, reports, *options) == 2
    said = capsys.readouterr().err
    assert says in said
    assert "missing" not in said
    assert (reports.asked, list(folder.iterdir())) == ([], [])


def test_the_script_reads_one_variable_and_takes_no_key(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN")
    monkeypatch.setenv("ANTHROPIC_API_KEY", TOKEN)
    reports = Reports()

    assert _run(monkeypatch, reports) == 2
    assert "ANTHROPIC_AUTH_TOKEN" in capsys.readouterr().err
    assert reports.asked == []


# Nothing says that this is one.
UNKNOWN = "a-sign-in-of-another-kind"


@pytest.mark.parametrize("sign_in", [TOKEN, UNKNOWN], ids=["Anthropic's", "unknown"])
@pytest.mark.parametrize(
    "mistake",
    [
        ["--token", "{}"],
        ["--api-key={}"],
        ["{}"],
        ["--out", "{}"],
        ["--work", "{}"],
        ["--help={}"],
        ["--month", "--output", "{}"],
    ],
    ids=[
        "option",
        "with an equals sign",
        "alone",
        "a short form",
        "another short form",
        "for an option without a value",
        "after an option that lost its value",
    ],
)
def test_the_script_never_repeats_what_might_be_a_sign_in(
    mistake: list[str],
    sign_in: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    with pytest.raises(SystemExit) as stopped:
        script.parse(["--workspace-id", WORKSPACE, *(word.format(sign_in) for word in mistake)])

    said = capsys.readouterr()
    assert stopped.value.code == 2
    assert sign_in not in f"{said.out}{said.err}"
    assert "ANTHROPIC_AUTH_TOKEN" in said.err
    # Signing out cancels a token, but not a key.
    assert LOGOUT in said.err
    assert "deleted where it was made, such as the Claude Console" in said.err
    assert all(option in said.err for option in ("--workspace-id", "--month", "--output"))


def test_the_profile_to_sign_out_of_is_the_documented_one() -> None:
    guide = (Path(script.__file__).parents[1] / "docs" / "pricing.md").read_text("utf-8")
    assert "ant auth login --profile mosaic-costs " in guide
    assert "ant auth logout --profile mosaic-costs\n" in guide
    for message in (script.REFUSED, script.HOLDS_A_SIGN_IN):
        assert "mosaic-costs if you followed docs/pricing.md" in message


# With the profile's name. Without it, the active one is signed out, which can be another.
LOGOUT = "ant auth logout --profile <profile>"
# Not the one in the environment, but still one.
ANOTHER = "sk-ant-api03-another-one"


@pytest.mark.parametrize("sign_in", [TOKEN, ANOTHER], ids=["the one in use", "another one"])
@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--workspace-id", "{}"),
        ("--month", "{}"),
        ("--output", "{}"),
        ("--output", "{}/report.csv"),
        ("--output", "{}.csv"),
        ("--output", "kept/november-{}.csv"),
    ],
)
def test_a_sign_in_inside_a_value_is_refused_without_being_repeated(
    option: str,
    value: str,
    sign_in: str,
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (folder / "kept").mkdir()
    (folder / "kept" / f"november-{sign_in}.csv").write_text("kept")
    before = sorted(folder.rglob("*"))
    reports = Reports().add(tokens=BUSY, cents=BUSY_CENTS)

    assert _run(monkeypatch, reports, option, value.format(sign_in)) == 2

    said = capsys.readouterr()
    assert sign_in not in f"{said.out}{said.err}"
    assert "That command holds a sign-in" in said.err
    assert LOGOUT in said.err
    assert "deleted where it was made, such as the Claude Console" in said.err
    # Not as the name of a file, either.
    assert (reports.asked, sorted(folder.rglob("*"))) == ([], before)


def test_a_sign_in_is_found_before_the_path_is_tidied(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Path() turns the slashes round on Windows, and drops one of two.
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "odd//sign/in")
    reports = Reports()

    assert _run(monkeypatch, reports, "--output", "odd//sign/in.csv") == 2
    assert "That command holds a sign-in" in capsys.readouterr().err
    assert reports.asked == []


@pytest.mark.parametrize(
    "options",
    [
        ["--output", TOKEN, "--output", "report.csv"],
        ["--month", TOKEN, "--month", MONTH],
        ["--output", TOKEN, "--help"],
        ["--help", TOKEN],
    ],
    ids=["given twice", "month given twice", "before help", "after help"],
)
@pytest.mark.parametrize("signed_in", [True, False], ids=["signed in", "not signed in"])
def test_a_sign_in_is_found_even_if_its_value_isnt_used(
    options: list[str],
    signed_in: bool,
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if not signed_in:
        monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN")
    reports = Reports().add(tokens=BUSY, cents=BUSY_CENTS)

    assert _run(monkeypatch, reports, *options) == 2

    said = capsys.readouterr()
    assert "That command holds a sign-in" in said.err
    assert TOKEN not in f"{said.out}{said.err}"
    assert (reports.asked, list(folder.iterdir())) == ([], [])


def _fail(*_args: object, **_options: object) -> None:
    raise PermissionError(13, "Permission denied", "private-name.csv")


def _fill_the_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let a file be made, but nothing be written to it."""

    open_file = Path.open

    def open_a_full_disk(path: Path, *args: Any, **options: Any) -> Any:
        file = open_file(path, *args, **options)
        monkeypatch.setattr(file, "write", _fail)
        return file

    monkeypatch.setattr(Path, "open", open_a_full_disk)


@pytest.mark.parametrize("step", ["exists", "is_dir", "open", "write"])
def test_a_file_that_cant_be_written_is_refused_without_its_name(
    step: str,
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if step == "write":
        _fill_the_disk(monkeypatch)
    else:
        monkeypatch.setattr(Path, step, _fail)
    reports = Reports().add(tokens=BUSY, cents=BUSY_CENTS)
    result = _run(monkeypatch, reports, "--output", "private-name.csv")
    monkeypatch.undo()

    said = capsys.readouterr()
    assert result == (1 if step in {"open", "write"} else 2)
    assert "can't be written" in said.err
    assert "private-name" not in f"{said.out}{said.err}"
    # Half a file isn't left behind, so there's no warning about one.
    assert "may still be there" not in said.err
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize("left", [True, False], ids=["left behind", "gone already"])
def test_part_of_a_file_that_cant_be_removed_is_never_left_without_a_word(
    left: bool,
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    unlink = Path.unlink

    def gone(path: Path, *, missing_ok: bool = False) -> None:
        unlink(path)
        unlink(path, missing_ok=missing_ok)

    _fill_the_disk(monkeypatch)
    monkeypatch.setattr(Path, "unlink", _fail if left else gone)
    reports = Reports().add(tokens=BUSY, cents=BUSY_CENTS)
    result = _run(monkeypatch, reports, "--output", "private-name.csv")
    monkeypatch.undo()

    said = capsys.readouterr()
    assert result == 1
    assert "private-name" not in f"{said.out}{said.err}"
    assert [file.name for file in folder.iterdir()] == (["private-name.csv"] if left else [])
    # It could be taken for the whole month.
    warned = "part of it may still be there" in said.err and "don't import it" in said.err
    assert warned is left
    assert ("Remove it before you try again" in said.err) is left


def test_the_script_names_its_options_when_one_is_missing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as stopped:
        script.parse([])
    assert stopped.value.code == 2
    assert "--workspace-id" in capsys.readouterr().err


def test_the_script_writes_nothing_when_the_month_isnt_ready(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(monkeypatch, Reports(refreshed=None)) == 1

    assert "No file was written." in capsys.readouterr().err
    assert list(folder.iterdir()) == []


# -- from the file to a price -------------------------------------------------------------------


async def test_an_uploaded_month_prices_the_endpoint_only_once_its_published() -> None:
    endpoints = InMemoryModelEndpointRepository()
    actor = Actor(object_id="admin-1", tenant_id="tenant-1")
    await endpoints.save_endpoint(
        ModelEndpoint(
            id="claude",
            tenant_id=actor.tenant_id,
            name="Claude production",
            provider=ModelProvider.ANTHROPIC,
            endpoint=ANTHROPIC_ORIGIN,
            anthropic=AnthropicSettings(us_processing_only=True),
            declared_deployments=[
                DeclaredDeployment(
                    deployment_name=OPUS, model_name=OPUS, api_shape="anthropicMessages"
                )
            ],
        ),
        AuditEvent(
            id="audit-1",
            tenant_id=actor.tenant_id,
            action="test.seed",
            resource_type="seed",
            resource_id="seed",
            actor_object_id=actor.object_id,
        ),
    )
    today = date(2026, 12, 10)
    service = PricingService(
        InMemoryPricingRepository(),
        endpoint_repository=endpoints,
        gateway_repository=InMemoryGatewayRepository(),
        clock=lambda: datetime(2026, 12, 10, 12, tzinfo=UTC),
    )
    dearer = {kind: str(Decimal(cents) * Decimal("1.1")) for kind, cents in BUSY_CENTS.items()}
    reports = Reports().add(tokens=BUSY, cents=BUSY_CENTS)
    reports.add(tokens=BUSY, cents=dearer, inference_geo="us")
    key = f"claude/{OPUS}"

    run = await service.import_billing_data(
        actor,
        provider="mosaicTemplate",
        pricing_cloud="anthropic",
        source_month=MONTH,
        file_name="anthropic-2026-11.csv",
        content=template_csv(await _read(reports)).encode(),
    )
    assert (await service.pricer(actor.tenant_id)).rate(key, today).entry is None

    # Without a published price, the 10% is something MOSAIC would add.
    [before] = (await service.endpoints(actor))[0].deployments
    assert (before.price_multiplier, before.price_multiplier_reason) == (1.1, US_PROCESSING_REASON)

    [us] = [rate for rate in run.candidates if rate.routing_mode == "us"]
    await service.update_billing_mappings(
        actor,
        run.id,
        BillingMappingsUpdateRequest(
            mappings=[
                BillingCandidateMapping(
                    candidate_id=us.candidate_id,
                    scope="deployment",
                    deployment_key=key,
                    confirmed=True,
                )
            ]
        ),
    )
    assert (await service.pricer(actor.tenant_id)).rate(key, today).entry is None
    await service.publish_billing_run(actor, run.id)

    rate = (await service.pricer(actor.tenant_id)).rate(key, today)
    assert rate.entry is not None and rate.entry.origin == "billing"
    # What was charged already has the 10% for US processing, so it isn't added again, and no page
    # is told that it is.
    assert token_amount(rate.entry, 1_000_000, 1_000_000) == pytest.approx(4.4 + 22.0)
    [after] = (await service.endpoints(actor))[0].deployments
    assert after.priced
    assert (after.price_multiplier, after.price_multiplier_reason) == (None, None)
