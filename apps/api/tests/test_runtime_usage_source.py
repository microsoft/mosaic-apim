"""Naming where a self-hosted gateway's calls are counted from, through the console's routes.

The gateway, its API Management service and both Application Insights resources are fictional.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from mosaic_api.domain import SelfHostedGateway, SelfHostedUsageSource
from mosaic_api.errors import (
    DomainError,
    UpstreamAuthorizationError,
    UpstreamError,
    UpstreamNotFoundError,
)
from mosaic_api.integrations.apim.diagnostics import insights_diagnostic
from mosaic_api.integrations.loganalytics import LogQueryAccessError
from mosaic_api.services.runtime_usage import RuntimeUsageService, usage_sources
from mosaic_api.services.self_hosted import runtime_fingerprint
from mosaic_api.services.telemetry import TelemetryService
from test_budgets import budgets
from test_cost import BOB, GATEWAY, MARCH_SO_FAR, TENANT, _audit, harness, settings
from test_runtime_usage_reports import (
    COST,
    INSIGHTS,
    RUNTIME,
    Budgets,
    Edge,
    _two_calls,
)

__all__ = ["budgets", "harness", "settings"]

PATH = f"/api/v1/gateways/{GATEWAY}/self-hosted/{RUNTIME}/usage"
OTHER = INSIGHTS.replace("appi-edge", "appi-shared")


class InsightsApim:
    """The Application Insights settings of an API Management service."""

    def __init__(self) -> None:
        self.loggers: dict[str, dict[str, Any]] = {}
        self.service: dict[str, Any] | None = None
        self.apis: dict[str, dict[str, Any]] = {}
        self.failure: DomainError | None = None
        self.connect("insights", INSIGHTS)
        self.service = self.setting("insights")

    def connect(self, name: str, resource_id: str | None) -> None:
        self.loggers[name] = {
            "properties": {"loggerType": "applicationInsights", "resourceId": resource_id}
        }

    @staticmethod
    def setting(logger: str, **properties: Any) -> dict[str, Any]:
        return {
            "properties": {
                "loggerId": f"/subscriptions/s/service/edge/loggers/{logger}",
                "verbosity": "information",
                "metrics": True,
                "sampling": {"samplingType": "fixed", "percentage": 10},
                **properties,
            }
        }

    async def get_diagnostic(self, name: str) -> dict[str, Any] | None:
        assert name == "applicationinsights"
        if self.failure is not None:
            raise self.failure
        return self.service

    async def get_api_diagnostic(self, api_name: str, name: str) -> dict[str, Any] | None:
        assert name == "applicationinsights"
        return self.apis.get(api_name)

    async def get_logger(self, name: str) -> dict[str, Any] | None:
        return self.loggers.get(name)


class Setup:
    """The estate with its self-hosted gateway registered and nothing counted from it yet."""

    def __init__(self, budgets: Budgets) -> None:
        self.edge = Edge(budgets)
        self.harness = self.edge.harness
        self.apim = InsightsApim()
        state = self.harness.state
        self.gateways = state.gateway_repository
        # As the app wires it: the rollup asks the gateway records what to read.
        self.edge.job._runtime_sources = usage_sources(self.gateways)
        state.usage_rollup_service = self.edge.job
        self.service = state.runtime_usage_service = RuntimeUsageService(
            gateway_repository=self.gateways,
            rollup_repository=state.usage_rollup_repository,
            telemetry=TelemetryService(
                gateway_repository=self.gateways,
                rollup_repository=state.usage_rollup_repository,
                entitlement_repository=state.entitlement_repository,
                client_factory=lambda _resource: self.apim,  # type: ignore[arg-type,return-value]
                writer_factory=lambda _resource: None,  # type: ignore[arg-type,return-value]
                rollups_enabled=True,
                interval_seconds=900,
                principal_id="mosaic-principal",
            ),
            client_factory=lambda _resource: self.apim,  # type: ignore[arg-type,return-value]
            logs=self.edge,
            rollups=self.edge.job,
            history_days=40,
            clock=lambda: self.harness.now,
        )

    async def register(self) -> None:
        await self.gateways.create_self_hosted_gateway(
            SelfHostedGateway(
                id=RUNTIME,
                tenant_id=TENANT,
                parent_gateway_id=GATEWAY,
                parent_resource_id="parent",
                gateway_name="plant-edge",
                ingress_origin="https://models.plant.example",
                image_version="2.13.2",
            ),
            _audit("runtime"),
        )

    def usage(self) -> dict[str, Any]:
        return dict(self.harness.get(PATH))

    def count(self, resource_id: str = INSIGHTS, status: int = 200) -> dict[str, Any]:
        response = self.harness.client.put(PATH, json={"resourceId": resource_id})
        assert response.status_code == status, response.text
        return dict(response.json())

    def check(self, resource_id: str = INSIGHTS) -> dict[str, dict[str, Any]]:
        response = self.harness.client.post(f"{PATH}/check", json={"resourceId": resource_id})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ready"] is all(item["status"] == "ok" for item in body["checks"])
        return {item["id"]: item for item in body["checks"]}


@pytest.fixture
async def setup(budgets: Budgets) -> Setup:
    estate = Setup(budgets)
    await estate.edge.publish()
    await estate.register()
    await estate.edge.roll_up()
    return estate


async def test_naming_a_source_counts_its_calls_in_usage_and_the_budget(setup: Setup) -> None:
    edge = setup.edge
    _two_calls(edge)
    await edge.roll_up()
    before = edge.overview()
    assert edge.spent() == pytest.approx(MARCH_SO_FAR)
    assert (setup.usage()["state"], setup.usage()["totals"]) == ("notCounted", None)

    chosen = setup.count()
    assert (chosen["state"], chosen["canCount"]) == ("starting", True)
    assert chosen["source"] == {"resourceId": INSIGHTS, "name": "appi-edge"}
    await edge.roll_up()

    after = edge.overview()
    assert after["requests"] - before["requests"] == 2
    assert after["totalTokens"] - before["totalTokens"] == 1_100_000
    assert after["cost"] - before["cost"] == pytest.approx(COST)
    assert edge.spent() == pytest.approx(MARCH_SO_FAR + COST)
    counted = setup.usage()
    assert counted["state"] == "counted"
    assert counted["totals"] == {
        "days": 30,
        "requests": 2,
        "totalTokens": 1_100_000,
        "lastCallAt": "2026-03-17T10:00:00Z",
    }
    _, row = edge.portal_row()
    assert (row["requests"], row["selfHosted"]) == (2, "bestEffort")


async def test_stopping_keeps_what_was_counted(setup: Setup) -> None:
    setup.count()
    _two_calls(setup.edge, 17)
    await setup.edge.roll_up()
    counted = setup.edge.overview()

    response = setup.harness.client.delete(PATH)
    assert (response.status_code, response.json()["state"]) == (200, "notCounted")
    _two_calls(setup.edge, 17)
    setup.edge.runtime.queries.clear()
    await setup.edge.roll_up()
    assert setup.edge.runtime.queries == []
    assert setup.edge.overview() == counted


async def test_reports_say_when_a_gateway_is_no_longer_counted(setup: Setup) -> None:
    setup.count()
    await setup.edge.roll_up()
    setup.edge.runtime.failure = LogQueryAccessError("no access")
    setup.harness.now += timedelta(minutes=15)
    await setup.edge.job.run_cycle()
    assert setup.harness.client.delete(PATH).status_code == 200
    setup.edge.runtime.failure = None

    # Its last failure no longer matters, and there's no page to say why.
    notes = " ".join(setup.harness.get("/api/v1/analytics/overview", range="30d")["notes"])
    assert "aren't counted yet" in notes and "couldn't read" not in notes
    # Days later, nothing is late: the managed gateway is current.
    setup.harness.now += timedelta(hours=6)
    await setup.edge.roll_up()
    admin = setup.harness.state.authenticator
    report, _ = setup.edge.portal_row()
    assert report["freshness"]["status"] == "current"

    setup.harness.state.authenticator = admin
    setup.count()
    await setup.edge.roll_up()
    notes = " ".join(setup.harness.get("/api/v1/analytics/overview", range="30d")["notes"])
    assert "aren't counted yet" not in notes


async def test_a_gateway_with_nothing_published_waits_for_something(setup: Setup) -> None:
    publication = await setup.gateways.get_publication(TENANT, "publication-edge")
    await setup.gateways.save_publication(
        publication.model_copy(update={"runtime_target": None}), _audit("publication")
    )
    assert setup.count()["state"] == "waiting"
    await setup.edge.roll_up()
    assert setup.usage()["state"] == "waiting"
    await setup.gateways.save_publication(publication, _audit("publication"))
    assert setup.usage()["state"] == "starting"
    await setup.edge.roll_up()
    assert setup.usage()["state"] == "counted"


async def test_a_new_source_is_read_back_and_the_same_one_isnt(setup: Setup) -> None:
    setup.count()
    await setup.edge.roll_up()
    rollups = setup.harness.state.usage_rollup_repository
    done = await rollups.get_rollup_state(TENANT, GATEWAY, RUNTIME)
    setup.count()
    assert await rollups.get_rollup_state(TENANT, GATEWAY, RUNTIME) == done
    setup.count(OTHER)
    again = await rollups.get_rollup_state(TENANT, GATEWAY, RUNTIME)
    assert (done.backfill_status, again.backfill_status) == ("done", "running")


async def test_a_source_that_fails_says_what_to_fix(setup: Setup) -> None:
    setup.edge.runtime.failure = LogQueryAccessError("no access")
    # Saved anyway: a role takes minutes to work, and the figures follow once it does.
    setup.count()
    await setup.edge.job.run_cycle()
    failing = setup.usage()
    assert failing["state"] == "failing"
    assert "Monitoring Reader on the Application Insights" in failing["rollup"]["lastError"]

    setup.edge.runtime.failure = None
    await setup.edge.roll_up()
    assert setup.usage()["state"] == "counted"


async def test_each_change_is_audited(setup: Setup) -> None:
    setup.count()
    setup.count(OTHER)
    setup.harness.client.delete(PATH)
    events = [
        (event.action, event.details["previousResourceId"], event.details["resourceId"])
        for event in setup.gateways.audit_events.values()
        if event.action.startswith("gateway.runtimeUsage")
    ]
    assert events == [
        ("gateway.runtimeUsageSourceSet", None, INSIGHTS),
        ("gateway.runtimeUsageSourceSet", INSIGHTS, OTHER),
        ("gateway.runtimeUsageSourceCleared", OTHER, None),
    ]


async def test_choosing_a_source_keeps_recorded_proof_runs(setup: Setup) -> None:
    before = await setup.gateways.get_self_hosted_gateway(TENANT, RUNTIME)
    setup.count()
    after = await setup.gateways.get_self_hosted_gateway(TENANT, RUNTIME)
    assert isinstance(after.usage_source, SelfHostedUsageSource)
    assert runtime_fingerprint(after) == runtime_fingerprint(before)
    # A record saved before there was a source reads and saves exactly as it did.
    assert "usageSource" not in before.model_dump(mode="json", by_alias=True)


async def test_checks_pass_once_calls_and_tokens_arrive(setup: Setup) -> None:
    setup.edge.runtime.serve(setup.harness.now - timedelta(hours=1), "call-1")
    checks = setup.check()
    assert {key: item["status"] for key, item in checks.items()} == {
        "access": "ok",
        "calls": "ok",
        "tokens": "ok",
        # API Management's own sampling, 10% here, never applies to what a policy traces.
        "sampling": "ok",
    }
    assert setup.usage()["state"] == "notCounted", "a check changes nothing"


async def test_checks_before_any_call_say_what_to_expect(setup: Setup) -> None:
    checks = setup.check()
    assert {key: item["status"] for key, item in checks.items()} == {
        "access": "ok",
        "calls": "warning",
        "tokens": "warning",
        "sampling": "unknown",
    }
    assert "close it, apply, and prove it again" in checks["calls"]["detail"]


@pytest.mark.parametrize(
    ("change", "check", "words"),
    [
        ({"verbosity": "error"}, "calls", "verbosity to Information"),
        ({"loggerId": "/loggers/shared"}, "calls", "to appi-shared instead"),
        ({"metrics": False}, "tokens", '"metrics": true'),
    ],
)
async def test_an_api_setting_that_loses_figures_is_named(
    setup: Setup, change: dict[str, Any], check: str, words: str
) -> None:
    setup.edge.runtime.serve(setup.harness.now - timedelta(hours=1), "call-1")
    setup.apim.connect("shared", OTHER)
    setup.apim.apis["edge-chat"] = setup.apim.setting("insights", **change)
    checks = setup.check()
    assert (checks[check]["status"], words in checks[check]["detail"]) == ("warning", True)
    others = {key for key, item in checks.items() if item["status"] == "ok"}
    assert others == {"access", "calls", "tokens", "sampling"} - {check}


async def test_calls_without_tokens_and_sampled_calls_are_warnings(setup: Setup) -> None:
    setup.edge.runtime.serve(setup.harness.now - timedelta(hours=1), "call-1", prompt=None)
    setup.edge.runtime.traces[-1].items = 5
    checks = setup.check()
    assert "custom metrics with dimensions" in checks["tokens"]["detail"]
    assert (checks["sampling"]["status"], checks["calls"]["status"]) == ("warning", "ok")


async def test_a_gateway_that_serves_no_model_isnt_asked_for_tokens(setup: Setup) -> None:
    await setup.gateways.delete_publication(
        await setup.gateways.get_publication(TENANT, "publication-edge"), _audit("publication")
    )
    checks = setup.check()
    assert "tokens" not in checks
    assert checks["calls"]["detail"] == "Nothing is published on this gateway yet."


@pytest.mark.parametrize(
    ("failure", "status", "words"),
    [
        (LogQueryAccessError("no"), "error", "Monitoring Reader on appi-edge"),
        (UpstreamNotFoundError("gone"), "error", "Check the resource ID"),
        (UpstreamError("Log Analytics stayed unavailable"), "unknown", "stayed unavailable"),
    ],
)
async def test_an_unreadable_resource_is_the_only_thing_reported(
    setup: Setup, failure: DomainError, status: str, words: str
) -> None:
    setup.edge.runtime.failure = failure
    checks = setup.check()
    assert list(checks) == ["access"]
    assert (checks["access"]["status"], words in checks["access"]["detail"]) == (status, True)
    command = checks["access"]["command"]
    assert (command is not None) is isinstance(failure, LogQueryAccessError)
    if command:
        assert command.endswith(f"--scope {INSIGHTS}") and "mosaic-principal" in command


async def test_resources_come_from_api_managements_own_settings(setup: Setup) -> None:
    def found() -> tuple[list[str], str | None]:
        body = setup.harness.get(f"{PATH}/resources")
        return [item["name"] for item in body["resources"]], body["problem"]

    assert found() == (["appi-edge"], None)
    setup.apim.connect("shared", OTHER)
    setup.apim.apis["edge-chat"] = setup.apim.setting("shared")
    assert found() == (["appi-edge", "appi-shared"], None)

    # A logger made from a connection string alone doesn't say which resource it is.
    setup.apim.apis.clear()
    setup.apim.connect("insights", None)
    names, problem = found()
    assert names == [] and problem is not None and "Enter it below" in problem
    setup.apim.service = None
    names, problem = found()
    assert names == [] and problem is not None and "sends its telemetry nowhere" in problem
    setup.apim.failure = UpstreamAuthorizationError("MOSAIC can't read this service")
    names, problem = found()
    assert names == [] and problem is not None and "can't read this service" in problem


@pytest.mark.parametrize(
    "resource_id",
    [
        "appi-edge",
        INSIGHTS.replace(
            "Microsoft.Insights/components", "Microsoft.OperationalInsights/workspaces"
        ),
        f"{INSIGHTS}/query",
        INSIGHTS.replace("appi-edge", "appi edge"),
        f"{INSIGHTS}?x=1",
    ],
)
async def test_only_an_application_insights_id_is_accepted(setup: Setup, resource_id: str) -> None:
    setup.count(resource_id, status=422)
    assert setup.usage()["source"] is None


async def test_only_administrators_of_a_registered_gateway_may_ask(setup: Setup) -> None:
    client = setup.harness.client
    missing = PATH.replace(RUNTIME, "runtime-other")
    assert client.get(missing).status_code == 404
    assert client.put(missing, json={"resourceId": INSIGHTS}).status_code == 404
    setup.harness.sign_in(BOB, ["User"])
    assert client.get(PATH).status_code == 403
    assert client.put(PATH, json={"resourceId": INSIGHTS}).status_code == 403
    assert client.post(f"{PATH}/check", json={"resourceId": INSIGHTS}).status_code == 403
    assert client.delete(PATH).status_code == 403


async def test_a_deployment_that_reads_no_telemetry_says_so(setup: Setup) -> None:
    setup.service._rollups = None
    setup.service._logs = None
    chosen = setup.count()
    assert (chosen["state"], chosen["canCount"]) == ("notCounted", False)
    checks = setup.check()
    assert (list(checks), checks["access"]["status"]) == (["access"], "unknown")


def test_only_error_verbosity_drops_mosaics_traces() -> None:
    assert insights_diagnostic(None) is None
    for verbosity, kept in (("verbose", True), ("information", True), ("error", False)):
        parsed = insights_diagnostic(InsightsApim.setting("insights", verbosity=verbosity))
        assert parsed is not None and parsed.keeps_traces is kept
