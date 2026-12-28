"""Usage from self-hosted gateways, read from the Application Insights resource they report to."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import pytest
from loganalytics_double import GatewayCall
from mosaic_api.domain import (
    ApiShape,
    BindingSource,
    Entitlement,
    EntitlementBinding,
    EntitlementResource,
    EntitlementSubject,
    GatewayRuntimeChoice,
    ModelApi,
    ModelProvider,
    Publication,
    SelfHostedGateway,
    SelfHostedUsageSource,
)
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.loganalytics import (
    LogQueryAccessError,
    QueryWindow,
    Row,
    calls_query,
    runtime_calls_query,
    runtime_denials_query,
    runtime_peaks_query,
    runtime_probe_query,
    runtime_tokens_query,
    served_by,
)
from mosaic_api.services.analytics.rows import Activity, kpis
from mosaic_api.services.runtime_usage import calls_counted
from mosaic_api.services.telemetry import published_apis
from mosaic_api.services.usage_rollup import (
    DayFold,
    LinkResolver,
    RuntimeUsageSource,
    UsageRollupService,
    merge_run,
)
from mosaic_api.usage_telemetry import (
    RolledUpApi,
    SummaryDimension,
    SummaryPeriod,
    UsageFact,
    UsageMetrics,
    UsageRollupState,
    content_hash,
    day_bucket,
    usage_fact_id,
    usage_rollup_state_id,
    usage_summary_id,
)
from runtime_logs_double import FakeRuntimeLogs, at
from test_usage_rollup import (
    ALICE,
    GATEWAY,
    NOW,
    RESOURCE_ID,
    TENANT,
    TODAY,
    RollupHarness,
    _audit,
    build_harness,
)

RUNTIME = "runtime-plant"
INSIGHTS = (
    "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg"
    "/providers/Microsoft.Insights/components/appi-edge"
)
SOURCE = RuntimeUsageSource(
    runtime_id=RUNTIME, gateway_id=GATEWAY, gateway_name="Plant-Edge", resource_id=INSIGHTS
)
WINDOW = QueryWindow(datetime(2026, 3, 18, tzinfo=UTC), datetime(2026, 3, 18, 16, tzinfo=UTC))
DAY = TODAY.isoformat()


class RoutedLogs:
    """Answers the API Management resource from its logs, and the runtime's from its traces."""

    def __init__(self, harness: RollupHarness, runtime: FakeRuntimeLogs) -> None:
        self._gateway = harness.logs
        self._runtime = runtime

    async def query(
        self, resource_id: str, query: str, *, start: datetime, end: datetime
    ) -> list[Row]:
        logs = self._runtime if resource_id == INSIGHTS else self._gateway
        return await logs.query(resource_id, query, start=start, end=end)


class RuntimeHarness:
    def __init__(self) -> None:
        self.base = build_harness()
        self.runtime = FakeRuntimeLogs(service=GATEWAY)
        self.sources: list[RuntimeUsageSource] = [SOURCE]
        self.source_failure: Exception | None = None
        self.service = UsageRollupService(
            self.base.rollups,
            gateway_repository=self.base.gateways,
            entitlement_repository=self.base.entitlements,
            directory_repository=self.base.directory,
            logs=RoutedLogs(self.base, self.runtime),
            telemetry=None,
            tenant_id=TENANT,
            backfill_max_days=3,
            clock=lambda: self.base.now,
            owner_id="rollup-runtime",
            runtime_sources=self._sources,
        )

    async def _sources(self, tenant_id: str) -> Sequence[RuntimeUsageSource]:
        assert tenant_id == TENANT
        if self.source_failure is not None:
            raise self.source_failure
        return self.sources

    async def seed(self) -> None:
        await self.base.seed()
        await self.base.gateways.save_publication(
            Publication(
                id="publication-edge",
                tenant_id=TENANT,
                gateway_id=GATEWAY,
                model_endpoint_id="endpoint-chat",
                deployment_name="chat-edge",
                provider=ModelProvider.AZURE_OPENAI,
                display_name="Edge chat",
                api_name="edge-chat",
                api_path="edge-chat",
                backend_name="edge-chat",
                fragment_name="edge-chat",
                product_name="edge-chat",
                subscription_name="edge-chat",
                shape_version="v1",
                api_shape=ApiShape.AZURE_OPENAI,
                runtime_target=GatewayRuntimeChoice(kind="selfHosted", runtime_id=RUNTIME),
            ),
            _audit("publication"),
        )
        await self.base.gateways.save_model_api(
            ModelApi(
                id="model-api-edge",
                tenant_id=TENANT,
                gateway_id=GATEWAY,
                api_name="edge-chat",
                display_name="Edge chat",
                path="edge-chat",
                publication_id="publication-edge",
            ),
            _audit("model-api"),
        )
        await self.base.entitlements.save_entitlement(
            Entitlement(
                id="grant-edge",
                tenant_id=TENANT,
                subject=EntitlementSubject(kind="user", id=f"principal-{ALICE}"),
                resource=EntitlementResource(kind="modelApi", id="model-api-edge"),
                binding=EntitlementBinding(
                    gateway_id=GATEWAY,
                    attribution_key="k-edge",
                    source=BindingSource.ORCHESTRATED,
                ),
            ),
            _audit("entitlement"),
        )

    async def run(self, cycles: int = 3) -> list[UsageRollupState]:
        states: list[UsageRollupState] = []
        for _ in range(cycles):
            states = await self.service.run_cycle()
        return states

    async def facts(self) -> list[UsageFact]:
        return await self.base.rollups.list_facts(
            TENANT, start_day="2026-03-01", end_day="2026-03-31", link_keys=["k-edge"]
        )

    async def entries(
        self,
        dimension: SummaryDimension,
        day: str = DAY,
        *,
        runtime: bool = True,
        period: SummaryPeriod = "day",
    ) -> dict[str, UsageMetrics]:
        summaries = await self.base.rollups.list_summaries(
            TENANT, period=period, start=day, end=day, dimensions=[dimension]
        )
        return {
            entry.key: entry.metrics
            for summary in summaries
            if (summary.runtime_id is not None) == runtime
            for entry in summary.entries
        }


@pytest.fixture
async def edge() -> RuntimeHarness:
    harness = RuntimeHarness()
    await harness.seed()
    return harness


def _managed_call(hour: int = 9) -> GatewayCall:
    return GatewayCall(
        time=at(NOW, hour),
        api="chat",
        grant="k-alice",
        prompt_tokens=7,
        completion_tokens=3,
        deployment="chat-prod",
        model="gpt-4o",
    )


async def test_calls_and_tokens_count_for_the_grant_and_its_person(edge: RuntimeHarness) -> None:
    edge.runtime.serve(at(NOW, 10), "call-1")
    edge.runtime.serve(at(NOW, 10, 5), "call-2", prompt=300, completion=100)
    await edge.run()

    [fact] = await edge.facts()
    assert (fact.gateway_id, fact.runtime_id) == (GATEWAY, RUNTIME)
    assert (fact.entitlement_id, fact.caller_object_id) == ("grant-edge", ALICE)
    assert (fact.metrics.requests, fact.metrics.ok) == (2, 2)
    assert (fact.metrics.prompt_tokens, fact.metrics.completion_tokens) == (380, 120)
    assert (fact.metrics.total_tokens, fact.metrics.metered_requests) == (500, 2)
    # The busiest minute combines the traces' calls and the metric's tokens.
    assert (fact.metrics.peak_minute_requests, fact.metrics.peak_minute_tokens) == (1, 400)
    [part] = fact.breakdown
    assert (part.api_name, part.client_app_id, part.metrics.total_tokens) == (
        "edge-chat",
        "app-1",
        500,
    )
    for dimension, key in (
        ("total", ""),
        ("caller", ALICE),
        ("grant", "trace:k-edge"),
        ("api", "edge-chat"),
        ("clientApp", "app-1|edge-chat"),
        ("deployment", "endpoint-chat/chat-edge"),
    ):
        entry = (await edge.entries(dimension))[key]  # type: ignore[arg-type]
        assert (entry.requests, entry.total_tokens) == (2, 500), dimension


async def test_a_gateways_totals_add_both_sources_once(edge: RuntimeHarness) -> None:
    edge.base.logs.calls = [_managed_call()]
    edge.runtime.serve(at(NOW, 10), "call-1")
    await edge.run()

    assert await edge.base.total_requests(DAY) == 2
    assert await edge.base.total_requests("2026-03-01", period="month") == 2
    managed = (await edge.entries("total", runtime=False))[""]
    local = (await edge.entries("total"))[""]
    assert (managed.requests, managed.total_tokens) == (1, 10)
    assert (local.requests, local.total_tokens) == (1, 100)


async def test_rolling_up_again_changes_nothing(edge: RuntimeHarness) -> None:
    edge.base.logs.calls = [_managed_call()]
    edge.runtime.serve(at(NOW, 10), "call-1")
    await edge.run()
    written = edge.base.rollups.upserted
    await edge.run(1)
    assert edge.base.rollups.upserted == written
    assert edge.base.rollups.deleted == 0


async def test_a_call_counts_once_however_often_its_rows_arrive(edge: RuntimeHarness) -> None:
    edge.runtime.serve(at(NOW, 10), "call-1")
    edge.runtime.traces.extend(list(edge.runtime.traces))
    # The same rows again, under the names the resource's own tables have.
    edge.runtime.serve(at(NOW, 10), "call-1", table="traces")
    await edge.run()

    [fact] = await edge.facts()
    assert (fact.metrics.requests, fact.metrics.ok) == (1, 1)
    assert (fact.metrics.total_tokens, fact.metrics.metered_requests) == (100, 1)
    assert fact.metrics.peak_minute_tokens == 100


async def test_calls_another_gateway_served_are_left_to_its_own_source(
    edge: RuntimeHarness,
) -> None:
    # Both gateways can report to one Application Insights resource.
    edge.runtime.serve(at(NOW, 10), "call-managed", gateway="managed")
    edge.runtime.serve(at(NOW, 10), "call-other", gateway="other-edge")
    edge.runtime.refuse(at(NOW, 10), "call-wrong", "wrong-runtime", gateway="managed")
    # So can another service's gateway, with the same name and the same API.
    edge.runtime.serve(at(NOW, 10), "call-elsewhere", service="gateway-elsewhere")
    await edge.run()

    assert await edge.facts() == []
    assert await edge.entries("total") == {}


async def test_a_lost_outcome_still_counts_and_is_not_a_failure(edge: RuntimeHarness) -> None:
    edge.runtime.serve(at(NOW, 10), "call-1")
    edge.runtime.serve(at(NOW, 10), "call-2", status=None)
    await edge.run()

    total = (await edge.entries("total"))[""]
    assert (total.requests, total.ok, total.unknown_outcomes, total.errors) == (2, 1, 1, 0)
    headline = kpis(total, Activity())
    assert (headline.success_rate, headline.error_rate) == (1.0, 0.0)
    assert (headline.average_latency_ms, headline.average_backend_ms) == (900.0, 850.0)


async def test_lost_tokens_leave_the_call_unmetered(edge: RuntimeHarness) -> None:
    edge.runtime.serve(at(NOW, 10), "call-1")
    edge.runtime.serve(at(NOW, 11), "call-2", prompt=None)
    await edge.run()

    [fact] = await edge.facts()
    assert (fact.metrics.requests, fact.metrics.metered_requests) == (2, 1)
    assert fact.metrics.total_tokens == 100


async def test_outcomes_are_told_apart(edge: RuntimeHarness) -> None:
    for number, (status, source) in enumerate(
        [(429, "llm-token-limit"), (403, "llm-token-limit"), (400, ""), (502, "")]
    ):
        edge.runtime.serve(
            at(NOW, 10), f"call-{number}", status=status, error_source=source, prompt=None
        )
    edge.runtime.refuse(at(NOW, 10), "call-denied", "no-grant", caller="mallory-oid")
    await edge.run()

    total = (await edge.entries("total"))[""]
    assert (total.throttled, total.quota) == (1, 1)
    assert (total.client_errors, total.server_errors, total.denied) == (1, 1, 1)
    assert list(await edge.entries("denial")) == ["no-grant|mallory-oid||edge-chat"]


async def test_a_call_across_midnight_counts_on_one_day_and_keeps_its_tokens(
    edge: RuntimeHarness,
) -> None:
    started = at(NOW, 0) - timedelta(seconds=30)
    edge.runtime.serve(started, "call-1", runs_for=timedelta(minutes=1))
    await edge.run()

    facts = {fact.day: fact.metrics for fact in await edge.facts()}
    assert sum(metrics.requests for metrics in facts.values()) == 1
    assert facts["2026-03-17"].ok == 1
    # The metric is timed when the call ends, so its tokens fall on the next day.
    assert (facts[DAY].requests, facts[DAY].total_tokens) == (0, 100)


async def test_a_failing_source_leaves_the_managed_gateway_alone(edge: RuntimeHarness) -> None:
    edge.base.logs.calls = [_managed_call()]
    edge.runtime.serve(at(NOW, 10), "call-1")
    edge.runtime.failure = LogQueryAccessError("MOSAIC can't read this resource")
    await edge.run()

    [gateway] = await edge.base.rollups.list_rollup_states(TENANT)
    [runtime] = await edge.base.rollups.list_runtime_rollup_states(TENANT)
    assert gateway.last_error is None and gateway.last_success_at is not None
    assert runtime.runtime_id == RUNTIME and runtime.last_success_at is None
    assert runtime.last_error is not None
    assert "Monitoring Reader on the Application Insights resource" in runtime.last_error
    assert await edge.base.total_requests(DAY) == 1


async def test_a_day_is_never_half_read(edge: RuntimeHarness) -> None:
    edge.runtime.serve(at(NOW, 10), "call-1")
    await edge.run()
    edge.runtime.serve(at(NOW, 11), "call-2")
    edge.runtime.failure = LogQueryAccessError("Tokens can't be read")
    edge.runtime.failing = "tokens"
    await edge.run(1)

    [fact] = await edge.facts()
    assert (fact.metrics.requests, fact.metrics.total_tokens) == (1, 100)


async def test_an_older_day_is_never_lowered_by_either_source(edge: RuntimeHarness) -> None:
    day = NOW - timedelta(days=2)
    edge.runtime.serve(at(day, 10), "call-1")
    await edge.run()
    edge.runtime.traces.clear()
    edge.runtime.metrics.clear()
    await edge.base.rollups.update_rollup_state(
        TENANT,
        GATEWAY,
        lambda state: UsageRollupService._with_backfill(state, TODAY, 3),
        RUNTIME,
    )
    await edge.run()
    assert (await edge.entries("total", day.date().isoformat()))[""].requests == 1


async def test_a_busier_managed_gateway_doesnt_hold_back_an_older_day(
    edge: RuntimeHarness,
) -> None:
    day = NOW - timedelta(days=2)
    managed = [_managed_call() for _ in range(5)]
    for call in managed:
        call.time = at(day, 9)
    edge.base.logs.calls = managed
    await edge.run()
    # The source's calls arrive once the managed gateway's day is already counted.
    edge.runtime.serve(at(day, 10), "call-1")
    await edge.base.rollups.update_rollup_state(
        TENANT,
        GATEWAY,
        lambda state: UsageRollupService._with_backfill(state, TODAY, 3),
        RUNTIME,
    )
    await edge.run()
    assert (await edge.entries("total", day.date().isoformat()))[""].requests == 1
    assert await edge.base.total_requests(day.date().isoformat()) == 6


async def test_sources_that_cant_be_listed_stop_no_managed_rollup(edge: RuntimeHarness) -> None:
    edge.base.logs.calls = [_managed_call()]
    edge.source_failure = RuntimeError("store unavailable")
    [state] = await edge.run()
    assert state.runtime_id is None and state.last_error is None


async def test_no_source_reads_nothing_and_keeps_what_was_counted(edge: RuntimeHarness) -> None:
    edge.runtime.serve(at(NOW, 10), "call-1")
    await edge.run()
    edge.sources = []
    edge.runtime.queries.clear()
    await edge.run()
    assert edge.runtime.queries == []
    assert len(await edge.facts()) == 1


async def test_only_the_runtimes_own_apis_are_read_from_it(edge: RuntimeHarness) -> None:
    published = await published_apis(edge.base.gateways, TENANT)
    assert [api.api_name for api in published.managed[GATEWAY]] == ["chat"]
    [local] = published.self_hosted[RUNTIME]
    assert (local.api_name, local.deployment_key) == ("edge-chat", "endpoint-chat/chat-edge")
    assert published.self_hosted_by_gateway() == {(GATEWAY, "edge-chat"): local}
    await edge.run(1)
    assert {resource for _, resource in edge.runtime.queries} == {INSIGHTS}
    assert {resource for _, resource in edge.base.logs.queries} == {RESOURCE_ID}


def test_managed_ids_and_hashes_stay_as_they_were() -> None:
    fact = usage_fact_id(TENANT, DAY, GATEWAY, "trace", "k", None)
    assert fact == usage_fact_id(TENANT, DAY, GATEWAY, "trace", "k", None, None)
    assert fact != usage_fact_id(TENANT, DAY, GATEWAY, "trace", "k", None, RUNTIME)
    summary = usage_summary_id(TENANT, "day", DAY, GATEWAY, "total", 0)
    assert summary != usage_summary_id(TENANT, "day", DAY, GATEWAY, "total", 0, RUNTIME)
    assert usage_rollup_state_id(TENANT, GATEWAY) != usage_rollup_state_id(TENANT, GATEWAY, RUNTIME)
    assert day_bucket(DAY) == f"day:{DAY}"
    dumped = UsageMetrics(requests=1).model_dump(mode="json")
    assert "unknown_outcomes" not in dumped
    assert content_hash(dumped) == content_hash(UsageMetrics(requests=1).model_dump(mode="json"))


@pytest.mark.parametrize(
    "name",
    [
        "",
        "plant-edge",
        "/plant-edge",
        "service/",
        "service/managed",
        "service/Managed",
        'service/edge"',
        "service/edge;drop",
        'ser"vice/edge',
        "service/edge/more",
        "service/" + "a" * 81,
    ],
)
def test_gateway_names_are_validated_before_reaching_kql(name: str) -> None:
    for build in (
        runtime_calls_query,
        runtime_denials_query,
        runtime_peaks_query,
        runtime_tokens_query,
    ):
        with pytest.raises(ValidationError):
            build(WINDOW, ["edge-chat"], name)
    with pytest.raises(ValidationError):
        runtime_probe_query(name)


def test_runtime_queries_keep_to_one_gateway_and_never_scale_for_sampling() -> None:
    calls = runtime_calls_query(WINDOW, ["Edge-Chat"], served_by("Gateway_1", "Plant-Edge"))
    assert 'let runtimeName = "gateway_1/plant-edge";' in calls
    assert "servedBy == runtimeName and api in (mosaicApis)" in calls
    assert "by call, api" in calls
    assert "ItemCount" not in calls and "itemCount" not in calls
    tokens = runtime_tokens_query(WINDOW, ["edge-chat"], "gateway_1/plant-edge")
    assert "amount = max(amount)" in tokens
    for query in (calls, tokens):
        assert "ApiManagementGatewayLogs" not in query
        assert query.count("(") == query.count(")")
    # The managed gateway's queries read none of the runtime's tables.
    assert "AppTraces" not in calls_query(WINDOW, ["chat"])


def test_no_query_names_a_column_with_a_word_azure_refuses() -> None:
    # Azure Monitor answered 400 to each of these as a column name. "kind" once stopped every
    # self-hosted call from being counted.
    refused = {
        "and", "as", "asc", "between", "by", "contains", "date", "desc", "find", "first", "has",
        "in", "invoke", "kind", "last", "materialize", "of", "or", "print", "project", "sample",
        "search", "set", "time", "title", "to", "union", "where",
    }
    runtime = served_by("gateway_1", "plant-edge")
    queries = [
        build(WINDOW, ["edge-chat"], runtime)
        for build in (
            runtime_calls_query, runtime_denials_query, runtime_tokens_query, runtime_peaks_query,
        )
    ]
    queries += [runtime_probe_query(runtime), calls_query(WINDOW, ["chat"])]
    for query in queries:
        named = set(re.findall(r"\b([A-Za-z_]\w*) = ", re.sub(r'"[^"]*"', '""', query)))
        assert named and not named & refused


async def test_a_new_source_never_lowers_a_day_already_counted(edge: RuntimeHarness) -> None:
    for number in range(3):
        edge.runtime.serve(at(NOW, 10, number), f"call-{number}")
    await edge.run()
    # Another resource, chosen today, which has only the newest call.
    edge.sources = [replace(SOURCE, set_at=NOW)]
    edge.runtime.traces.clear()
    edge.runtime.metrics.clear()
    edge.runtime.serve(at(NOW, 11), "call-new")
    await edge.run()
    assert (await edge.entries("total"))[""].requests == 3
    # A day after the choice is that resource's alone, and is read again as usual.
    assert not edge.sources[0].may_hold_more(TODAY + timedelta(days=1))


@pytest.mark.parametrize("calls_were_lost", [False, True])
async def test_a_new_source_never_lowers_tokens_already_counted(
    edge: RuntimeHarness, calls_were_lost: bool
) -> None:
    for number in range(2):
        edge.runtime.serve(at(NOW, 10, number), f"call-{number}")
    if calls_were_lost:
        # Only the token metric arrived, so the day has tokens and no calls.
        edge.runtime.traces.clear()
    await edge.run()
    held = (await edge.entries("total"))[""]
    assert (held.requests, held.total_tokens) == (0 if calls_were_lost else 2, 200)

    # The new resource has as many calls, but the tokens of only one of them.
    edge.sources = [replace(SOURCE, set_at=NOW)]
    del edge.runtime.metrics[3:]
    await edge.run()
    assert (await edge.entries("total"))[""].total_tokens == 200
    assert (await edge.entries("total", "2026-03-01", period="month"))[""].total_tokens == 200


async def test_a_new_source_never_moves_one_grants_calls_to_another(edge: RuntimeHarness) -> None:
    edge.runtime.serve(at(NOW, 10), "call-old")
    await edge.run()
    edge.sources = [replace(SOURCE, set_at=NOW)]
    edge.runtime.traces.clear()
    edge.runtime.metrics.clear()
    # As many calls and tokens in all, but another grant's.
    edge.runtime.serve(at(NOW, 11), "call-new", grant="k-other")
    await edge.run()
    assert set(await edge.entries("grant")) == {"trace:k-edge"}

    # Once it has everything the last one had, it takes over.
    edge.runtime.serve(at(NOW, 10), "call-old")
    await edge.run()
    assert set(await edge.entries("grant")) == {"trace:k-edge", "trace:k-other"}


async def test_the_model_breakdown_counts_calls_with_or_without_tokens(
    edge: RuntimeHarness,
) -> None:
    edge.runtime.serve(at(NOW, 10), "call-1")
    edge.runtime.serve(at(NOW, 11), "call-2", prompt=None)
    await edge.run()
    model = (await edge.entries("model"))["|edge-chat"]
    assert (model.requests, model.metered_requests, model.total_tokens) == (2, 1, 100)

    # Even when no tokens arrive at all.
    edge.runtime.metrics.clear()
    edge.base.now += timedelta(days=1)
    edge.runtime.serve(at(edge.base.now, 10), "call-3", prompt=None)
    await edge.run()
    day = (TODAY + timedelta(days=1)).isoformat()
    model = (await edge.entries("model", day))["|edge-chat"]
    assert (model.requests, model.total_tokens) == (1, 0)


@pytest.mark.parametrize(("kind", "counted"), [("model", True), ("mcp", False)])
def test_only_a_model_apis_calls_reach_the_model_breakdown(
    kind: Literal["model", "mcp"], counted: bool
) -> None:
    api = RolledUpApi(
        api_name="edge", resource_id="edge", kind=kind, display_name="Edge", first_seen_at=NOW
    )
    fold = DayFold(LinkResolver(GATEWAY, {}), [api], self_hosted=True)
    fold.add_calls([{"hour": 9, "v": "1", "g": "k-edge", "api": "edge", "requests": 2}])
    assert fold.entries["total"][""].metrics.requests == 2
    assert ("model" in fold.entries) is counted


async def test_a_new_sources_calls_arent_counted_until_the_job_has_read_it(
    edge: RuntimeHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def counted(chosen_at: datetime) -> bool:
        return await calls_counted(edge.base.rollups, running=True)(SelfHostedGateway(
            id=RUNTIME, tenant_id=TENANT, parent_gateway_id=GATEWAY, parent_resource_id=RESOURCE_ID,
            gateway_name="plant-edge", ingress_origin="https://plant.edge.example.test",
            image_version="2.13.2",
            usage_source=SelfHostedUsageSource(resource_id=INSIGHTS, set_at=chosen_at),
        ))

    await edge.run(1)
    assert await counted(NOW - timedelta(hours=1))
    assert not await counted(NOW + timedelta(minutes=5)), "it only read the resource before this"

    # This reading starts before the choice and ends after it.
    edge.base.now = NOW + timedelta(minutes=10)
    read = edge.runtime.query

    async def slowly(*args: Any, **kwargs: Any) -> list[Row]:
        edge.base.now += timedelta(minutes=1)
        return await read(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(edge.runtime, "query", slowly)
        await edge.run(1)
    chosen_at = NOW + timedelta(minutes=10, seconds=30)
    assert edge.base.now > chosen_at and not await counted(chosen_at)
    await edge.run(1)
    assert await counted(chosen_at)


async def test_a_gateway_that_lost_its_source_is_marked_stopped(edge: RuntimeHarness) -> None:
    edge.runtime.serve(at(NOW, 10), "call-1")
    await edge.run()
    sources, edge.sources = edge.sources, []
    await edge.run(1)
    state = await edge.base.rollups.get_rollup_state(TENANT, GATEWAY, RUNTIME)
    assert state is not None and state.stopped_at == NOW
    assert (await edge.entries("total"))[""].requests == 1

    edge.sources = sources
    await edge.run(1)
    state = await edge.base.rollups.get_rollup_state(TENANT, GATEWAY, RUNTIME)
    assert state is not None and state.stopped_at is None


async def test_a_run_still_going_when_counting_stops_leaves_it_stopped(
    edge: RuntimeHarness,
) -> None:
    await edge.run()
    before = await edge.base.rollups.get_rollup_state(TENANT, GATEWAY, RUNTIME)
    assert before is not None
    current = before.model_copy(update={"stopped_at": NOW})
    assert merge_run(current, before=before, run=before).stopped_at == NOW
