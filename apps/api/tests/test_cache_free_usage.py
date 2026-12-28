"""Counting the standalone Bedrock calls that couldn't use prompt caching, from log to rollup.

``loganalytics_double`` stands in for Log Analytics. It reads the rule from the query itself, so a
query that stops asking, or asks something looser, finds none of these calls.
"""

from collections.abc import Iterator
from datetime import timedelta

import pytest
from loganalytics_double import GatewayCall, _finds_cache_free
from mosaic_api.integrations.loganalytics.kql import calls_query
from mosaic_api.services.directory import Actor
from mosaic_api.usage_telemetry import (
    UsageFact,
    UsageMetrics,
    UsageSummary,
    combine,
    iso_day,
)
from test_loganalytics import WINDOW
from test_usage_on_behalf import TEN, _facts, _mcp_call, _model_call, _seed
from test_usage_rollup import (
    ALICE,
    GATEWAY,
    NOW,
    TENANT,
    TODAY,
    RollupHarness,
    _call,
    build_harness,
)

DAY = iso_day(TODAY)
FIELDS = ("cache_free_requests", "cache_free_prompt_tokens", "cache_free_completion_tokens")


@pytest.fixture
def harness() -> Iterator[RollupHarness]:
    yield build_harness()


def _traced(prompt_cache: str, **options: object) -> GatewayCall:
    call = _call(**options)  # type: ignore[arg-type]
    call.prompt_cache = prompt_cache
    return call


def _known(metrics: UsageMetrics) -> tuple[int, ...]:
    return tuple(getattr(metrics, name) for name in FIELDS)


def test_the_query_counts_only_a_call_known_to_have_used_no_cache() -> None:
    query = calls_query(WINDOW, ["chat"])

    assert _finds_cache_free(query)
    # Grouping by it would split every row in two, so it's only counted.
    assert "cacheFree" not in query.split("lastSeen = max(TimeGenerated)")[1]
    assert not _finds_cache_free(query.replace('== "0"', '!= "1"'))


async def test_only_positive_evidence_counts(harness: RollupHarness) -> None:
    await harness.seed()
    harness.logs.calls = [
        _traced("0", prompt_tokens=100, completion_tokens=20),
        # Streamed calls are logged the same way.
        _traced("0", prompt_tokens=7, completion_tokens=3, minute=1),
        _traced("1", prompt_tokens=1000, completion_tokens=200),
        # Before the gateway recorded it.
        _traced("", prompt_tokens=1000, completion_tokens=200),
        # The log has no counts yet, has only one of them, or has an empty one.
        _traced("0", prompt_tokens=None, completion_tokens=None),
        _traced("0", prompt_tokens=1000, completion_tokens=None),
        _traced("0", prompt_tokens=0, completion_tokens=5),
        # AWS refused it, so it used nothing.
        _traced("0", prompt_tokens=1000, completion_tokens=5, response_code=500, backend_code=500),
    ]
    odd = _traced("0", prompt_tokens=1000, completion_tokens=200)
    odd.version = "2"
    harness.logs.calls.append(odd)

    await harness.run_until_done()

    [api] = (await harness.entries("api", DAY)).values()
    assert _known(api) == (2, 107, 23)
    # They're part of the ordinary figures, not beside them.
    assert api.requests == 9
    assert (api.prompt_tokens, api.completion_tokens) == (4107, 628)


async def test_the_evidence_is_kept_with_who_called_and_what_they_called(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [
        _traced("0", prompt_tokens=100, completion_tokens=20),
        _traced("1", prompt_tokens=100, completion_tokens=20, grant="k-bob", member="bob-oid"),
    ]

    await harness.run_until_done()

    facts = {fact.link_key: fact for fact in await harness.rollups.list_facts(
        TENANT, start_day=DAY, end_day=DAY
    )}
    assert facts["k-alice"].caller_object_id == ALICE
    assert _known(facts["k-alice"].metrics) == (1, 100, 20)
    assert [_known(part.metrics) for part in facts["k-alice"].breakdown] == [(1, 100, 20)]
    assert _known(facts["k-bob"].metrics) == (0, 0, 0)
    for dimension in ("total", "api", "deployment", "model"):
        [entry] = (await harness.entries(dimension, DAY)).values()
        assert _known(entry) == (1, 100, 20), dimension
    month = await harness.entries("api", iso_day(TODAY.replace(day=1)), period="month")
    assert [_known(entry) for entry in month.values()] == [(1, 100, 20)]


async def test_a_call_made_for_a_person_keeps_it(harness: RollupHarness) -> None:
    await _seed(harness)
    plain, cached = _model_call(), _model_call(at=TEN + timedelta(seconds=45))
    plain.prompt_cache, cached.prompt_cache = "0", "1"
    harness.logs.calls = [_mcp_call(), plain, cached]

    await harness.run_until_done()

    [share] = (await _facts(harness))["k-app"].on_behalf
    assert (share.object_id, share.metrics.requests) == (ALICE, 2)
    assert _known(share.metrics) == (1, 100, 50)


async def test_late_counts_make_a_call_known_and_reading_twice_changes_nothing(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    call = _traced("0", prompt_tokens=None, completion_tokens=None)
    harness.logs.calls = [call]
    await harness.run_until_done()
    [api] = (await harness.entries("api", DAY)).values()
    assert (api.requests, _known(api)) == (1, (0, 0, 0))

    # The LLM log's row arrives.
    call.prompt_tokens, call.completion_tokens = 100, 20
    await harness.service.run_cycle()
    [api] = (await harness.entries("api", DAY)).values()
    assert (api.requests, _known(api)) == (1, (1, 100, 20))

    def stored() -> dict[str, str]:
        return {
            item.id: item.content_hash
            for item in (*harness.rollups._facts.values(), *harness.rollups._summaries.values())
        }

    held = stored()
    await harness.service.run_cycle()
    assert stored() == held


async def test_reading_an_old_day_again_without_its_token_logs_keeps_the_figures(
    harness: RollupHarness,
) -> None:
    """The workspace can delete the LLM log's rows and still have the calls."""

    await harness.seed()
    old = TODAY - timedelta(days=3)
    call = _traced("0", prompt_tokens=100, completion_tokens=20, age=3)
    harness.logs.calls = [call]
    await harness.run_until_done()

    call.prompt_tokens = call.completion_tokens = None
    await harness.service.request_backfill(Actor(object_id=ALICE, tenant_id=TENANT), GATEWAY, 5)
    await harness.run_until_done()

    for bucket, period in ((old, "day"), (old.replace(day=1), "month")):
        [api] = (await harness.entries("api", iso_day(bucket), period=period)).values()
        assert (api.requests, api.prompt_tokens, api.completion_tokens) == (1, 100, 20), period
        assert _known(api) == (1, 100, 20), period


def test_earlier_figures_load_add_up_and_hash_as_they_did() -> None:
    # As a document written before these figures existed.
    before = {
        "requests": 3, "promptTokens": 30, "completionTokens": 6, "totalTokens": 36,
        "meteredRequests": 3, "ok": 3,
    }
    old = UsageMetrics.model_validate(before)
    dumped = old.model_dump(mode="json")
    # Zeros aren't stored, so a figure stored before is still taken for unchanged, and isn't
    # written again.
    assert not [name for name in dumped if name.casefold().startswith("cachefree")]

    new = UsageMetrics(
        requests=1, prompt_tokens=10, completion_tokens=2, total_tokens=12,
        cache_free_requests=1, cache_free_prompt_tokens=10, cache_free_completion_tokens=2,
    )
    assert [name for name in new.model_dump(mode="json") if name.startswith("cacheFree")] == [
        "cacheFreeRequests", "cacheFreePromptTokens", "cacheFreeCompletionTokens",
    ]
    total = combine([old, new])
    assert (total.requests, total.prompt_tokens, _known(total)) == (4, 40, (1, 10, 2))
    assert UsageMetrics.model_validate(new.model_dump(mode="json", by_alias=True)) == new


@pytest.mark.parametrize("model", [UsageFact, UsageSummary])
def test_an_earlier_document_still_loads(model: type[UsageFact] | type[UsageSummary]) -> None:
    metrics = {"requests": 1, "promptTokens": 10, "completionTokens": 2, "totalTokens": 12}
    shared = {
        "id": "old", "tenantId": TENANT, "gatewayId": GATEWAY, "bucket": f"day:{DAY}",
        "createdAt": NOW.isoformat(), "updatedAt": NOW.isoformat(),
    }
    document = shared | (
        {
            "day": DAY, "link": "trace", "linkKey": "k-alice", "metrics": metrics,
        }
        if model is UsageFact
        else {
            "period": "day", "periodStart": DAY, "dimension": "api",
            "entries": [{"key": "chat", "metrics": metrics}],
        }
    )
    loaded = model.model_validate(document)
    held = loaded.metrics if isinstance(loaded, UsageFact) else loaded.entries[0].metrics
    assert (held.requests, _known(held)) == (1, (0, 0, 0))
