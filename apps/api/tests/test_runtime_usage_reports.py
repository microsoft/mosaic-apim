"""A self-hosted gateway's calls, from its traces to the console, the portal and a budget.

The gateway, its Application Insights resource and everyone calling it are fictional. Its one API
calls the same pay-as-you-go deployment as the managed gateway's chat, at $2.50 and $10 per million
tokens, so a million prompt and a hundred thousand completion tokens cost $3.50.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from mosaic_api.cost_centers import CostCenterResourceAccess
from mosaic_api.domain import (
    ApiShape,
    Entitlement,
    EntitlementEnforcement,
    EntitlementResource,
    EntitlementSubject,
    GatewayRuntimeChoice,
    ModelApi,
    ModelProvider,
    Publication,
    TokenEnforcement,
)
from mosaic_api.integrations.loganalytics import LogQueryAccessError, Row
from mosaic_api.role_budgets import PeriodUse
from mosaic_api.services.directory import Actor
from mosaic_api.services.usage import RollupUsageSource
from mosaic_api.services.usage_rollup import RuntimeUsageSource, UsageRollupService
from runtime_logs_double import FakeRuntimeLogs
from test_budgets import Budgets, budgets
from test_cost import (
    ALICE,
    ANALYSTS,
    BOB,
    CAROL,
    ENDPOINT,
    GATEWAY,
    MARCH_SO_FAR,
    NOW,
    TENANT,
    _audit,
    _grant,
    _traced,
    harness,
    settings,
)
from test_cost_center_analytics import GENERAL, RESEARCH
from test_role_budgets import Roles

__all__ = ["budgets", "harness", "settings"]

RUNTIME = "runtime-plant"
INSIGHTS = (
    "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg"
    "/providers/Microsoft.Insights/components/appi-edge"
)
COST = 3.5


class Edge:
    """The seeded estate, with a self-hosted gateway that Bob calls for Research."""

    def __init__(self, budgets: Budgets) -> None:
        self.budgets = budgets
        self.harness = budgets.harness
        self.runtime = FakeRuntimeLogs()
        state = self.harness.state
        self.job = UsageRollupService(
            state.usage_rollup_repository,
            gateway_repository=state.gateway_repository,
            entitlement_repository=state.entitlement_repository,
            directory_repository=state.repository,
            logs=self,
            telemetry=None,
            tenant_id=TENANT,
            backfill_max_days=40,
            clock=lambda: self.harness.now,
            cost_center_repository=state.cost_center_repository,
            endpoint_repository=state.model_endpoint_repository,
            runtime_sources=self._sources,
        )

        self.sources = [RuntimeUsageSource(RUNTIME, GATEWAY, "plant-edge", INSIGHTS)]
        # As the app builds it, so the portal knows which grants a self-hosted gateway serves.
        state.usage_service._source = RollupUsageSource(
            state.usage_rollup_repository,
            clock=lambda: self.harness.now,
            gateway_repository=state.gateway_repository,
        )

    async def _sources(self, _tenant_id: str) -> Sequence[RuntimeUsageSource]:
        return self.sources

    async def query(
        self, resource_id: str, query: str, *, start: datetime, end: datetime
    ) -> list[Row]:
        logs = self.runtime if resource_id == INSIGHTS else self.harness.logs
        return await logs.query(resource_id, query, start=start, end=end)

    async def publish(self) -> None:
        gateways = self.harness.state.gateway_repository
        await gateways.save_publication(
            Publication(
                id="publication-edge",
                tenant_id=TENANT,
                gateway_id=GATEWAY,
                model_endpoint_id=ENDPOINT,
                deployment_name="chat",
                provider=ModelProvider.AZURE_OPENAI,
                display_name="Plant assistant",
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
        await gateways.save_model_api(
            ModelApi(
                id="model-api-edge",
                tenant_id=TENANT,
                gateway_id=GATEWAY,
                api_name="edge-chat",
                display_name="Plant assistant",
                path="edge-chat",
                publication_id="publication-edge",
            ),
            _audit("model-api"),
        )
        await _grant(
            self.harness,
            "grant-edge",
            EntitlementSubject(kind="user", id=f"principal-{BOB}"),
            "model-api-edge",
            _traced("k-edge"),
        )
        # Research offers the API, so its people can use the grants it pays for.
        cost_centers = self.harness.state.cost_center_repository
        research = await cost_centers.get_cost_center(TENANT, RESEARCH)
        offered = CostCenterResourceAccess(
            resource=EntitlementResource(kind="modelApi", id="model-api-edge"), mode="requestOnly"
        )
        await cost_centers.save_cost_center(
            research.model_copy(update={"resource_access": [*research.resource_access, offered]}),
            _audit("costCenter"),
        )
        entitlements = self.harness.state.entitlement_repository
        grant = await entitlements.get_entitlement(TENANT, "grant-edge")
        await entitlements.save_entitlement(
            grant.model_copy(update={"cost_center_id": RESEARCH}), _audit("entitlement")
        )

    async def roll_up(self) -> None:
        for _ in range(10):
            states = await self.job.run_cycle()
            if all(state.backfill_status != "running" for state in states):
                return
        raise AssertionError("the backfill did not finish")

    def overview(self) -> dict[str, Any]:
        return dict(self.harness.get("/api/v1/analytics/overview", range="30d")["kpis"])

    def portal_row(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """Bob's portal report, and its row for the grant on the self-hosted gateway."""

        self.harness.sign_in(BOB, ["User"])
        report = self.harness.get("/api/v1/me/usage", period="30d")
        [row] = [item for item in report["byResource"] if item["entitlementId"] == "grant-edge"]
        return report, row

    async def bobs_month(self) -> PeriodUse:
        """What Bob used under Research this month, as a person's budget is judged on."""

        use = await self.harness.state.analytics_service.person_use(TENANT, [RESEARCH])
        return use[RESEARCH][BOB].periods["month"]

    def spent(self) -> float:
        return float(self.budgets.budget(5000)["status"]["monthToDate"])


@pytest.fixture
async def unread(budgets: Budgets) -> Edge:
    """The same estate before anyone names a source for the self-hosted gateway."""

    estate = Edge(budgets)
    estate.sources = []
    await estate.publish()
    await estate.roll_up()
    return estate


@pytest.fixture
async def edge(budgets: Budgets) -> Edge:
    estate = Edge(budgets)
    await estate.publish()
    await estate.roll_up()
    return estate


def _two_calls(edge: Edge, first_day: int = 16) -> None:
    for number, (prompt, completion) in enumerate(((600_000, 60_000), (400_000, 40_000))):
        edge.runtime.serve(
            datetime(2026, 3, first_day + number, 10, tzinfo=UTC),
            f"call-{number}",
            api="edge-chat",
            prompt=prompt,
            completion=completion,
        )


async def test_a_self_hosted_gateways_calls_reach_every_report(edge: Edge) -> None:
    before = edge.overview()
    assert edge.spent() == pytest.approx(MARCH_SO_FAR)

    _two_calls(edge)
    # The source starts reporting: it is read back as far as a new one is.
    await edge.harness.state.usage_rollup_repository.update_rollup_state(
        TENANT,
        GATEWAY,
        lambda state: state.model_copy(update={"last_run_at": None, "backfill_from": None}),
        RUNTIME,
    )
    await edge.roll_up()

    # The console: the headline figures, and the API and person by name.
    after = edge.overview()
    assert after["requests"] - before["requests"] == 2
    assert after["totalTokens"] - before["totalTokens"] == 1_100_000
    assert after["cost"] - before["cost"] == pytest.approx(COST)
    # The cost center's budget.
    assert edge.spent() == pytest.approx(MARCH_SO_FAR + COST)
    # The person's own report in the portal.
    _, row = edge.portal_row()
    assert (row["requests"], row["totalTokens"]) == (2, 1_100_000)
    assert (row["promptTokens"], row["completionTokens"]) == (1_000_000, 100_000)
    assert row["estimatedCost"] == pytest.approx(COST)


async def test_reading_the_source_again_never_counts_a_call_twice(edge: Edge) -> None:
    before = edge.overview()
    # Yesterday and today, which every cycle reads again.
    _two_calls(edge, 17)
    await edge.roll_up()
    counted, spent = edge.overview(), edge.spent()
    assert counted["requests"] - before["requests"] == 2
    edge.runtime.traces.extend(list(edge.runtime.traces))
    await edge.roll_up()
    assert edge.overview() == counted
    assert edge.spent() == pytest.approx(spent)


async def test_an_unreadable_source_changes_no_other_figure(edge: Edge) -> None:
    before, spent = edge.overview(), edge.spent()
    _two_calls(edge, 17)
    edge.runtime.failure = LogQueryAccessError("MOSAIC can't read this resource")
    await edge.roll_up()
    assert edge.overview() == before
    assert edge.spent() == pytest.approx(spent)
    assert edge.harness.get("/api/v1/analytics/overview", range="30d")["freshness"]["status"] == (
        "current"
    )


async def test_figures_that_may_be_missing_calls_say_so(edge: Edge) -> None:
    before = await edge.bobs_month()
    # Bob can call the self-hosted gateway, so his figure is a minimum before it reports any.
    assert before.best_effort is True
    _two_calls(edge, 17)
    await edge.roll_up()
    harness, budgets = edge.harness, edge.budgets
    overview = harness.get("/api/v1/analytics/overview", range="30d")
    assert overview["bestEffort"] is True
    assert overview["spend"]["bestEffort"] is True
    # A filter that leaves the self-hosted gateway's API out has nothing to warn about.
    chat = harness.get("/api/v1/analytics/overview", range="30d", resourceId="model-api-chat")
    assert chat["bestEffort"] is False
    local = harness.get("/api/v1/analytics/overview", range="30d", resourceId="model-api-edge")
    assert (local["bestEffort"], local["kpis"]["requests"]) == (True, 2)

    status = budgets.budget(5000)["status"]
    # Missing calls aren't missing prices: the forecast stays and nothing is reported as an error.
    assert (status["bestEffort"], status["error"]) == (True, None)
    assert status["forecast"] is not None
    general = budgets.put(f"/api/v1/cost-centers/{GENERAL}/budget", {"amount": 5000})["status"]
    assert general["bestEffort"] is False

    month = await edge.bobs_month()
    assert month.tokens - before.tokens == 1_100_000
    assert (month.best_effort, month.lower_bound) == (True, before.lower_bound)

    report, row = edge.portal_row()
    assert row["selfHosted"] == "bestEffort"
    assert [item["selfHosted"] for item in report["byResource"]].count(None) == len(
        report["byResource"]
    ) - 1
    [research] = [item for item in report["costCenters"] if item["costCenter"]["id"] == RESEARCH]
    assert (research["bestEffort"], research["totalTokens"] >= 1_100_000) == (True, True)


async def test_a_members_marker_doesnt_give_away_who_called(edge: Edge) -> None:
    async def carols_view() -> dict[str, Any]:
        edge.harness.sign_in(CAROL, ["User"])
        report = edge.harness.get("/api/v1/me/usage", period="30d")
        [research] = [item for item in report["costCenters"] if item["costCenter"]["code"] == "RES"]
        return dict(research)

    quiet = await carols_view()
    _two_calls(edge, 17)
    await edge.roll_up()
    busy = await carols_view()
    # Set by what Research can reach, so it reads the same whether or not Bob called.
    assert quiet["bestEffort"] is busy["bestEffort"] is True
    assert busy["requests"] - quiet["requests"] == 2
    assert not any(name in json.dumps(busy) for name in (BOB, "Bob", "grant-edge", RUNTIME))


async def test_a_raised_budget_still_lifts_a_block(edge: Edge) -> None:
    _two_calls(edge, 17)
    await edge.roll_up()
    assert edge.budgets.budget(1000, action="block")["status"]["blocked"] is True
    status = edge.budgets.budget(100_000, action="block")["status"]
    assert (status["blocked"], status["unblockReason"]) == (False, "budgetRaised")
    assert status["bestEffort"] is True


async def test_without_a_source_calls_are_unreported_not_zero(unread: Edge) -> None:
    _two_calls(unread, 17)
    await unread.roll_up()
    assert unread.runtime.queries == []
    overview = unread.harness.get("/api/v1/analytics/overview", range="30d")
    assert overview["bestEffort"] is True
    report, row = unread.portal_row()
    assert (row["selfHosted"], row["requests"], row["totalTokens"]) == ("notReported", None, None)
    points = [item for item in report["timeline"] if item["entitlementId"] == "grant-edge"]
    assert points and all(point["requests"] is None for point in points)
    # The person's other grants are still measured.
    assert any(item["requests"] is not None for item in report["byResource"])


async def test_a_grant_on_a_shared_deployment_stays_the_managed_gateways(edge: Edge) -> None:
    # Both gateways publish the "chat" deployment, and this grant names only the deployment.
    grant = Entitlement(
        id="grant-deployment",
        tenant_id=TENANT,
        subject=EntitlementSubject(kind="user", id=f"principal-{BOB}"),
        resource=EntitlementResource(kind="modelDeployment", id="chat", scope_id=ENDPOINT),
        binding=_traced("k-deployment"),
    )
    local = await edge.harness.state.entitlement_repository.get_entitlement(TENANT, "grant-edge")
    source = edge.harness.state.usage_service._source
    found = await source.self_hosted(TENANT, [grant, local], since=NOW.date())
    assert found == {"grant-edge": "bestEffort"}


async def test_a_quiet_source_reads_as_zero_and_never_as_proof(edge: Edge) -> None:
    _, row = edge.portal_row()
    assert (row["selfHosted"], row["requests"]) == ("bestEffort", 0)
    actor = Actor(object_id=BOB, tenant_id=TENANT, group_ids=frozenset({ANALYSTS}))
    grants = await edge.harness.state.portal_service.my_entitlements(actor)
    source = edge.harness.state.usage_service._source
    local = [item for item in grants if item.entitlement.id == "grant-edge"]
    assert local and await source.notification_coverage(actor, local) == (None, None)


async def test_each_row_that_may_be_missing_calls_says_so(edge: Edge) -> None:
    _two_calls(edge, 17)
    await edge.roll_up()

    def marked(report: str, table: str, name: str = "label") -> dict[str, bool]:
        rows = edge.harness.get(f"/api/v1/analytics/{report}", range="30d")[table]
        return {row[name]: row["bestEffort"] for row in rows}

    for report, table in (("overview", "topApis"), ("models", "apis"), ("cost", "apis")):
        apis = marked(report, table)
        assert apis.pop("Plant assistant") is True, report
        assert apis and not any(apis.values()), report
    # Bob called it and Carol didn't. Only Research, which paid for it, is affected.
    for report, table in (
        ("overview", "topCallers"),
        ("consumers", "people"),
        ("cost", "consumers"),
    ):
        people = marked(report, table)
        assert [name for name, low in people.items() if low] == ["Bob"], report
        assert len(people) > 1, report
    for report, table in (
        ("overview", "topCostCenters"),
        ("consumers", "costCenters"),
        ("cost", "costCenters"),
    ):
        centers = marked(report, table)
        assert [name for name, low in centers.items() if low] == ["Research"], report
        assert len(centers) > 1, report
    grants = marked("consumers", "grants", "entitlementId")
    assert [grant for grant, low in grants.items() if low] == ["grant-edge"]
    # The deployment is shared with the managed gateway, so its total is a minimum as well.
    assert marked("models", "deployments", "deploymentName")["chat"] is True
    assert marked("cost", "deployments", "deploymentName")["chat"] is True


async def test_an_api_with_no_reported_calls_is_still_marked(unread: Edge) -> None:
    report = unread.harness.get("/api/v1/analytics/models", range="30d")
    [local] = [row for row in report["apis"] if row["apiName"] == "edge-chat"]
    assert (local["requests"], local["bestEffort"]) == (0, True)


@pytest.mark.parametrize("sourced", [True, False])
async def test_a_self_hosted_grant_is_never_called_unused(budgets: Budgets, sourced: bool) -> None:
    edge = Edge(budgets)
    edge.sources = edge.sources if sourced else []
    await edge.publish()
    await edge.roll_up()
    report = edge.harness.get("/api/v1/analytics/hygiene")
    # The managed gateway's logs cover the whole window, and never hold this grant's calls.
    assert report["judgedGrants"] > 0
    assert "grant-edge" not in {row["entitlementId"] for row in report["unusedGrants"]}


async def test_a_self_hosted_grants_key_is_never_called_unused(edge: Edge) -> None:
    entitlements = edge.harness.state.entitlement_repository
    grant = await entitlements.get_entitlement(TENANT, "grant-edge")
    binding = grant.binding.model_copy(update={"apim_subscription_name": "edge-key"})
    await entitlements.save_entitlement(
        grant.model_copy(update={"binding": binding}), _audit("entitlement")
    )
    _two_calls(edge, 17)
    await edge.roll_up()
    # The gateway's traces don't say whether a call used the key.
    report = edge.harness.get("/api/v1/analytics/hygiene")
    assert "grant-edge" not in {row["entitlementId"] for row in report["unusedKeys"]}


async def _limit(edge: Edge) -> dict[str, Any]:
    """The Limits report's row for the self-hosted grant, with a limit of two million a month."""

    entitlements = edge.harness.state.entitlement_repository
    grant = await entitlements.get_entitlement(TENANT, "grant-edge")
    enforcement = EntitlementEnforcement(
        tokens=TokenEnforcement(
            counter_key_expression='@("bob")', token_quota=2_000_000, token_quota_period="Monthly"
        )
    )
    await entitlements.save_entitlement(
        grant.model_copy(update={"enforcement": enforcement}), _audit("entitlement")
    )
    rows = edge.harness.get("/api/v1/analytics/limits", range="30d")["rows"]
    [row] = [item for item in rows if item["entitlementId"] == "grant-edge"]
    return dict(row)


async def test_use_against_a_limit_comes_from_the_gateways_own_source(edge: Edge) -> None:
    _two_calls(edge, 17)
    await edge.roll_up()
    row = await _limit(edge)
    assert (row["limits"][0]["used"], row["bestEffort"]) == (1_100_000, True)


async def test_without_a_source_use_against_a_limit_is_unknown(unread: Edge) -> None:
    row = await _limit(unread)
    assert (row["limits"][0]["used"], row["utilization"], row["status"]) == (None, None, "unknown")
    assert row["bestEffort"] is True


async def test_an_apis_error_rate_leaves_out_calls_that_never_said_how_they_ended(
    edge: Edge,
) -> None:
    for number, status in enumerate((200, 500, None)):
        edge.runtime.serve(
            datetime(2026, 3, 17, 10, tzinfo=UTC),
            f"call-{number}",
            api="edge-chat",
            status=status,
            backend_status=status,
        )
    await edge.roll_up()
    rows = edge.harness.get("/api/v1/analytics/models", range="30d")["apis"]
    [local] = [row for row in rows if row["apiName"] == "edge-chat"]
    assert (local["requests"], local["errors"], local["errorRate"]) == (3, 1, 0.5)


async def test_an_export_keeps_its_warning(edge: Edge) -> None:
    _two_calls(edge, 17)
    await edge.roll_up()

    def exported(view: str, column: str) -> dict[str, str]:
        response = edge.harness.client.get(
            "/api/v1/analytics/export", params={"view": view, "range": "30d"}
        )
        assert response.status_code == 200, response.text
        rows = list(csv.DictReader(io.StringIO(response.text.lstrip("\ufeff"))))
        return {row[column]: row["May be missing calls"] for row in rows}

    people = exported("people", "Name")
    assert (people["Bob"], people["Carol"]) == ("true", "false")
    assert exported("apis", "API name")["edge-chat"] == "true"
    assert exported("costCenters", "Cost center")["Research"] == "true"
    charged = exported("chargeback", "Cost center name")
    assert (charged["Research"], charged["General"]) == ("true", "false")


async def test_a_report_explains_its_marks_only_when_it_has_some(edge: Edge) -> None:
    def notes(report: str, **filters: str) -> str:
        return " ".join(edge.harness.get(f"/api/v1/analytics/{report}", **filters)["notes"])

    assert "“At least” marks figures" in notes("overview", range="30d")
    assert "“At least”" not in notes("overview", range="30d", resourceId="model-api-chat")
    assert "never listed as unused" in notes("hygiene")
    assert "aren't counted yet" not in notes("overview") + notes("cost")
    assert "couldn't read" not in notes("overview") + notes("cost")


def _notes(estate: Edge, **filters: str) -> str:
    return " ".join(estate.harness.get("/api/v1/analytics/overview", **filters)["notes"])


async def test_a_report_says_when_a_self_hosted_gateway_isnt_counted(unread: Edge) -> None:
    assert "aren't counted yet" in _notes(unread)
    assert "aren't counted yet" not in _notes(unread, resourceId="model-api-chat")


async def test_a_report_says_when_a_self_hosted_gateway_cant_be_read(edge: Edge) -> None:
    edge.runtime.failure = LogQueryAccessError("no")
    edge.harness.now += timedelta(minutes=15)
    await edge.job.run_cycle()
    assert "couldn't read a self-hosted gateway's latest calls" in _notes(edge)
    assert "couldn't read" not in _notes(edge, resourceId="model-api-chat")


async def test_an_api_moved_off_the_managed_gateway_isnt_shown_as_removed(edge: Edge) -> None:
    moved = datetime(2026, 3, 1, tzinfo=UTC)
    await edge.harness.state.usage_rollup_repository.update_rollup_state(
        TENANT,
        GATEWAY,
        lambda state: state.model_copy(
            update={
                "apis": [
                    *state.apis,
                    state.apis[0].model_copy(
                        update={
                            "api_name": "edge-chat",
                            "display_name": "Old name",
                            "removed_at": moved,
                        }
                    ),
                ]
            }
        ),
    )
    rows = edge.harness.get("/api/v1/analytics/models", range="30d")["apis"]
    [local] = [row for row in rows if row["apiName"] == "edge-chat"]
    assert (local["label"], local["removed"], local["bestEffort"]) == (
        "Plant assistant",
        False,
        True,
    )


async def _unpublish(edge: Edge, left: datetime) -> None:
    """Move the API to the managed gateway, as recorded ``left``."""

    gateways = edge.harness.state.gateway_repository
    publication = await gateways.get_publication(TENANT, "publication-edge")
    await gateways.save_publication(
        publication.model_copy(update={"runtime_target": None}), _audit("publication")
    )
    await edge.harness.state.usage_rollup_repository.update_rollup_state(
        TENANT,
        GATEWAY,
        lambda state: state.model_copy(
            update={
                "apis": [api.model_copy(update={"removed_at": left}) for api in state.apis],
                "stopped_at": left,
            }
        ),
        RUNTIME,
    )


async def test_an_api_that_left_long_ago_is_no_longer_marked(edge: Edge) -> None:
    await _unpublish(edge, datetime(2025, 12, 1, tzinfo=UTC))
    overview = edge.harness.get("/api/v1/analytics/overview", range="30d")
    assert overview["bestEffort"] is False
    assert "self-hosted" not in " ".join(overview["notes"])
    assert (await edge.bobs_month()).best_effort is False
    # The managed gateway's logs would hold its calls, so an unused grant on it is found again.
    report = edge.harness.get("/api/v1/analytics/hygiene")
    assert "never listed as unused" not in " ".join(report["notes"])
    # Used against its limit comes from the managed gateway again.
    row = await _limit(edge)
    assert (row["limits"][0]["used"], row["bestEffort"]) == (0, False)
    # A range that reaches back to when the self-hosted gateway served it still says so.
    assert edge.harness.get("/api/v1/analytics/overview", range="12m")["bestEffort"] is True


async def test_an_api_that_left_within_the_range_is_still_marked(edge: Edge) -> None:
    await _unpublish(edge, datetime(2026, 3, 10, tzinfo=UTC))
    overview = edge.harness.get("/api/v1/analytics/overview", range="30d")
    assert overview["bestEffort"] is True
    # But nobody is asked to set up reporting for what's no longer there.
    assert "aren't counted yet" not in " ".join(overview["notes"])


@pytest.mark.parametrize(
    ("left", "period", "marked"),
    [
        (datetime(2026, 3, 10, tzinfo=UTC), "30d", True),
        (datetime(2026, 2, 10, tzinfo=UTC), "7d", False),
        (datetime(2026, 2, 10, tzinfo=UTC), "90d", True),
    ],
)
async def test_the_portal_marks_only_ranges_a_self_hosted_gateway_served_in(
    edge: Edge, left: datetime, period: str, marked: bool
) -> None:
    await _unpublish(edge, left)
    edge.harness.sign_in(BOB, ["User"])
    report = edge.harness.get("/api/v1/me/usage", period=period)
    [row] = [item for item in report["byResource"] if item["entitlementId"] == "grant-edge"]
    assert row["selfHosted"] == ("bestEffort" if marked else None)
    # A cost center's figures are this month's, whatever range is on screen.
    [center] = [item for item in report["costCenters"] if item["costCenter"]["id"] == RESEARCH]
    assert center["bestEffort"] is (left.month == NOW.month)


async def test_days_a_self_hosted_gateway_served_never_prove_what_wasnt_used(edge: Edge) -> None:
    left = datetime(2026, 3, 10, 9, tzinfo=UTC)
    await _unpublish(edge, left)
    # The managed gateway reports the API now, from long before it moved.
    await edge.harness.state.usage_rollup_repository.update_rollup_state(
        TENANT,
        GATEWAY,
        lambda state: state.model_copy(
            update={
                "apis": [
                    *state.apis,
                    state.apis[0].model_copy(
                        update={"api_name": "edge-chat", "resource_id": "model-api-edge"}
                    ),
                ],
                "instrumented_apis": [*(api.api_name for api in state.apis), "edge-chat"],
                "diagnostics_error": None,
            }
        ),
    )
    actor = Actor(object_id=BOB, tenant_id=TENANT, group_ids=frozenset({ANALYSTS}))
    grants = await edge.harness.state.portal_service.my_entitlements(actor)
    local = [item for item in grants if item.entitlement.id == "grant-edge"]
    source = edge.harness.state.usage_service._source
    since, until = await source.notification_coverage(actor, local)
    assert since == left and until > left


async def test_a_personal_budget_with_no_reported_use_says_at_least(edge: Edge) -> None:
    await _grant(
        edge.harness,
        "grant-alice-edge",
        EntitlementSubject(kind="user", id=f"principal-{ALICE}"),
        "model-api-edge",
        _traced("k-alice-edge"),
    )
    entitlements = edge.harness.state.entitlement_repository
    grant = await entitlements.get_entitlement(TENANT, "grant-alice-edge")
    await entitlements.save_entitlement(
        grant.model_copy(update={"cost_center_id": RESEARCH}), _audit("entitlement")
    )
    await edge.roll_up()
    await edge.budgets.manage_gateway()
    roles = Roles(edge.budgets)
    limits = [
        {"unit": "tokens", "period": period, "amount": 900_000} for period in ("month", "day")
    ]
    view = roles.save([{"id": "daily", "name": "Daily user", "default": True, "limits": limits}])

    # She has used nothing MOSAIC knows of, so she isn't listed among those who have.
    listed = {person["objectId"] for person in view["people"]}
    assert BOB in listed and ALICE not in listed
    assert view["peopleTotal"] == len(listed)

    def mine(object_id: str) -> list[tuple[str, float, bool]]:
        edge.harness.sign_in(object_id, ["User"])
        [budget] = edge.harness.get("/api/v1/me/role-budgets")
        return [(item["period"], item["used"], item["bestEffort"]) for item in budget["limits"]]

    assert mine(ALICE) == [("month", 0, True), ("day", 0, True)]
    # Someone with use this month and none today gets both.
    edge.harness.now += timedelta(days=1)
    roles.service._portal_usage.clear()
    [month, day] = mine(BOB)
    assert month[1] > 0 and month[2] and day == ("day", 0, True)


async def test_the_model_report_counts_a_self_hosted_gateways_calls(edge: Edge) -> None:
    def chat() -> dict[str, Any]:
        rows = edge.harness.get("/api/v1/analytics/models", range="30d")["models"]
        [row] = [item for item in rows if item["model"] == "gpt-4o"]
        return dict(row)

    before = chat()
    _two_calls(edge, 17)
    await edge.roll_up()
    after = chat()
    assert after["requests"] - before["requests"] == 2
    assert after["totalTokens"] - before["totalTokens"] == 1_100_000
