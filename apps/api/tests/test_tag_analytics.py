"""Usage and cost by tag: the rollup, the report, the filter, the exports and the chargeback.

Built on ``test_cost``'s estate, with Research paying for Bob's grant and the Analysts group's, as
in ``test_cost_center_analytics``. The gateway started recording ``department`` on 14 March.
"""

from __future__ import annotations

import csv
import io
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from loganalytics_double import GatewayCall
from mosaic_api.integrations.loganalytics import calls_query, runtime_calls_query
from mosaic_api.integrations.loganalytics.kql import QueryWindow
from mosaic_api.services.analytics.export import COLUMNS
from mosaic_api.services.analytics.tags import beyond
from mosaic_api.services.usage_rollup import DayFold, LinkResolver, bounded_tags, fold_month
from mosaic_api.tags import TagRules, TagSettings, tag_settings_id
from mosaic_api.usage_telemetry import (
    TAG_VALUES_KEPT,
    MemberUsage,
    UsageMetrics,
    UsageSummary,
    UsageSummaryEntry,
)
from test_budgets import Budgets, budgets
from test_cost import (
    ALICE,
    BOB,
    GATEWAY,
    TENANT,
    Harness,
    _audit,
    _call,
    _roll_up,
    harness,
    settings,
)
from test_cost_center_analytics import RESEARCH, _charge_research
from test_runtime_usage_reports import RUNTIME, Edge, _two_calls

__all__ = ["budgets", "harness", "settings"]

DEPARTMENT = {"key": "department", "label": "Department", "source": "claim",
              "claim": "department", "everywhere": True}
PROGRAM = {"key": "program", "label": "Program", "source": "static", "uses": [
    {"cost_center_id": RESEARCH, "value": "apollo"},
    # Bob's model has a value too, but his cost center pays, so its value counts.
    {"resource": {"kind": "modelApi", "id": "model-api-reserved"}, "value": "helios"},
    {"resource": {"kind": "mcpServer", "id": "mcp-tickets"}, "value": "service-desk"},
]}


async def _define(harness: Harness, *tags: dict[str, Any], **rules: Any) -> None:
    repository = harness.state.cost_center_repository
    current = await repository.get_tag_settings(TENANT)
    saved = TagRules.model_validate({"definitions": list(tags), **rules})
    settings = current or TagSettings(id=tag_settings_id(TENANT), tenant_id=TENANT)
    await repository.save_tag_settings(
        settings.model_copy(update={name: getattr(saved, name) for name in TagRules.model_fields}),
        _audit("tagSettings"),
    )


async def _tagged(harness: Harness, *more: GatewayCall) -> None:
    await _charge_research(harness)
    await _define(harness, DEPARTMENT, PROGRAM)
    recorded = {"k-alice": "finance", "k-bob": "sales", "k-analysts": "finance",
                "k-alice-tickets": "finance"}
    for call in harness.logs.calls:
        if call.time.day >= 14 and call.grant in recorded:
            call.tags = f"department:{recorded[call.grant]}"
    harness.logs.calls.extend(more)
    # A cycle reads only today and yesterday again, so read every day as a new gateway is read.
    await harness.state.usage_rollup_repository.update_rollup_state(
        TENANT,
        GATEWAY,
        lambda state: state.model_copy(update={"last_run_at": None, "backfill_from": None}),
    )
    await _roll_up(harness)


def _rows(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["label"]: row for row in report["rows"]}


# -- the report ----------------------------------------------------------------------------------


async def test_a_token_tag_splits_what_was_recorded_and_says_what_was_not(
    harness: Harness,
) -> None:
    await _tagged(harness)
    report = harness.get("/api/v1/analytics/tags", range="30d", splitBy="department")
    assert [item["key"] for item in report["tags"]] == ["department", "program"]
    assert report["tag"] == {"key": "department", "label": "Department", "source": "claim"}
    rows = _rows(report)
    # Alice's five chats since the 14th and two ticket calls, and Carol's call through Analysts.
    assert (rows["finance"]["requests"], rows["finance"]["kind"]) == (8, "value")
    assert rows["sales"]["requests"] == 3
    # Alice's five chats before it, and the bot's two calls with a key.
    assert (rows["Not recorded"]["requests"], rows["Not recorded"]["key"]) == (7, "")
    assert report["rows"][-1]["kind"] == "notRecorded"
    assert report["linkedRequests"] == 18
    assert report["recordedShare"] == pytest.approx(11 / 18, abs=1e-4)
    # Nothing is counted twice or lost: the rows add up to what the consumers' report prices.
    consumers = harness.get("/api/v1/analytics/consumers", range="30d")
    assert sum(row["cost"] or 0 for row in report["rows"]) == pytest.approx(
        consumers["cost"]["total"]
    )
    assert report["cost"]["total"] == pytest.approx(consumers["cost"]["total"])
    assert sum(row["totalTokens"] for row in report["rows"]) == consumers["linkedTokens"]
    assert sum(row["costShare"] or 0 for row in report["rows"]) == pytest.approx(1, abs=1e-3)
    centers = {row["code"]: row["requests"] for row in rows["finance"]["costCenters"]}
    assert centers == {"general": 7, "RES": 1}
    assert any("couldn't link to a grant carry no tags" in note for note in report["notes"])
    assert report["bestEffort"] is False


def _at(hour: int, minute: int, grant: str, member: str, tags: str = "") -> GatewayCall:
    api = "chat" if grant == "k-alice" else "reserved"
    return replace(_call(18, api, 1_000, 100, grant=grant, member=member, tags=tags),
                   time=datetime(2026, 3, 18, hour, minute, tzinfo=UTC))


# The bot's calls with a key, the last known to record nothing, were at 10:00 that day.
@pytest.mark.parametrize(
    ("more", "row", "by_center"),
    [
        pytest.param([], "10:00", {"general": "10:00"}, id="every-time-is-known"),
        pytest.param(
            # Alice's last call has a department. An earlier one has none, at a time nobody kept.
            [_at(10, 30, "k-alice", ALICE), _at(11, 0, "k-alice", ALICE, "department:finance")],
            "", {"general": ""}, id="unknown-and-maybe-later",
        ),
        pytest.param(
            [_at(9, 30, "k-alice", ALICE)], "10:00", {"general": "10:00"},
            id="unknown-but-not-later",
        ),
        pytest.param(
            [_at(9, 30, "k-bob", BOB)], "10:00", {"general": "10:00", "RES": ""},
            id="unknown-for-one-cost-center",
        ),
    ],
)
async def test_calls_without_a_value_say_when_the_last_was_only_if_it_is_known(
    harness: Harness, more: list[GatewayCall], row: str, by_center: dict[str, str]
) -> None:
    """Someone waiting for untagged calls to stop would read any other time as proof either way."""

    def when(clock: str, ending: str) -> str:
        return f"2026-03-18T{clock}:00{ending}" if clock else ""

    await _tagged(harness, *more)
    report = harness.get("/api/v1/analytics/tags", range="30d", splitBy="department")
    left = _rows(report)["Not recorded"]
    assert (left["lastSeen"] or "") == when(row, "Z")
    assert {part["code"]: part["lastSeen"] or "" for part in left["costCenters"]} == {
        code: when(clock, "Z") for code, clock in by_center.items()
    }
    # A value's own last call is always known.
    assert all(item["lastSeen"] for item in report["rows"] if item["key"])
    (exported,) = [item for item in _export(harness, "tags", splitBy="department")
                   if item["Kind of value"] == "notRecorded"]
    assert exported["Last seen (UTC)"] == when(row, "+00:00")
    assert {
        item["Cost center"]: item["Last seen (UTC)"]
        for item in _export(harness, "tagCostCenters", splitBy="department")
        if item["Kind of value"] == "notRecorded"
    } == {code: when(clock, "+00:00") for code, clock in by_center.items()}


async def test_a_tag_set_by_hand_covers_past_calls_and_the_cost_center_wins(
    harness: Harness,
) -> None:
    await _tagged(harness)
    report = harness.get("/api/v1/analytics/tags", range="30d", splitBy="program")
    rows = {row["label"]: (row["requests"], row["kind"]) for row in report["rows"]}
    assert rows == {
        "apollo": (4, "value"), "service-desk": (2, "value"), "Not set": (12, "notSet")
    }
    # Changing the value moves every past call with it.
    changed = {**PROGRAM, "uses": [{"cost_center_id": RESEARCH, "value": "gemini"}]}
    await _define(harness, DEPARTMENT, changed)
    after = _rows(harness.get("/api/v1/analytics/tags", range="30d", splitBy="program"))
    assert after["gemini"]["requests"] == 4 and "apollo" not in after


async def test_the_report_opens_on_the_first_tag_and_is_empty_without_any(
    harness: Harness,
) -> None:
    await _charge_research(harness)
    empty = harness.get("/api/v1/analytics/tags", range="30d")
    assert (empty["tags"], empty["tag"], empty["rows"]) == ([], None, [])
    await _define(harness, PROGRAM, DEPARTMENT)
    assert harness.get("/api/v1/analytics/tags", range="30d")["tag"]["key"] == "program"
    for params, status in (
        ({"splitBy": "gone"}, 404),
        ({"tag": "gone:x"}, 404),
        ({"tag": "department"}, 422),
        ({"tag": "department:Not Clean"}, 422),
        ({"splitBy": "Not Clean"}, 422),
    ):
        response = harness.client.get("/api/v1/analytics/tags", params=params)
        assert response.status_code == status, params
    harness.sign_in(ALICE, ["User"])
    assert harness.client.get("/api/v1/analytics/tags").status_code == 403


# -- the filter ----------------------------------------------------------------------------------


@pytest.mark.parametrize("view", ["overview", "consumers", "models", "cost", "reliability",
                                  "limits", "hygiene", "unattributed", "tags"])
async def test_a_hand_set_tag_filters_as_its_cost_center_does(harness: Harness, view: str) -> None:
    await _tagged(harness)
    await _define(
        harness, {**PROGRAM, "uses": [{"cost_center_id": RESEARCH, "value": "apollo"}]}
    )

    def figures(**filters: str) -> dict[str, Any]:
        report = harness.get(f"/api/v1/analytics/{view}", range="30d", **filters)
        # Only the note naming the filter differs.
        return {key: value for key, value in report.items() if key != "notes"}

    assert figures(tag="program:apollo") == figures(costCenterId=RESEARCH)


async def test_a_token_tag_filters_by_what_each_call_recorded(harness: Harness) -> None:
    await _tagged(harness)
    tagged = _rows(harness.get("/api/v1/analytics/tags", range="30d", splitBy="department"))
    overview = harness.get("/api/v1/analytics/overview", range="30d", tag="department:finance")
    assert overview["kpis"]["requests"] == 8
    assert overview["kpis"]["cost"] == pytest.approx(tagged["finance"]["cost"])
    assert any("only calls that recorded that value" in note for note in overview["notes"])
    consumers = harness.get("/api/v1/analytics/consumers", range="30d", tag="department:finance")
    # Alice holds her own grant. Carol called through a group, and MOSAIC doesn't keep who she is.
    assert [row["label"] for row in consumers["people"]] == ["Alice"]
    assert consumers["unidentifiedRequests"] == 1
    # Bob's grant recorded another department, so it isn't listed with no calls.
    assert all(row["requests"] > 0 for row in consumers["grants"])
    cost = harness.get("/api/v1/analytics/cost", range="30d", tag="department:sales")
    assert cost["cost"]["total"] == pytest.approx(tagged["sales"]["cost"])
    both = harness.get("/api/v1/analytics/overview", range="30d", tag="department:finance",
                       costCenterId=RESEARCH)
    assert both["kpis"]["requests"] == 1
    none = harness.get("/api/v1/analytics/overview", range="30d", tag="department:nobody")
    assert none["kpis"]["requests"] == 0


async def test_a_token_tag_filter_says_a_peak_is_unknown_rather_than_zero(
    harness: Harness,
) -> None:
    """MOSAIC keeps the busiest minute of a grant and of a deployment, not of a tag's value."""

    peaks = ("peakMinuteTokens", "peakMinuteRequests")
    columns = ("Peak tokens a minute", "Peak requests a minute")
    await _tagged(harness)
    for view, rows, export in (("consumers", "grants", "grants"),
                               ("models", "deployments", "deployments")):
        for tag, known in (("program:apollo", True), ("department:finance", False)):
            used = [row for row in harness.get(f"/api/v1/analytics/{view}", range="30d",
                                               tag=tag)[rows] if row["totalTokens"]]
            exported = [row for row in _export(harness, export, tag=tag)
                        if row["Total tokens"] != "0"]
            assert used and len(exported) == len(used)
            for row in used:
                assert [bool(row[name]) for name in peaks] == [known, known]
                assert known or [row[name] for name in peaks] == [None, None]
                assert known or row.get("utilization") is None
            for line in exported:
                assert known or [line[name] for name in columns] == ["", ""]
                assert known or line.get("Peak utilization", "") == ""


@pytest.mark.parametrize("view", ["limits", "hygiene", "tags"])
async def test_a_report_a_token_tag_cannot_narrow_says_it_did_not(
    harness: Harness, view: str
) -> None:
    """A grant isn't within its limit, or unused, for one department. It is or it isn't."""

    await _tagged(harness)
    plain = harness.get(f"/api/v1/analytics/{view}", range="30d")
    filtered = harness.get(f"/api/v1/analytics/{view}", range="30d", tag="department:finance")
    assert any("isn't filtered by it" in note for note in filtered["notes"])
    assert {**filtered, "notes": plain["notes"]} == plain


# -- exports and chargeback ----------------------------------------------------------------------


def _export(harness: Harness, view: str, **params: str) -> list[dict[str, str]]:
    response = harness.client.get(
        "/api/v1/analytics/export", params={"view": view, "range": "30d", **params}
    )
    assert response.status_code == 200, response.text
    return list(csv.DictReader(io.StringIO(response.text.lstrip("\ufeff"))))


async def test_exports_hold_each_value_and_its_cost_centers(harness: Harness) -> None:
    await _tagged(harness)
    values = _export(harness, "tags", splitBy="department")
    assert [(row["Tag"], row["Value"], row["Requests"]) for row in values] == [
        ("Department", row["label"], str(row["requests"]))
        for row in harness.get("/api/v1/analytics/tags", range="30d", splitBy="department")["rows"]
    ]
    assert {row["May be missing calls"] for row in values} == {"false"}
    split = _export(harness, "tagCostCenters", splitBy="department")
    finance = {row["Cost center name"]: row["Requests"] for row in split
               if row["Value"] == "finance"}
    assert finance == {"General": "7", "Research": "1"}


@pytest.mark.parametrize("narrowed", [{"costCenterId": RESEARCH}, {"tag": "program:apollo"}])
async def test_a_token_tag_keeps_its_values_when_its_grants_are_filtered(
    harness: Harness, narrowed: dict[str, str]
) -> None:
    """Research pays for Bob's three calls and Carol's one. All four recorded a department."""

    await _tagged(harness)
    everything = _rows(harness.get("/api/v1/analytics/tags", range="30d", splitBy="department"))
    report = harness.get("/api/v1/analytics/tags", range="30d", splitBy="department", **narrowed)
    rows = _rows(report)
    assert {label: row["requests"] for label, row in rows.items()} == {"finance": 1, "sales": 3}
    assert report["recordedShare"] == 1
    assert rows["sales"]["cost"] == pytest.approx(everything["sales"]["cost"])
    exported = _export(harness, "tags", splitBy="department", **narrowed)
    assert {row["Value"]: row["Requests"] for row in exported} == {"finance": "1", "sales": "3"}
    split = _export(harness, "tagCostCenters", splitBy="department", **narrowed)
    assert {(row["Value"], row["Cost center name"], row["Requests"]) for row in split} == {
        ("finance", "Research", "1"), ("sales", "Research", "3")
    }


async def test_the_chargeback_gains_a_column_for_each_tag_set_by_hand(harness: Harness) -> None:
    await _charge_research(harness)
    before = _export(harness, "chargeback")
    await _define(harness, DEPARTMENT, PROGRAM)
    after = _export(harness, "chargeback")
    names = list(after[0])
    assert names[names.index("Cost center name") + 1] == "Tag: Program"
    assert [name for name in names if name != "Tag: Program"] == list(before[0])
    assert {row["Tag: Program"] for row in after if row["Cost center"] == "RES"} == {"apollo"}
    assert {row["Tag: Program"] for row in after if row["Cost center"] != "RES"} == {""}
    # The same rows and the same costs, with one more thing said about each.
    assert [{k: v for k, v in row.items() if k != "Tag: Program"} for row in after] == before


async def test_a_reader_that_goes_by_header_finds_every_tag(harness: Harness) -> None:
    """``csv.DictReader`` keeps only the last of two columns with one name, without saying so."""

    await _charge_research(harness)
    use = {"cost_center_id": RESEARCH}
    values = {"Team": "blue", "Team, west": "green", 'The "A" team': "red", "=Team": "grey"}
    await _define(harness, DEPARTMENT, *(
        {"key": f"t{number}", "label": label, "source": "static", "uses": [{**use, "value": value}]}
        for number, (label, value) in enumerate(values.items())
    ))
    rows = [row for row in _export(harness, "chargeback") if row["Cost center"] == "RES"]
    assert rows
    for row in rows:
        assert {label: row[f"Tag: {label}"] for label in values} == values


@pytest.mark.parametrize("view", list(COLUMNS))
async def test_no_export_has_two_columns_with_one_header(harness: Harness, view: str) -> None:
    await _tagged(harness)
    response = harness.client.get(
        "/api/v1/analytics/export", params={"view": view, "range": "30d"}
    )
    assert response.status_code == 200, response.text
    headers = next(csv.reader(io.StringIO(response.text.lstrip("\ufeff"))))
    assert len(headers) == len(set(headers)) > 0


# -- a self-hosted gateway -------------------------------------------------------------------------


async def _roll_up_tagged(edge: Edge) -> None:
    """Read the self-hosted gateway's calls, each with a department."""

    for row in edge.runtime.traces:
        row.message = row.message.replace(" f=", " t=department:sales f=", 1) if (
            "mosaic-attribution" in row.message
        ) else row.message
    await edge.roll_up()


async def test_a_self_hosted_gateways_tags_say_at_least(budgets: Budgets) -> None:
    edge = Edge(budgets)
    await edge.publish()
    await _define(edge.harness, DEPARTMENT, PROGRAM)
    _two_calls(edge, 17)
    await _roll_up_tagged(edge)
    report = edge.harness.get("/api/v1/analytics/tags", range="30d", splitBy="department")
    rows = _rows(report)
    # Its calls carry the tag. Its tokens come for the grant, so they can't be split by it.
    assert (rows["sales"]["requests"], rows["sales"]["totalTokens"]) == (2, 0)
    assert rows["Not recorded"]["totalTokens"] >= 1_100_000
    assert report["bestEffort"] is True
    assert all(row["bestEffort"] for row in report["rows"])
    assert any("reports tokens for a grant, not for each call" in note for note in report["notes"])
    # A tag set by hand is known from the grant, so only the value it's on is a minimum.
    by_hand = edge.harness.get("/api/v1/analytics/tags", range="30d", splitBy="program")
    marked = {row["label"]: row["bestEffort"] for row in by_hand["rows"]}
    assert marked["apollo"] is True and not any(
        value for name, value in marked.items() if name != "apollo"
    )
    assert _rows(by_hand)["apollo"]["totalTokens"] >= 1_100_000
    filtered = edge.harness.get("/api/v1/analytics/overview", range="30d", tag="department:sales")
    assert filtered["bestEffort"] is True and filtered["kpis"]["requests"] == 2
    assert filtered["kpis"]["totalTokens"] == 0
    assert any("its tokens and cost are left out" in note for note in filtered["notes"])
    by_value = edge.harness.get("/api/v1/analytics/overview", range="30d", tag="program:apollo")
    assert by_value["kpis"]["totalTokens"] >= 1_100_000
    assert not any("its tokens and cost are left out" in note for note in by_value["notes"])
    assert {row["May be missing calls"] for row in _export(edge.harness, "tags")} == {"true"}
    states = await edge.harness.state.usage_rollup_repository.list_runtime_rollup_states(TENANT)
    assert [state.runtime_id for state in states] == [RUNTIME]


async def test_leftover_tokens_of_a_self_hosted_gateway_are_not_an_unrecorded_call(
    budgets: Budgets,
) -> None:
    """Its tokens can't be split, so some are left when every call has a value."""

    edge = Edge(budgets)
    await edge.publish()
    await _define(edge.harness, DEPARTMENT)
    edge.runtime.serve(datetime(2026, 3, 18, 11, tzinfo=UTC), "call-tagged", api="edge-chat",
                       prompt=600_000, completion=60_000)
    await _roll_up_tagged(edge)
    rows = _rows(edge.harness.get("/api/v1/analytics/tags", range="30d", splitBy="department"))
    assert rows["sales"]["lastSeen"] == "2026-03-18T11:00:00Z"
    left = rows["Not recorded"]
    assert left["totalTokens"] >= 660_000
    # The API Management gateway's calls have no department, and its last was at 10:00.
    parts = {part["code"]: part for part in left["costCenters"]}
    assert parts["RES"]["totalTokens"] >= 660_000
    assert left["lastSeen"] == parts["RES"]["lastSeen"] == "2026-03-18T10:00:00Z"
    for view in ("tags", "tagCostCenters"):
        times = {row["Last seen (UTC)"] for row in _export(edge.harness, view)
                 if row["Kind of value"] == "notRecorded"}
        assert times == {"2026-03-18T10:00:00+00:00"}


# -- the rollup ------------------------------------------------------------------------------------


def _row(tags: str, **values: Any) -> dict[str, Any]:
    return {"hour": 9, "v": "1", "g": "k", "m": "", "a": "", "t": tags, "api": "chat",
            "requests": 1, "ok": 1, "lastSeen": datetime(2026, 3, 18, 9, tzinfo=UTC), **values}


def test_only_pairs_the_policy_could_have_written_are_counted() -> None:
    fold = DayFold(LinkResolver(GATEWAY, {}), [])
    fold.add_calls([
        _row("department:finance,app:cli"), _row("department:finance"), _row(""),
        _row("Department:X,=,:,a:b:c,department:" + "x" * 65),
        # A call no grant can be linked to belongs to no tag either.
        _row("department:finance", g="", v=""),
    ])
    counted = {key: entry.metrics.requests for key, entry in fold.entries["tag"].items()}
    assert counted == {"trace:k|department|finance": 2, "trace:k|app|cli": 1}


def test_calls_without_tags_leave_every_stored_figure_as_it_was() -> None:
    def stored(tags: str) -> list[Any]:
        fold = DayFold(LinkResolver(GATEWAY, {}), [])
        fold.add_calls([_row(tags)])
        return fold.items(TENANT, "2026-03-18", GATEWAY, 60)

    plain, tagged = stored(""), stored("department:finance")
    assert [item.id for item in tagged[: len(plain)]] == [item.id for item in plain]
    [extra] = tagged[len(plain) :]
    # An older release reads summaries by dimension, so it never meets the one it doesn't know.
    assert isinstance(extra, UsageSummary) and extra.dimension == "tag"
    hashes = [item.content_hash for item in tagged[: len(plain)]]
    assert hashes == [item.content_hash for item in plain]


def test_a_claim_that_differs_on_every_call_cannot_fill_the_rollup() -> None:
    entries = {
        key: UsageSummaryEntry(key=key, metrics=UsageMetrics(requests=1 + (number < 5)))
        for number in range(TAG_VALUES_KEPT + 50)
        for key in (f"trace:k{number % 2}|session|v{number:04}",)
    }
    bounded = bounded_tags(entries)
    values = {key.rsplit("|", 1)[1] for key in bounded}
    assert len(values) == TAG_VALUES_KEPT + 1 and "other" in values
    assert {f"v{number:04}" for number in range(5)} <= values
    assert sum(item.metrics.requests for item in bounded.values()) == TAG_VALUES_KEPT + 55
    assert bounded_tags(dict(reversed(entries.items()))).keys() == bounded.keys()
    # A month of different days is held to the same number.
    days = [
        UsageSummary(id=str(day), tenant_id=TENANT, period="day", period_start=f"2026-03-{day:02}",
                     bucket="b", gateway_id=GATEWAY, dimension="tag",
                     entries=[UsageSummaryEntry(key=f"trace:k|session|d{day}-{n}",
                                                metrics=UsageMetrics(requests=1))
                              for n in range(TAG_VALUES_KEPT)])
        for day in (1, 2)
    ]
    month = fold_month(days)["tag"]
    assert len(month) == TAG_VALUES_KEPT + 1
    assert sum(item.metrics.requests for item in month.values()) == 2 * TAG_VALUES_KEPT


def test_what_is_left_of_a_grant_keeps_the_pool_member_that_served_it() -> None:
    def used(requests: int, tokens: int) -> MemberUsage:
        return MemberUsage(requests=requests, total_tokens=tokens)

    whole = UsageMetrics(requests=5, total_tokens=50, ok=5, best_effort=True,
                         members={"east": used(3, 30), "west": used(2, 20)})
    part = UsageMetrics(requests=4, total_tokens=40, ok=4,
                        members={"east": used(3, 30), "west": used(1, 10)})
    left = beyond(whole, [part])
    assert (left.requests, left.total_tokens, left.ok, left.best_effort) == (1, 10, 1, True)
    assert left.members == {"west": used(1, 10)}
    assert beyond(part, [whole]).requests == 0


def test_what_is_left_of_a_grant_has_a_last_call_only_if_nothing_was_recorded() -> None:
    last = datetime(2026, 3, 18, 11, tzinfo=UTC)
    whole = UsageMetrics(requests=5, last_seen=last)
    assert beyond(whole, []).last_seen == last
    assert beyond(whole, [UsageMetrics(requests=1, last_seen=last)]).last_seen is None


def test_both_queries_read_and_group_by_the_tags() -> None:
    window = QueryWindow(datetime(2026, 3, 18, tzinfo=UTC), datetime(2026, 3, 19, tzinfo=UTC))
    for query in (
        calls_query(window, ["chat"]), runtime_calls_query(window, ["chat"], "gateway/plant-edge")
    ):
        assert 't = tolower(extract(@"(?:^| )t=([^ ]*)", 1, attribution))' in query
        assert "v, g, m, a, t, api" in query
