from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import loganalytics_double
import pytest
from loganalytics_double import FakeLogs, GatewayCall
from mosaic_api.domain import (
    ApiShape,
    AuditEvent,
    BindingSource,
    Entitlement,
    EntitlementBinding,
    EntitlementResource,
    EntitlementSubject,
    Gateway,
    ModelApi,
    ModelProvider,
    Principal,
    PrincipalKind,
    Publication,
    new_id,
    utc_now,
)
from mosaic_api.errors import DomainError
from mosaic_api.integrations.loganalytics import Row
from mosaic_api.repositories.memory import InMemoryDirectoryRepository
from mosaic_api.repositories.memory_entitlements import InMemoryEntitlementRepository
from mosaic_api.repositories.memory_gateway import InMemoryGatewayRepository
from mosaic_api.repositories.memory_usage import InMemoryUsageRollupRepository
from mosaic_api.services.directory import Actor
from mosaic_api.services.usage import usage_freshness
from mosaic_api.services.usage_rollup import (
    BACKFILL_DAYS_PER_CYCLE,
    LinkResolver,
    TooManyRefreshesError,
    UsageRollupService,
    merge_run,
)
from mosaic_api.usage_telemetry import (
    LATENCY_BUCKET_COUNT,
    SummaryDimension,
    SummaryPeriod,
    UsageFact,
    UsageMetrics,
    UsageRollupState,
    UsageSummary,
    iso_day,
    subscription_attribution_key,
    usage_rollup_state_id,
)

TENANT = "tenant-rollup"
NOW = datetime(2026, 3, 18, 15, 30, tzinfo=UTC)
TODAY = NOW.date()
GATEWAY = "gateway-rollup"
RESOURCE_ID = (
    "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg"
    "/providers/Microsoft.ApiManagement/service/gateway-rollup"
)
ALICE = "alice-oid"
BOB = "bob-oid"
CAROL = "carol-oid"
APP = "app-oid"
ANALYSTS = "analysts-oid"


def _audit(kind: str) -> AuditEvent:
    return AuditEvent(
        id=new_id("audit"),
        tenant_id=TENANT,
        action="test.seed",
        resource_type=kind,
        resource_id=kind,
        actor_object_id="tester",
    )


@dataclass
class RollupHarness:
    now: datetime
    directory: InMemoryDirectoryRepository
    entitlements: InMemoryEntitlementRepository
    gateways: InMemoryGatewayRepository
    rollups: InMemoryUsageRollupRepository
    logs: FakeLogs
    service: UsageRollupService

    async def seed(self) -> None:
        await self.gateways.save_gateway(
            Gateway(
                id=GATEWAY,
                tenant_id=TENANT,
                name="Rollup gateway",
                azure_resource_id=RESOURCE_ID,
                subscription_id="00000000-0000-0000-0000-000000000000",
                resource_group="rg",
                service_name="gateway-rollup",
                environment="test",
            ),
            _audit("gateway"),
        )
        await self.gateways.save_publication(
            Publication(
                id="publication-chat",
                tenant_id=TENANT,
                gateway_id=GATEWAY,
                model_endpoint_id="endpoint-chat",
                deployment_name="chat-prod",
                provider=ModelProvider.AZURE_OPENAI,
                display_name="Chat",
                api_name="chat",
                api_path="chat",
                backend_name="chat",
                fragment_name="chat",
                product_name="chat",
                subscription_name="chat",
                shape_version="v1",
                api_shape=ApiShape.AZURE_OPENAI,
            ),
            _audit("publication"),
        )
        await self.gateways.save_model_api(
            ModelApi(
                id="model-api-chat",
                tenant_id=TENANT,
                gateway_id=GATEWAY,
                api_name="chat",
                display_name="Chat",
                path="chat",
                publication_id="publication-chat",
            ),
            _audit("model-api"),
        )
        for object_id, kind, label in (
            (ALICE, PrincipalKind.USER, "Alice"),
            (BOB, PrincipalKind.USER, "Bob"),
            (CAROL, PrincipalKind.USER, "Carol"),
            (APP, PrincipalKind.SERVICE_PRINCIPAL, "Client app"),
            (ANALYSTS, PrincipalKind.SECURITY_GROUP, "Analysts"),
        ):
            await self.directory.create_principal(
                Principal(
                    id=f"principal-{object_id}",
                    tenant_id=TENANT,
                    object_id=object_id,
                    kind=kind,
                    label=label,
                ),
                _audit("principal"),
            )
        await self.save_grant("grant-alice", "user", "principal-alice-oid", "k-alice", "sub-alice")
        await self.save_grant("grant-bob", "user", "principal-bob-oid", "k-bob", None)
        await self.save_grant("grant-app", "application", "principal-app-oid", None, "sub-app")
        await self.save_grant(
            "grant-analysts",
            "securityGroup",
            "principal-analysts-oid",
            "k-analysts",
            None,
            per_member=True,
        )

    async def save_grant(
        self,
        entitlement_id: str,
        subject_kind: str,
        subject_id: str,
        key: str | None,
        subscription: str | None,
        *,
        per_member: bool = False,
    ) -> Entitlement:
        return await self.entitlements.save_entitlement(
            Entitlement(
                id=entitlement_id,
                tenant_id=TENANT,
                subject=EntitlementSubject(kind=subject_kind, id=subject_id),
                resource=EntitlementResource(kind="modelApi", id="model-api-chat"),
                binding=EntitlementBinding(
                    gateway_id=GATEWAY,
                    attribution_key=key,
                    attribution_per_member=per_member,
                    apim_subscription_name=subscription,
                    source=BindingSource.ORCHESTRATED,
                ),
            ),
            _audit("entitlement"),
        )

    async def run_until_done(self, *, limit: int = 10) -> UsageRollupState:
        states: list[UsageRollupState] = []
        for _ in range(limit):
            states = await self.service.run_cycle()
            if states and states[0].backfill_status != "running":
                return states[0]
        raise AssertionError(f"backfill did not finish: {states}")

    async def total_requests(self, day: str, *, period: str = "day") -> int:
        summaries = await self.rollups.list_summaries(
            TENANT,
            period=period,
            start=day,
            end=day,
            dimensions=["total"],
            gateway_ids=[GATEWAY],
        )
        return sum(entry.metrics.requests for summary in summaries for entry in summary.entries)

    async def summary_entry_requests(self, dimension: str, key: str, day: str) -> int:
        summaries = await self.rollups.list_summaries(
            TENANT,
            period="day",
            start=day,
            end=day,
            dimensions=[dimension],
            gateway_ids=[GATEWAY],
        )
        return sum(
            entry.metrics.requests
            for summary in summaries
            for entry in summary.entries
            if entry.key == key
        )

    async def entries(
        self, dimension: SummaryDimension, day: str, *, period: SummaryPeriod = "day"
    ) -> dict[str, UsageMetrics]:
        """Each entry's figures in one dimension's summaries for a day or month."""

        summaries = await self.rollups.list_summaries(
            TENANT,
            period=period,
            start=day,
            end=day,
            dimensions=[dimension],
            gateway_ids=[GATEWAY],
        )
        return {entry.key: entry.metrics for summary in summaries for entry in summary.entries}


@pytest.fixture
def harness() -> RollupHarness:
    return build_harness()


def build_harness() -> RollupHarness:
    logs = FakeLogs(clock=lambda: NOW)
    rollups = InMemoryUsageRollupRepository()
    gateways = InMemoryGatewayRepository()
    entitlements = InMemoryEntitlementRepository()
    directory = InMemoryDirectoryRepository()
    service = UsageRollupService(
        rollups,
        gateway_repository=gateways,
        entitlement_repository=entitlements,
        directory_repository=directory,
        logs=logs,
        telemetry=None,
        tenant_id=TENANT,
        backfill_max_days=10,
        clock=lambda: NOW,
        owner_id="rollup-a",
    )
    return RollupHarness(
        now=NOW,
        directory=directory,
        entitlements=entitlements,
        gateways=gateways,
        rollups=rollups,
        logs=logs,
        service=service,
    )


async def test_government_rollup_routes_logs_and_persists_cloud_without_duplicates(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    gateway = harness.gateways.gateways[GATEWAY]
    harness.gateways.gateways[GATEWAY] = gateway.model_copy(
        update={"azure_cloud": "government", "azure_connection_id": "connection-gov"}
    )
    selected: list[tuple[str, str | None]] = []
    government_logs = FakeLogs(clock=lambda: NOW)
    government_logs.calls = [_call()]

    def logs_for(gateway: Gateway) -> FakeLogs:
        selected.append((gateway.azure_cloud, gateway.azure_connection_id))
        return government_logs

    harness.service = UsageRollupService(
        harness.rollups,
        gateway_repository=harness.gateways,
        entitlement_repository=harness.entitlements,
        directory_repository=harness.directory,
        logs_factory=logs_for,
        telemetry=None,
        tenant_id=TENANT,
        backfill_max_days=10,
        clock=lambda: NOW,
        owner_id="gov-rollup",
    )
    await harness.run_until_done()
    await harness.service.run_cycle()

    assert selected and set(selected) == {("government", "connection-gov")}
    assert await harness.total_requests(TODAY.isoformat()) == 1
    assert harness.rollups._facts
    assert {item.azure_cloud for item in harness.rollups._facts.values()} == {"government"}
    assert {item.azure_cloud for item in harness.rollups._summaries.values()} == {"government"}
    assert {item.azure_cloud for item in harness.rollups._records.values()} == {"government"}
    [state] = await harness.rollups.list_rollup_states(TENANT)
    assert state.azure_cloud == "government"


async def test_a_trace_cannot_borrow_another_gateways_grant(harness: RollupHarness) -> None:
    await harness.seed()
    await harness.service.sync_registry(TENANT, now=NOW)
    records = await harness.rollups.list_attribution_records(TENANT)
    record = next(record for record in records if record.kind == "grant")
    resolver = LinkResolver("a-different-gateway", {("grant", record.key): record})
    assert resolver.grant(record.key) is None
    link = resolver.link("1", record.key, "")
    assert link is None or link[2] is None


def _call(
    *,
    age: int = 0,
    hour: int = 10,
    minute: int = 0,
    second: int = 0,
    grant: str = "k-alice",
    member: str = ALICE,
    subscription: str = "",
    traced: bool = True,
    response_code: int = 200,
    backend_code: int = 200,
    total_time_ms: int = 120,
    prompt_tokens: int | None = 10,
    completion_tokens: int | None = 5,
    client_app: str = "",
    model: str | None = "gpt-4o",
    last_error_source: str = "",
) -> GatewayCall:
    day = NOW.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=age)
    return GatewayCall(
        time=day.replace(hour=hour, minute=minute, second=second),
        api="chat",
        grant=grant,
        member=member,
        subscription=subscription,
        traced=traced,
        response_code=response_code,
        backend_code=backend_code,
        total_time_ms=total_time_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        deployment="chat-prod",
        model=model,
        client_app=client_app,
        last_error_source=last_error_source,
    )


# Where the gateway log says a token limit refused a call before it reached the model.
TOKEN_LIMIT = "token-limit-process-request-handler"


def _refused(*, second: int, response_code: int = 429, age: int = 0) -> GatewayCall:
    """A call the gateway's token limit refused. Its LLM log row holds the prompt's estimate."""

    return _call(
        age=age,
        second=second,
        response_code=response_code,
        backend_code=0,
        prompt_tokens=11,
        completion_tokens=0,
        model=None,
        last_error_source=TOKEN_LIMIT,
    )


async def test_an_active_lease_makes_another_service_skip_the_gateway(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [_call()]
    harness.gateways.scope_leases[(TENANT, f"usage-rollup:{GATEWAY}")] = (
        "other-rollup",
        utc_now() + timedelta(minutes=5),
    )

    states = await harness.service.run_cycle()

    assert states == []
    assert harness.logs.queries == []


async def test_an_expired_lease_is_taken_over(harness: RollupHarness) -> None:
    await harness.seed()
    harness.logs.calls = [_call()]
    harness.gateways.scope_leases[(TENANT, f"usage-rollup:{GATEWAY}")] = (
        "other-rollup",
        utc_now() - timedelta(seconds=1),
    )

    state = (await harness.service.run_cycle())[0]

    assert state.last_error is None
    assert state.last_written > 0
    assert (TENANT, f"usage-rollup:{GATEWAY}") not in harness.gateways.scope_leases


async def test_the_lease_is_released_after_a_successful_cycle(harness: RollupHarness) -> None:
    await harness.seed()
    harness.logs.calls = [_call()]

    state = (await harness.service.run_cycle())[0]

    assert state.last_error is None
    assert harness.gateways.scope_leases == {}


async def test_rerunning_an_unchanged_cycle_writes_no_rollups(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(), _call(age=1)]
    await harness.run_until_done()
    upserted = harness.rollups.upserted
    deleted = harness.rollups.deleted

    [state] = await harness.service.run_cycle()

    assert state.last_written == 0
    assert harness.rollups.upserted == upserted
    assert harness.rollups.deleted == deleted


async def test_a_changed_recent_day_rewrites_only_changed_buckets(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(), _call(age=1)]
    await harness.run_until_done()
    before = harness.rollups.upserted
    harness.logs.calls.append(_call(second=1))

    [state] = await harness.service.run_cycle()

    assert state.last_written > 0
    assert state.last_written == harness.rollups.upserted - before
    assert await harness.total_requests(iso_day(TODAY)) == 2
    assert await harness.total_requests(iso_day(TODAY - timedelta(days=1))) == 1


async def test_late_calls_for_yesterday_are_picked_up_by_the_grace_window(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(age=1)]
    await harness.run_until_done()
    harness.logs.calls.append(_call(age=1, second=1))

    await harness.service.run_cycle()

    assert await harness.total_requests(iso_day(TODAY - timedelta(days=1))) == 2


async def test_late_calls_older_than_the_grace_window_wait_for_backfill(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    old_day = TODAY - timedelta(days=3)
    harness.logs.calls = [_call(age=3)]
    await harness.run_until_done()
    harness.logs.calls.append(_call(age=3, second=1))

    await harness.service.run_cycle()

    assert await harness.total_requests(iso_day(old_day)) == 1


async def test_backfill_reads_late_calls_older_than_the_grace_window(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    old_day = TODAY - timedelta(days=3)
    harness.logs.calls = [_call(age=3)]
    await harness.run_until_done()
    harness.logs.calls.append(_call(age=3, second=1))

    await harness.service.request_backfill(Actor(object_id=ALICE, tenant_id=TENANT), GATEWAY, 5)
    await harness.run_until_done()

    assert await harness.total_requests(iso_day(old_day)) == 2


async def test_trace_attribution_wins_over_subscription_attribution(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(grant="k-alice", member=ALICE, subscription="sub-app", traced=True)]

    await harness.run_until_done()

    facts = await harness.rollups.list_facts(
        TENANT, start_day=iso_day(TODAY), end_day=iso_day(TODAY)
    )
    assert [(fact.entitlement_id, fact.link, fact.link_key) for fact in facts] == [
        ("grant-alice", "trace", "k-alice")
    ]


async def test_subscription_attribution_is_used_when_trace_is_absent(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(traced=False, subscription="sub-app", member="", grant="")]

    await harness.run_until_done()

    facts = await harness.rollups.list_facts(
        TENANT, start_day=iso_day(TODAY), end_day=iso_day(TODAY)
    )
    assert [
        (fact.entitlement_id, fact.link, fact.link_key, fact.caller_object_id) for fact in facts
    ] == [
        (
            "grant-app",
            "subscription",
            subscription_attribution_key(GATEWAY, "sub-app"),
            APP,
        )
    ]


async def test_unknown_subscription_calls_are_reported_as_unattributed(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(traced=False, subscription="mystery", member="", grant="")]

    await harness.run_until_done()

    assert await harness.summary_entry_requests("unattributed", "chat|mystery", iso_day(TODAY)) == 1


async def test_unknown_trace_keys_are_kept_as_trace_facts_for_later_registry_matches(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(grant="k-future", member="future-user")]

    await harness.run_until_done()

    facts = await harness.rollups.list_facts(
        TENANT, start_day=iso_day(TODAY), end_day=iso_day(TODAY)
    )
    assert [
        (fact.link, fact.link_key, fact.entitlement_id, fact.caller_object_id) for fact in facts
    ] == [("trace", "k-future", None, "future-user")]


async def test_historical_registry_keys_still_attribute_after_a_binding_changes(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    await harness.service.sync_registry(TENANT, now=NOW - timedelta(days=1))
    await harness.save_grant("grant-alice", "user", "principal-alice-oid", "k-alice-new", None)
    harness.logs.calls = [_call(grant="k-alice", member=ALICE)]

    await harness.run_until_done()

    facts = await harness.rollups.list_facts(
        TENANT, start_day=iso_day(TODAY), end_day=iso_day(TODAY)
    )
    assert [(fact.entitlement_id, fact.link_key, fact.caller_object_id) for fact in facts] == [
        ("grant-alice", "k-alice", ALICE)
    ]


async def test_security_group_grants_are_attributed_to_the_calling_member(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [
        _call(grant="k-analysts", member=ALICE),
        _call(grant="k-analysts", member=CAROL, second=1),
    ]

    await harness.run_until_done()

    facts = await harness.rollups.list_facts(
        TENANT, start_day=iso_day(TODAY), end_day=iso_day(TODAY)
    )
    assert sorted(
        (fact.entitlement_id, fact.caller_object_id, fact.per_member) for fact in facts
    ) == [
        ("grant-analysts", ALICE, True),
        ("grant-analysts", CAROL, True),
    ]


async def test_application_grants_attribute_to_the_application_object(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(traced=False, subscription="sub-app", grant="", member="")]

    await harness.run_until_done()

    facts = await harness.rollups.list_facts(
        TENANT, start_day=iso_day(TODAY), end_day=iso_day(TODAY)
    )
    assert facts[0].caller_object_id == APP
    assert facts[0].entitlement_id == "grant-app"


async def test_backfill_advances_over_bounded_slices_until_done(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(age=age) for age in range(12)]
    harness.service = UsageRollupService(
        harness.rollups,
        gateway_repository=harness.gateways,
        entitlement_repository=harness.entitlements,
        directory_repository=harness.directory,
        logs=harness.logs,
        telemetry=None,
        tenant_id=TENANT,
        backfill_max_days=12,
        clock=lambda: NOW,
        owner_id="rollup-bounded",
    )

    [first] = await harness.service.run_cycle()
    [second] = await harness.service.run_cycle()

    assert first.backfill_status == "running"
    assert first.backfill_next == iso_day(TODAY - timedelta(days=2 + BACKFILL_DAYS_PER_CYCLE))
    assert second.backfill_status == "done"
    assert second.backfill_next is None
    assert second.data_available_from == iso_day(TODAY - timedelta(days=11))


async def test_request_backfill_moves_data_available_from_backward(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(), _call(age=6)]
    harness.service = UsageRollupService(
        harness.rollups,
        gateway_repository=harness.gateways,
        entitlement_repository=harness.entitlements,
        directory_repository=harness.directory,
        logs=harness.logs,
        telemetry=None,
        tenant_id=TENANT,
        backfill_max_days=2,
        clock=lambda: NOW,
        owner_id="rollup-short",
    )
    state = await harness.run_until_done()
    assert state.data_available_from == iso_day(TODAY - timedelta(days=1))

    await harness.service.request_backfill(Actor(object_id=ALICE, tenant_id=TENANT), GATEWAY, 7)
    state = await harness.run_until_done()

    assert state.data_available_from == iso_day(TODAY - timedelta(days=6))
    assert await harness.total_requests(iso_day(TODAY - timedelta(days=6))) == 1


async def test_backfill_never_lowers_an_existing_old_day(harness: RollupHarness) -> None:
    await harness.seed()
    old_day = TODAY - timedelta(days=3)
    harness.logs.calls = [_call(age=3), _call(age=3, second=1)]
    await harness.run_until_done()
    harness.logs.calls = [_call(age=3)]

    await harness.service.request_backfill(Actor(object_id=ALICE, tenant_id=TENANT), GATEWAY, 5)
    state = await harness.run_until_done()

    assert state.last_error is None
    assert await harness.total_requests(iso_day(old_day)) == 2


async def test_a_gateway_whose_state_was_saved_before_its_first_run_still_backfills(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(age=6)]
    # Enabling telemetry and asking for a refresh both save the state before the job has run.
    await harness.service.request_refresh(Actor(object_id=ALICE, tenant_id=TENANT), GATEWAY)

    state = await harness.run_until_done()

    assert state.data_available_from == iso_day(TODAY - timedelta(days=9))
    assert await harness.total_requests(iso_day(TODAY - timedelta(days=6))) == 1


@pytest.mark.parametrize(
    ("states", "gateways", "expected", "updated_at"),
    [
        (
            [
                UsageRollupState(
                    id="s1",
                    tenant_id=TENANT,
                    gateway_id="g1",
                    last_success_at=NOW - timedelta(minutes=10),
                    queried_through=NOW,
                    data_available_from=iso_day(TODAY),
                )
            ],
            1,
            "current",
            NOW - timedelta(minutes=10),
        ),
        (
            [
                UsageRollupState(
                    id="s1",
                    tenant_id=TENANT,
                    gateway_id="g1",
                    last_success_at=NOW - timedelta(hours=2),
                    queried_through=NOW,
                    data_available_from=iso_day(TODAY),
                )
            ],
            1,
            "delayed",
            NOW - timedelta(hours=2),
        ),
        (
            [
                UsageRollupState(
                    id="s1",
                    tenant_id=TENANT,
                    gateway_id="g1",
                    last_error_at=NOW - timedelta(minutes=1),
                    last_error="forbidden",
                )
            ],
            1,
            "failing",
            None,
        ),
        ([], 1, "pending", None),
        ([], 0, "notLinked", None),
    ],
)
def test_usage_freshness_reports_the_expected_status(
    states: list[UsageRollupState],
    gateways: int,
    expected: str,
    updated_at: datetime | None,
) -> None:
    freshness = usage_freshness(states, gateways=gateways, now=NOW, interval=timedelta(minutes=15))

    assert freshness.status == expected
    assert freshness.updated_at == updated_at
    assert freshness.interval_minutes == 15


def test_usage_freshness_uses_the_slowest_successful_gateway() -> None:
    fast = UsageRollupState(
        id="fast",
        tenant_id=TENANT,
        gateway_id="fast",
        last_success_at=NOW - timedelta(minutes=5),
        data_available_from=iso_day(TODAY - timedelta(days=10)),
    )
    slow = UsageRollupState(
        id="slow",
        tenant_id=TENANT,
        gateway_id="slow",
        last_success_at=NOW - timedelta(minutes=20),
        data_available_from=iso_day(TODAY - timedelta(days=3)),
    )

    freshness = usage_freshness([fast, slow], gateways=2, now=NOW, interval=timedelta(minutes=15))

    assert freshness.status == "current"
    assert freshness.updated_at == slow.last_success_at
    assert freshness.data_from == iso_day(TODAY - timedelta(days=3))


async def test_month_folding_keeps_calls_on_each_side_of_a_month_boundary() -> None:
    now = datetime(2026, 9, 1, 1, 15, tzinfo=UTC)
    local = harness_with_time(now)
    await local.seed()
    local.logs.calls = [
        GatewayCall(
            time=datetime(2026, 8, 31, 23, 59, tzinfo=UTC),
            api="chat",
            grant="k-alice",
            member=ALICE,
            prompt_tokens=1,
            completion_tokens=1,
            deployment="chat-prod",
            model="gpt-4o",
        ),
        GatewayCall(
            time=datetime(2026, 9, 1, 0, 0, tzinfo=UTC),
            api="chat",
            grant="k-alice",
            member=ALICE,
            prompt_tokens=1,
            completion_tokens=1,
            deployment="chat-prod",
            model="gpt-4o",
        ),
    ]

    await local.run_until_done()

    assert await local.total_requests("2026-08-01", period="month") == 1
    assert await local.total_requests("2026-09-01", period="month") == 1


async def test_query_windows_are_whole_utc_hours(harness: RollupHarness) -> None:
    await harness.seed()
    harness.logs.calls = [_call(hour=15, minute=29)]

    await harness.service.run_cycle()

    assert harness.logs.answered
    for start, end in harness.logs.answered:
        assert start.tzinfo == UTC
        assert end.tzinfo == UTC
        assert (start.minute, start.second, start.microsecond) == (0, 0, 0)
        assert (end.minute, end.second, end.microsecond) == (0, 0, 0)


async def test_queries_split_until_each_part_fits_log_analytics_limits(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(hour=hour) for hour in range(12)]
    harness.logs.max_hours = 6

    await harness.service.run_cycle()

    assert harness.logs.answered
    assert max(end - start for start, end in harness.logs.answered) <= timedelta(hours=6)
    assert await harness.total_requests(iso_day(TODAY)) == 12


async def test_denials_are_counted_by_reason_caller_client_and_api(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [
        GatewayCall(
            time=NOW.replace(hour=10, minute=0, second=0),
            api="chat",
            traced=False,
            response_code=403,
            backend_code=0,
            denial_reason="no-grant",
            denied_caller=BOB,
            client_app="portal",
        )
    ]

    await harness.run_until_done()

    assert (
        await harness.summary_entry_requests(
            "denial", f"no-grant|{BOB}|portal|chat", iso_day(TODAY)
        )
        == 1
    )
    assert await harness.total_requests(iso_day(TODAY)) == 1


async def test_backend_429s_are_separate_from_gateway_throttling(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [
        _call(backend_code=429),
        _call(second=1, response_code=429, backend_code=0),
    ]

    await harness.run_until_done()

    summaries = await harness.rollups.list_summaries(
        TENANT,
        period="day",
        start=iso_day(TODAY),
        end=iso_day(TODAY),
        dimensions=["total"],
        gateway_ids=[GATEWAY],
    )
    [entry] = [entry for summary in summaries for entry in summary.entries if entry.key == ""]
    assert entry.metrics.requests == 2
    assert entry.metrics.backend_throttled == 1
    assert entry.metrics.throttled == 1


async def test_a_call_the_gateway_refused_counts_as_a_request_but_never_its_tokens(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    # One call the model served, two the token limit refused with 429, and one it refused for
    # quota with 403. The LLM log holds the gateway's 11-token prompt estimate for each refusal.
    harness.logs.calls = [
        _call(),
        _refused(second=1),
        _refused(second=2),
        _refused(second=3, response_code=403),
    ]

    await harness.run_until_done()

    day = iso_day(TODAY)
    [total] = (await harness.entries("total", day)).values()
    assert (total.requests, total.ok, total.throttled, total.quota) == (4, 1, 2, 1)
    assert (total.prompt_tokens, total.completion_tokens, total.total_tokens) == (10, 5, 15)
    assert total.metered_requests == 1
    for dimension, key in (
        ("api", "chat"),
        ("deployment", "endpoint-chat/chat-prod"),
        ("grant", "trace:k-alice"),
        ("grantCaller", f"trace:k-alice|{ALICE}"),
        ("caller", ALICE),
    ):
        metrics = (await harness.entries(dimension, day))[key]
        assert (metrics.requests, metrics.throttled, metrics.quota) == (4, 2, 1), dimension
        assert (metrics.prompt_tokens, metrics.total_tokens) == (10, 15), dimension
    # Only the served call has tokens, and its log named the model.
    models = await harness.entries("model", day)
    assert {key: (item.requests, item.total_tokens) for key, item in models.items()} == {
        "gpt-4o|chat": (1, 15)
    }
    # A busiest minute counts the served call's tokens, for the grant and for the deployment.
    [fact] = await harness.rollups.list_facts(TENANT, start_day=day, end_day=day)
    assert (fact.metrics.total_tokens, fact.metrics.peak_minute_tokens) == (15, 15)
    assert fact.metrics.peak_minute_requests == 4
    assert sum(item.metrics.total_tokens for item in fact.breakdown) == 15
    deployment = (await harness.entries("deployment", day))["endpoint-chat/chat-prod"]
    assert (deployment.peak_minute_tokens, deployment.peak_minute_requests) == (15, 1)
    month = await harness.entries("total", iso_day(TODAY.replace(day=1)), period="month")
    assert (month[""].requests, month[""].throttled, month[""].total_tokens) == (4, 2, 15)


@pytest.mark.parametrize(
    ("code", "status"), [(429, "throttled"), (400, "client_errors"), (503, "server_errors")]
)
async def test_a_call_the_model_deployment_refused_or_failed_counts_no_tokens(
    harness: RollupHarness, code: int, status: str
) -> None:
    await harness.seed()
    # The deployment answered with an error, which the gateway passed on. Azure bills none of it,
    # whatever the LLM log estimated for the prompt.
    harness.logs.calls = [
        _call(),
        _call(
            second=1,
            response_code=code,
            backend_code=code,
            prompt_tokens=11,
            completion_tokens=0,
            model=None,
            last_error_source="forward-request",
        ),
    ]

    await harness.run_until_done()

    [total] = (await harness.entries("total", iso_day(TODAY))).values()
    assert (total.requests, getattr(total, status), total.backend_throttled) == (
        2,
        1,
        1 if code == 429 else 0,
    )
    assert (total.total_tokens, total.metered_requests) == (15, 1)


async def test_tokens_whose_log_names_no_model_still_count_in_every_breakdown(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [
        _call(),
        # The model served these two, but their LLM log named no model.
        _call(hour=11, prompt_tokens=20, completion_tokens=10, model=None),
        _call(
            hour=11,
            grant="k-analysts",
            member=CAROL,
            prompt_tokens=4,
            completion_tokens=2,
            model=None,
        ),
        _refused(second=1),
    ]

    await harness.run_until_done()

    day = iso_day(TODAY)
    models = await harness.entries("model", day)
    assert {key: (item.requests, item.total_tokens) for key, item in models.items()} == {
        "gpt-4o|chat": (1, 15),
        "|chat": (2, 36),
    }
    for dimension in ("total", "api", "deployment", "model", "grant", "grantCaller", "caller"):
        found = (await harness.entries(dimension, day)).values()
        assert sum(item.prompt_tokens for item in found) == 34, dimension
        assert sum(item.completion_tokens for item in found) == 17, dimension
        assert sum(item.total_tokens for item in found) == 51, dimension
    facts = await harness.rollups.list_facts(TENANT, start_day=day, end_day=day)
    assert sum(item.metrics.total_tokens for fact in facts for item in fact.breakdown) == 51
    month = await harness.entries("model", iso_day(TODAY.replace(day=1)), period="month")
    assert sum(item.total_tokens for item in month.values()) == 51


async def test_a_backfill_takes_refused_calls_tokens_out_of_days_already_rolled_up(
    harness: RollupHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(age=3), _refused(age=3, second=1)]
    # The day was rolled up while the queries still read every admitted call's LLM log row.
    monkeypatch.setattr(loganalytics_double, "served_only", lambda _query: frozenset())
    await harness.run_until_done()
    day = iso_day(TODAY - timedelta(days=3))
    month = iso_day(TODAY.replace(day=1))
    assert (await harness.entries("total", day))[""].total_tokens == 26
    monkeypatch.undo()

    # A cycle reads only today and yesterday again, so the day keeps its figures until a backfill.
    await harness.service.run_cycle()
    assert (await harness.entries("total", day))[""].total_tokens == 26

    await harness.service.request_backfill(Actor(object_id=ALICE, tenant_id=TENANT), GATEWAY, 7)
    await harness.run_until_done()

    # The calls are all still there, so the re-read replaces the day and its month.
    [total] = (await harness.entries("total", day)).values()
    assert (total.requests, total.throttled, total.total_tokens) == (2, 1, 15)
    [whole] = (await harness.entries("total", month, period="month")).values()
    assert (whole.requests, whole.throttled, whole.total_tokens) == (2, 1, 15)


COUNT: SummaryDimension = "tokenRows"


async def _read_again(harness: RollupHarness) -> None:
    await harness.service.request_backfill(Actor(object_id=ALICE, tenant_id=TENANT), GATEWAY, 7)
    await harness.run_until_done()


def _stored(harness: RollupHarness) -> dict[str, str]:
    """Every fact and summary by its ID, as the hash of what it says."""

    return {
        item.id: item.content_hash
        for item in (*harness.rollups._facts.values(), *harness.rollups._summaries.values())
    }


async def _old_day_and_month(harness: RollupHarness) -> list[tuple[int, int, int]]:
    """Calls, calls with counted tokens, and tokens, three days ago and in that month."""

    day = TODAY - timedelta(days=3)
    totals = [
        *(await harness.entries("total", iso_day(day))).values(),
        *(await harness.entries("total", iso_day(day.replace(day=1)), period="month")).values(),
    ]
    return [(item.requests, item.metered_requests, item.total_tokens) for item in totals]


def _keep_no_count(monkeypatch: pytest.MonkeyPatch) -> None:
    """As a version that didn't keep how many calls had token counts."""

    monkeypatch.setattr(loganalytics_double, "token_row_columns", lambda _query: frozenset())


@pytest.mark.parametrize("counted", [True, False], ids=["since the count", "before the count"])
async def test_a_backfill_keeps_a_day_whose_token_logs_are_gone(
    harness: RollupHarness, monkeypatch: pytest.MonkeyPatch, counted: bool
) -> None:
    await harness.seed()
    calls = [_call(age=3), _call(age=3, second=1), _refused(age=3, second=2)]
    harness.logs.calls = list(calls)
    if not counted:
        _keep_no_count(monkeypatch)
    await harness.run_until_done()
    monkeypatch.undo()
    assert await _old_day_and_month(harness) == [(3, 2, 30), (3, 2, 30)]
    held = _stored(harness)

    # The workspace deleted the LLM log's rows, and still has every call.
    for call in calls:
        call.prompt_tokens = call.completion_tokens = None
    await _read_again(harness)

    assert await _old_day_and_month(harness) == [(3, 2, 30), (3, 2, 30)]
    assert _stored(harness) == held


async def test_a_backfill_keeps_a_day_that_lost_some_of_its_token_logs(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    calls = [_call(age=3), _call(age=3, second=1), _refused(age=3, second=2)]
    harness.logs.calls = list(calls)
    await harness.run_until_done()

    # Two calls still have a row, which is as many as the day counted tokens for. It takes a count
    # that has the refused call too to show that one is missing.
    calls[0].prompt_tokens = calls[0].completion_tokens = None
    await _read_again(harness)

    assert await _old_day_and_month(harness) == [(3, 2, 30), (3, 2, 30)]


async def test_a_backfill_adds_token_logs_that_arrived_late(harness: RollupHarness) -> None:
    await harness.seed()
    late = _call(age=3, second=1, prompt_tokens=None, completion_tokens=None)
    harness.logs.calls = [_call(age=3), late, _refused(age=3, second=2)]
    await harness.run_until_done()
    assert await _old_day_and_month(harness) == [(3, 1, 15), (3, 1, 15)]

    late.prompt_tokens, late.completion_tokens = 10, 5
    await _read_again(harness)

    assert await _old_day_and_month(harness) == [(3, 2, 30), (3, 2, 30)]


async def test_a_day_that_gained_calls_but_lost_token_logs_is_kept(
    harness: RollupHarness,
) -> None:
    """Its late calls are never counted: a day is replaced whole or not at all."""

    await harness.seed()
    calls = [_call(age=3), _call(age=3, second=1)]
    harness.logs.calls = list(calls)
    await harness.run_until_done()

    calls[0].prompt_tokens = calls[0].completion_tokens = None
    harness.logs.calls.append(
        _call(age=3, second=2, prompt_tokens=None, completion_tokens=None)
    )
    await _read_again(harness)

    assert await _old_day_and_month(harness) == [(2, 2, 30), (2, 2, 30)]


async def test_a_backfill_keeps_a_day_that_lost_a_call_logged_without_its_total(
    harness: RollupHarness,
) -> None:
    """Such a call's prompt and completion tokens are counted, so losing its row loses them."""

    await harness.seed()
    partial = _call(age=3, second=1)
    partial.total_logged = False
    harness.logs.calls = [_call(age=3), partial]
    await harness.run_until_done()
    held = _stored(harness)
    day = iso_day(TODAY - timedelta(days=3))
    [total] = (await harness.entries("total", day)).values()
    assert (total.metered_requests, total.prompt_tokens, total.completion_tokens) == (1, 20, 10)

    partial.prompt_tokens = partial.completion_tokens = None
    await _read_again(harness)

    assert _stored(harness) == held


async def _fail_to_write(
    harness: RollupHarness, monkeypatch: pytest.MonkeyPatch, unwritten: SummaryDimension
) -> None:
    """Start a backfill that saves every changed document of a day but one."""

    write = harness.rollups.upsert_rollups

    async def fail_one(items: Sequence[UsageFact | UsageSummary]) -> None:
        missed = [item for item in items if getattr(item, "dimension", None) == unwritten]
        await write([item for item in items if item not in missed])
        if missed:
            raise DomainError("One summary couldn't be written")

    with monkeypatch.context() as failing:
        failing.setattr(harness.rollups, "upsert_rollups", fail_one)
        await harness.service.request_backfill(
            Actor(object_id=ALICE, tenant_id=TENANT), GATEWAY, 7
        )
        [state] = await harness.service.run_cycle()
    assert state.last_error == "One summary couldn't be written"


@pytest.mark.parametrize("unwritten", ["total", COUNT])
async def test_a_day_whose_correction_was_half_written_heals_at_the_next_read(
    harness: RollupHarness, monkeypatch: pytest.MonkeyPatch, unwritten: SummaryDimension
) -> None:
    """The day's summaries are written one by one, so one can be saved and the other not."""

    await harness.seed()
    harness.logs.calls = [_call(age=3), _call(age=3, second=1), _refused(age=3, second=2)]
    # Rolled up before MOSAIC left any call's tokens out, or kept how many calls had them.
    with monkeypatch.context() as earlier:
        earlier.setattr(loganalytics_double, "served_only", lambda _query: frozenset())
        _keep_no_count(earlier)
        await harness.run_until_done()
    assert await _old_day_and_month(harness) == [(3, 3, 41), (3, 3, 41)]

    await _fail_to_write(harness, monkeypatch, unwritten)
    await harness.run_until_done()

    assert await _old_day_and_month(harness) == [(3, 2, 30), (3, 2, 30)]


async def test_a_days_total_written_without_its_new_count_still_protects_it(
    harness: RollupHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    await harness.seed()
    late = _call(age=3, second=1, prompt_tokens=None, completion_tokens=None)
    harness.logs.calls = [_call(age=3), late]
    await harness.run_until_done()
    late.prompt_tokens, late.completion_tokens = 10, 5
    await _fail_to_write(harness, monkeypatch, COUNT)
    assert (await _old_day_and_month(harness))[0] == (2, 2, 30)

    # The day's own count still says one call. The log then loses a row, so it has one too.
    late.prompt_tokens = late.completion_tokens = None
    await harness.run_until_done()

    assert await _old_day_and_month(harness) == [(2, 2, 30), (2, 2, 30)]


def _note_writes(
    harness: RollupHarness, monkeypatch: pytest.MonkeyPatch
) -> list[UsageFact | UsageSummary]:
    """Every document saved from now on, in order."""

    write = harness.rollups.upsert_rollups
    written: list[UsageFact | UsageSummary] = []

    async def note(items: Sequence[UsageFact | UsageSummary]) -> None:
        written.extend(items)
        await write(items)

    monkeypatch.setattr(harness.rollups, "upsert_rollups", note)
    return written


def _summary_ids(harness: RollupHarness, period: SummaryPeriod) -> set[str]:
    return {item.id for item in harness.rollups._summaries.values() if item.period == period}


async def test_a_days_summaries_are_always_written_together(
    harness: RollupHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each expires a set time after it was last written, and a month is added up from them all."""

    await harness.seed()
    served = _call(age=3)
    refused = _refused(age=3, second=1)
    refused.prompt_tokens = refused.completion_tokens = None
    harness.logs.calls = [served, refused]
    await harness.run_until_done()
    written = _note_writes(harness, monkeypatch)

    # The tokens change, and how many calls have token counts doesn't.
    served.prompt_tokens = 12
    await _read_again(harness)
    days = [item.id for item in written if isinstance(item, UsageSummary) and item.period == "day"]
    assert sorted(days) == sorted(_summary_ids(harness, "day"))

    # Only how many calls have token counts changes. Months are kept for good, so a month's
    # summaries are still written only when they change.
    written.clear()
    refused.prompt_tokens, refused.completion_tokens = 11, 0
    await _read_again(harness)
    days = [item.id for item in written if isinstance(item, UsageSummary) and item.period == "day"]
    assert sorted(days) == sorted(_summary_ids(harness, "day"))
    months = [item for item in written if isinstance(item, UsageSummary) and item.period == "month"]
    assert [item.dimension for item in months] == [COUNT]

    written.clear()
    await _read_again(harness)
    assert written == []


async def test_a_backfill_that_only_adds_a_days_count_costs_its_month_nothing_later(
    harness: RollupHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = [_call(age=3), _refused(age=3, second=1), _call(age=4, member=BOB, grant="k-bob")]
    await harness.seed()
    harness.logs.calls = list(calls)
    with monkeypatch.context() as earlier:
        _keep_no_count(earlier)
        await harness.run_until_done()
    written = _note_writes(harness, monkeypatch)
    await _read_again(harness)
    renewed = {item.id for item in written}
    assert any(getattr(item, "dimension", None) == COUNT for item in written)

    # What that backfill didn't write reaches its retention first. The month is then added up again
    # by a rollup that doesn't read those days.
    await harness.rollups.delete_rollups(TENANT, sorted(_summary_ids(harness, "day") - renewed))
    harness.logs.calls = [*calls, _call()]
    await harness.run_until_done()

    whole = build_harness()
    await whole.seed()
    whole.logs.calls = [*calls, _call()]
    await whole.run_until_done()
    months = _summary_ids(whole, "month")
    assert len(months) > 4 and months == _summary_ids(harness, "month")
    now, expected = _stored(harness), _stored(whole)
    assert {key: now[key] for key in months} == {key: expected[key] for key in months}


async def _expire_days(harness: RollupHarness) -> None:
    """Every daily document reaches its retention. Months are kept for good."""

    expired = [
        item.id
        for item in (*harness.rollups._facts.values(), *harness.rollups._summaries.values())
        if isinstance(item, UsageFact) or item.period == "day"
    ]
    await harness.rollups.delete_rollups(TENANT, expired)


async def _drop_counts(harness: RollupHarness, *periods: SummaryPeriod) -> None:
    """As an earlier version, which deletes them from each day and month it writes."""

    dropped = [
        item.id
        for item in harness.rollups._summaries.values()
        if item.dimension == COUNT and item.period in periods
    ]
    assert dropped
    await harness.rollups.delete_rollups(TENANT, dropped)


async def test_refused_calls_cannot_hide_the_token_counts_a_month_would_lose(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    calls = [_call(age=3), _call(age=3, second=1), _refused(age=3, second=2)]
    harness.logs.calls = list(calls)
    await harness.run_until_done()
    month = iso_day(TODAY.replace(day=1))
    held = await harness.entries("total", month, period="month")
    assert (held[""].requests, held[""].metered_requests, held[""].total_tokens) == (3, 2, 30)
    await _expire_days(harness)

    # Two calls still have token counts, as many as the month counts tokens for. One was refused.
    calls[0].prompt_tokens = calls[0].completion_tokens = None
    await _read_again(harness)

    assert await harness.entries("total", month, period="month") == held


@pytest.mark.parametrize("counted", [True, False], ids=["since the count", "before the count"])
async def test_a_backfill_past_the_days_retention_keeps_the_months_tokens(
    harness: RollupHarness, counted: bool
) -> None:
    await harness.seed()
    calls = [_call(age=3), _call(age=4), _refused(age=4, second=1)]
    harness.logs.calls = list(calls)
    await harness.run_until_done()
    month = iso_day(TODAY.replace(day=1))
    held = await harness.entries("total", month, period="month")
    assert (held[""].requests, held[""].total_tokens) == (3, 30)
    if not counted:
        await _drop_counts(harness, "month")
    await _expire_days(harness)

    # The workspace still has every call, and none of their token counts.
    for call in calls:
        call.prompt_tokens = call.completion_tokens = None
    await _read_again(harness)

    assert await harness.entries("total", month, period="month") == held

    # Losing the token counts of only one of its days is no different.
    calls[0].prompt_tokens, calls[0].completion_tokens = 10, 5
    await _read_again(harness)
    assert await harness.entries("total", month, period="month") == held

    # Once they're all there, the month is the sum of its days again.
    calls[1].prompt_tokens, calls[1].completion_tokens = 20, 5
    calls[2].prompt_tokens, calls[2].completion_tokens = 11, 0
    await _read_again(harness)
    [whole] = (await harness.entries("total", month, period="month")).values()
    assert (whole.requests, whole.metered_requests, whole.total_tokens) == (3, 2, 40)


@pytest.mark.parametrize("dropped", [("day",), ("day", "month")], ids=["days", "days and months"])
async def test_a_correction_still_lands_in_a_day_and_its_month(
    harness: RollupHarness, monkeypatch: pytest.MonkeyPatch, dropped: tuple[SummaryPeriod, ...]
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(age=3), _refused(age=3, second=1), _call(age=4)]
    # Rolled up before MOSAIC left any call's tokens out, or kept how many calls had them.
    with monkeypatch.context() as earlier:
        earlier.setattr(loganalytics_double, "served_only", lambda _query: frozenset())
        _keep_no_count(earlier)
        await harness.run_until_done()
    assert await _old_day_and_month(harness) == [(2, 2, 26), (3, 3, 41)]

    await _read_again(harness)
    assert await _old_day_and_month(harness) == [(2, 1, 15), (3, 2, 30)]

    # An earlier version deletes the numbers of days it reads again, and then of their month. That
    # holds nothing back, even if it failed in between.
    await _drop_counts(harness, *dropped)
    harness.logs.calls[0].prompt_tokens = 12
    await _read_again(harness)
    assert await _old_day_and_month(harness) == [(2, 1, 17), (3, 2, 32)]


async def test_the_count_of_token_rows_changes_no_other_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An earlier version reads the same documents, and never asks for the one that's new."""

    async def rolled_up() -> RollupHarness:
        harness = build_harness()
        await harness.seed()
        harness.logs.calls = [
            _call(),
            _refused(second=1),
            # The deployment failed it, so its tokens aren't counted either.
            _call(second=2, response_code=503, backend_code=503),
            # A day none of whose calls has token counts keeps no count.
            _call(age=1, prompt_tokens=None, completion_tokens=None),
        ]
        await harness.run_until_done()
        return harness

    since = await rolled_up()
    _keep_no_count(monkeypatch)
    before = await rolled_up()

    counts = [item for item in since.rollups._summaries.values() if item.dimension == COUNT]
    await _drop_counts(since, "day", "month")
    await _drop_counts(before, "month")
    assert _stored(since) == _stored(before)
    assert {(item.period, item.period_start) for item in counts} == {
        ("day", iso_day(TODAY)),
        ("month", iso_day(TODAY.replace(day=1))),
    }
    for item in counts:
        assert [(entry.key, entry.metrics) for entry in item.entries] == [
            ("", UsageMetrics(requests=3))
        ]


async def test_latency_buckets_are_folded_from_gateway_rows(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [
        _call(total_time_ms=50),
        _call(second=1, total_time_ms=250),
        _call(second=2, total_time_ms=60_000),
    ]

    await harness.run_until_done()

    summaries = await harness.rollups.list_summaries(
        TENANT,
        period="day",
        start=iso_day(TODAY),
        end=iso_day(TODAY),
        dimensions=["total"],
        gateway_ids=[GATEWAY],
    )
    [entry] = [entry for summary in summaries for entry in summary.entries if entry.key == ""]
    assert entry.metrics.latency == [1, 0, 1, 0, 0, 0, 0, 0, 0, 1]
    assert len(entry.metrics.latency) == LATENCY_BUCKET_COUNT


async def test_month_refolding_does_not_lower_when_daily_summaries_disappear(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    harness.logs.calls = [_call(age=1), _call(age=2)]
    await harness.run_until_done()
    month = iso_day(TODAY.replace(day=1))
    assert await harness.total_requests(month, period="month") == 2
    day_two = iso_day(TODAY - timedelta(days=2))
    items = await harness.rollups.list_summaries(
        TENANT,
        period="day",
        start=day_two,
        end=day_two,
        dimensions=["total"],
        gateway_ids=[GATEWAY],
    )
    await harness.rollups.delete_rollups(TENANT, [item.id for item in items])

    gateway = await harness.gateways.get_gateway(TENANT, GATEWAY)
    assert gateway is not None
    written = await harness.service._fold_month(gateway, TODAY.replace(day=1))

    assert written == 0
    assert await harness.total_requests(month, period="month") == 2


def harness_with_time(now: datetime) -> RollupHarness:
    logs = FakeLogs(clock=lambda: now)
    rollups = InMemoryUsageRollupRepository()
    gateways = InMemoryGatewayRepository()
    entitlements = InMemoryEntitlementRepository()
    directory = InMemoryDirectoryRepository()
    service = UsageRollupService(
        rollups,
        gateway_repository=gateways,
        entitlement_repository=entitlements,
        directory_repository=directory,
        logs=logs,
        telemetry=None,
        tenant_id=TENANT,
        backfill_max_days=3,
        clock=lambda: now,
        owner_id=f"rollup-{now.isoformat()}",
    )
    return RollupHarness(
        now=now,
        directory=directory,
        entitlements=entitlements,
        gateways=gateways,
        rollups=rollups,
        logs=logs,
        service=service,
    )


async def test_request_backfill_records_an_audit_event(harness: RollupHarness) -> None:
    await harness.seed()

    state = await harness.service.request_backfill(
        Actor(object_id=ALICE, tenant_id=TENANT), GATEWAY, 5
    )

    assert state.backfill_from == iso_day(TODAY - timedelta(days=4))
    [event] = [
        event
        for event in harness.entitlements.audit_events.values()
        if event.action == "gateway.telemetryBackfillRequested"
    ]
    assert event.details == {"days": 5, "from": state.backfill_from}


async def test_requesting_a_one_day_backfill_finishes_immediately(
    harness: RollupHarness,
) -> None:
    await harness.seed()

    state = await harness.service.request_backfill(
        Actor(object_id=ALICE, tenant_id=TENANT), GATEWAY, 1
    )

    assert state.backfill_status == "done"
    assert state.backfill_next is None


async def test_refresh_requests_are_recorded_per_gateway(harness: RollupHarness) -> None:
    await harness.seed()

    await harness.service.request_refresh(Actor(object_id=ALICE, tenant_id=TENANT), GATEWAY)

    state = await harness.rollups.get_rollup_state(TENANT, GATEWAY)
    assert state is not None
    assert state.refresh_requested_at == NOW
    assert state.id == usage_rollup_state_id(TENANT, GATEWAY)


@dataclass
class InterruptedLogs:
    """Gateway logs that run ``action`` during the next query, as a request made mid-run would."""

    logs: FakeLogs
    action: Callable[[], Awaitable[object]] | None = None

    async def query(
        self, resource_id: str, query: str, *, start: datetime, end: datetime
    ) -> list[Row]:
        action, self.action = self.action, None
        if action is not None:
            await action()
        return await self.logs.query(resource_id, query, start=start, end=end)


def _interruptible(harness: RollupHarness) -> InterruptedLogs:
    logs = InterruptedLogs(harness.logs)
    harness.service = UsageRollupService(
        harness.rollups,
        gateway_repository=harness.gateways,
        entitlement_repository=harness.entitlements,
        directory_repository=harness.directory,
        logs=logs,
        telemetry=None,
        tenant_id=TENANT,
        backfill_max_days=10,
        clock=lambda: NOW,
        owner_id="rollup-interrupted",
    )
    return logs


async def test_a_backfill_requested_during_a_run_is_kept(harness: RollupHarness) -> None:
    await harness.seed()
    harness.logs.calls = [_call(), _call(age=20)]
    await harness.run_until_done()
    logs = _interruptible(harness)
    requested: list[UsageRollupState] = []

    async def request_backfill() -> None:
        actor = Actor(object_id=ALICE, tenant_id=TENANT)
        requested.append(await harness.service.request_backfill(actor, GATEWAY, 30))

    logs.action = request_backfill
    [state] = await harness.service.run_cycle()

    assert requested[0].backfill_status == "running"
    assert state.backfill_status == "running"
    assert state.backfill_from == iso_day(TODAY - timedelta(days=29))
    assert state.backfill_next == iso_day(TODAY - timedelta(days=2))
    assert state.last_success_at == NOW
    state = await harness.run_until_done()
    assert state.data_available_from == iso_day(TODAY - timedelta(days=29))
    assert await harness.total_requests(iso_day(TODAY - timedelta(days=20))) == 1


async def test_a_refresh_requested_during_a_run_keeps_its_cooldown(
    harness: RollupHarness,
) -> None:
    await harness.seed()
    await harness.run_until_done()
    logs = _interruptible(harness)
    actor = Actor(object_id=ALICE, tenant_id=TENANT)
    logs.action = lambda: harness.service.request_refresh(actor, GATEWAY)

    [state] = await harness.service.run_cycle()

    assert state.refresh_requested_at == NOW
    with pytest.raises(TooManyRefreshesError):
        await harness.service.request_refresh(actor, GATEWAY)


async def test_a_shorter_backfill_keeps_a_longer_one_going(harness: RollupHarness) -> None:
    await harness.seed()
    harness.logs.calls = [_call(age=9)]
    [first] = await harness.service.run_cycle()
    assert first.backfill_next == iso_day(TODAY - timedelta(days=9))

    state = await harness.service.request_backfill(
        Actor(object_id=ALICE, tenant_id=TENANT), GATEWAY, 3
    )

    assert state.backfill_from == iso_day(TODAY - timedelta(days=9))
    assert state.backfill_next == iso_day(TODAY - timedelta(days=2))
    await harness.run_until_done()
    assert await harness.total_requests(iso_day(TODAY - timedelta(days=9))) == 1


def test_a_run_keeps_the_outcome_of_enabling_telemetry_meanwhile() -> None:
    before = UsageRollupState(
        id="state", tenant_id=TENANT, gateway_id=GATEWAY, instrumented_apis=["chat"]
    )
    run = before.model_copy(update={"instrumented_apis": ["chat", "embeddings"], "last_rows": 4})
    enabled = before.model_copy(
        update={
            "instrumented_apis": ["tools"],
            "diagnostics_error": "MOSAIC couldn't write the diagnostic for chat",
        }
    )

    merged = merge_run(enabled, before=before, run=run)

    assert merged.instrumented_apis == ["embeddings", "tools"]
    assert merged.diagnostics_error == "MOSAIC couldn't write the diagnostic for chat"
    assert merged.last_rows == 4


def test_a_backfill_requested_during_a_first_run_keeps_its_older_days() -> None:
    before = UsageRollupState(id="state", tenant_id=TENANT, gateway_id=GATEWAY)
    run = before.model_copy(
        update={
            "backfill_from": iso_day(TODAY - timedelta(days=89)),
            "backfill_next": iso_day(TODAY - timedelta(days=9)),
            "backfill_status": "running",
        }
    )
    requested = before.model_copy(
        update={
            "backfill_from": iso_day(TODAY - timedelta(days=6)),
            "backfill_next": iso_day(TODAY - timedelta(days=2)),
            "backfill_status": "running",
        }
    )

    merged = merge_run(requested, before=before, run=run)

    assert (merged.backfill_from, merged.backfill_next, merged.backfill_status) == (
        iso_day(TODAY - timedelta(days=89)),
        iso_day(TODAY - timedelta(days=2)),
        "running",
    )
