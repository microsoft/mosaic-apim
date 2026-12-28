"""Where a self-hosted gateway's calls are counted from, and whether they arrive. See ADR 0044.

A self-hosted gateway sends no resource logs, so MOSAIC counts its calls from the Application
Insights resource it reports to. An administrator names that resource. MOSAIC suggests the one API
Management already sends to, checks that calls and tokens arrive there, and says exactly what to fix
when they don't. It never changes an Application Insights or API Management setting.

A check never stops an administrator from choosing a resource. A role assignment takes minutes to
work, and a gateway nobody has called yet has reported nothing, so a resource that will do can fail
every check today.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal

import structlog

from mosaic_api.domain import (
    ApplicationInsightsId,
    AuditEvent,
    Gateway,
    MosaicModel,
    SelfHostedGateway,
    SelfHostedUsageSource,
    new_id,
    utc_now,
)
from mosaic_api.errors import DomainError, NotFoundError, UpstreamNotFoundError
from mosaic_api.integrations.apim import ApimClient
from mosaic_api.integrations.apim.diagnostics import (
    APPLICATION_INSIGHTS,
    InsightsDiagnostic,
    JsonObject,
    insights_diagnostic,
    monitoring_reader_command,
)
from mosaic_api.integrations.loganalytics import (
    PROBE_HOURS,
    LogQueryAccessError,
    LogsQuery,
    Row,
    runtime_probe_query,
    served_by,
)
from mosaic_api.repositories import GatewayRepository, UsageRollupRepository
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_access import gateway_mutation_scope, publication_lock
from mosaic_api.services.self_hosted import CallsCounted, CountedCalls
from mosaic_api.services.telemetry import (
    CheckStatus,
    ClientFactory,
    RollupStatus,
    TelemetryService,
    published_apis,
    rollup_failing,
)
from mosaic_api.services.usage_rollup import (
    RuntimeSources,
    RuntimeUsageSource,
    UsageRollupService,
)
from mosaic_api.usage_telemetry import RolledUpApi, iso_day

logger = structlog.get_logger()

TOTAL_DAYS = 30
_SETTING_READS = 4

# "waiting" is counted, with nothing published on the gateway yet to count.
RuntimeUsageState = Literal["notCounted", "waiting", "starting", "counted", "failing"]


class InsightsResource(MosaicModel):
    resource_id: str
    name: str


class RuntimeUsageTotals(MosaicModel):
    """What a self-hosted gateway has reported lately. At least this much."""

    days: int
    requests: int
    total_tokens: int
    last_call_at: datetime | None


class RuntimeUsage(MosaicModel):
    """Whether a self-hosted gateway's calls are counted, and what has been."""

    gateway_id: str
    runtime_id: str
    state: RuntimeUsageState
    # Whether this deployment counts usage from telemetry at all.
    can_count: bool
    source: InsightsResource | None
    source_set_at: datetime | None
    history_days: int
    totals: RuntimeUsageTotals | None
    rollup: RollupStatus | None


class RuntimeUsageResources(MosaicModel):
    """The Application Insights resources API Management sends to, or why MOSAIC found none."""

    resources: list[InsightsResource]
    problem: str | None


class RuntimeUsageCheck(MosaicModel):
    id: Literal["access", "calls", "tokens", "sampling"]
    status: CheckStatus
    title: str
    detail: str
    command: str | None = None


class RuntimeUsageChecks(MosaicModel):
    source: InsightsResource
    ready: bool
    checked_at: datetime
    checks: list[RuntimeUsageCheck]


def _resource(resource_id: str) -> InsightsResource:
    parsed = ApplicationInsightsId.parse(resource_id)
    return InsightsResource(resource_id=parsed.canonical, name=parsed.name)


def usage_sources(repository: GatewayRepository) -> RuntimeSources:
    """Every self-hosted gateway whose calls an administrator chose to count."""

    async def read(tenant_id: str) -> list[RuntimeUsageSource]:
        return [
            RuntimeUsageSource(
                runtime_id=runtime.id,
                gateway_id=gateway.id,
                gateway_name=runtime.gateway_name,
                resource_id=runtime.usage_source.resource_id,
                set_at=runtime.usage_source.set_at,
            )
            for gateway in await repository.list_gateways(tenant_id)
            for runtime in await repository.list_self_hosted_gateways(tenant_id, gateway.id)
            if runtime.usage_source is not None
        ]

    return read


def counted_calls(repository: UsageRollupRepository) -> CountedCalls:
    """When a self-hosted gateway last had a call counted, for each API, from a day on.

    A refused call counts too: the gateway was there to refuse it. This reads what's stored even
    after an administrator stops counting the gateway.
    """

    async def read(runtime: SelfHostedGateway, since: datetime) -> dict[str, datetime]:
        latest: dict[str, datetime] = {}
        for summary in await repository.list_summaries(
            runtime.tenant_id,
            period="day",
            start=iso_day(since.astimezone(UTC).date()),
            end=iso_day(utc_now().astimezone(UTC).date()),
            dimensions=["api"],
            gateway_ids=[runtime.parent_gateway_id],
        ):
            if summary.runtime_id != runtime.id:
                continue
            for entry in summary.entries:
                seen, api = entry.metrics.last_seen, entry.key.casefold()
                if seen is not None and (api not in latest or seen > latest[api]):
                    latest[api] = seen
        return latest

    return read


def calls_counted(repository: UsageRollupRepository, *, running: bool) -> CallsCounted:
    """Whether a self-hosted gateway's calls reach MOSAIC now, by the job's last reading of them.

    ``running`` is whether this deployment runs that job. Choosing a resource isn't enough: the job
    may be off, may not have read it yet, or may be failing. Its last finished reading has to have
    started after the choice, because an earlier one read the resource chosen before.
    """

    async def read(runtime: SelfHostedGateway) -> bool:
        source = runtime.usage_source
        if not running or source is None:
            return False
        stored = await repository.get_rollup_state(
            runtime.tenant_id, runtime.parent_gateway_id, runtime.id
        )
        return (
            stored is not None and stored.queried_through is not None
            and stored.queried_through >= source.set_at and not rollup_failing(stored)
        )

    return read


class RuntimeUsageService:
    def __init__(
        self,
        *,
        gateway_repository: GatewayRepository,
        rollup_repository: UsageRollupRepository,
        telemetry: TelemetryService,
        client_factory: ClientFactory,
        logs: LogsQuery | None = None,
        logs_factory: Callable[[Gateway], LogsQuery] | None = None,
        rollups: UsageRollupService | None = None,
        history_days: int,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._gateways = gateway_repository
        self._rollup_repository = rollup_repository
        self._telemetry = telemetry
        self._client_factory = client_factory
        self._logs = logs
        self._logs_factory = logs_factory
        self._rollups = rollups
        self._history_days = history_days
        self._clock = clock

    async def _runtime(
        self, actor: Actor, gateway_id: str, runtime_id: str
    ) -> tuple[Gateway, SelfHostedGateway]:
        gateway = await self._gateways.get_gateway(actor.tenant_id, gateway_id)
        if gateway is None:
            raise NotFoundError("Gateway was not found", details={"id": gateway_id})
        runtime = await self._gateways.get_self_hosted_gateway(actor.tenant_id, runtime_id)
        if runtime is None or runtime.parent_gateway_id != gateway_id:
            raise NotFoundError("The self-hosted gateway was not found on this APIM service.")
        return gateway, runtime

    async def _apis(self, runtime: SelfHostedGateway) -> list[RolledUpApi]:
        published = await published_apis(self._gateways, runtime.tenant_id, now=self._clock())
        return published.self_hosted.get(runtime.id, [])

    # -- what's counted ----------------------------------------------------------------------

    async def status(self, actor: Actor, gateway_id: str, runtime_id: str) -> RuntimeUsage:
        """Read from MOSAIC's own records, so it answers at once."""

        gateway, runtime = await self._runtime(actor, gateway_id, runtime_id)
        return await self._status(gateway, runtime)

    async def _status(self, gateway: Gateway, runtime: SelfHostedGateway) -> RuntimeUsage:
        source = runtime.usage_source
        stored = (
            await self._rollup_repository.get_rollup_state(
                gateway.tenant_id, gateway.id, runtime.id
            )
            if source
            else None
        )
        state: RuntimeUsageState = "notCounted"
        if source is not None and self._rollups is not None:
            if stored is None or stored.last_run_at is None:
                state = "starting" if await self._apis(runtime) else "waiting"
            else:
                state = "failing" if rollup_failing(stored) else "counted"
        return RuntimeUsage(
            gateway_id=gateway.id,
            runtime_id=runtime.id,
            state=state,
            can_count=self._rollups is not None,
            source=_resource(source.resource_id) if source else None,
            source_set_at=source.set_at if source else None,
            history_days=self._history_days,
            totals=await self._totals(gateway, runtime) if source else None,
            rollup=self._telemetry.rollup_status(stored, self._clock()),
        )

    async def _totals(self, gateway: Gateway, runtime: SelfHostedGateway) -> RuntimeUsageTotals:
        today = self._clock().astimezone(UTC).date()
        summaries = await self._rollup_repository.list_summaries(
            gateway.tenant_id,
            period="day",
            start=iso_day(today - timedelta(days=TOTAL_DAYS - 1)),
            end=iso_day(today),
            dimensions=["api"],
            gateway_ids=[gateway.id],
        )
        found = [
            entry.metrics
            for summary in summaries
            if summary.runtime_id == runtime.id
            for entry in summary.entries
        ]
        return RuntimeUsageTotals(
            days=TOTAL_DAYS,
            requests=sum(metrics.requests for metrics in found),
            total_tokens=sum(metrics.total_tokens for metrics in found),
            last_call_at=max(
                (metrics.last_seen for metrics in found if metrics.last_seen), default=None
            ),
        )

    # -- choosing a resource -----------------------------------------------------------------

    async def resources(
        self, actor: Actor, gateway_id: str, runtime_id: str
    ) -> RuntimeUsageResources:
        gateway, runtime = await self._runtime(actor, gateway_id, runtime_id)
        apis = await self._apis(runtime)
        try:
            settings = await self._settings(gateway, [api.api_name for api in apis])
        except DomainError as error:
            return RuntimeUsageResources(
                resources=[],
                problem=f"MOSAIC couldn't read API Management's settings: {error.message}",
            )
        found = {
            item.resource_id.casefold(): item
            for setting in settings.values()
            if setting is not None and setting.resource_id is not None
            for item in [_resource(setting.resource_id)]
        }
        problem = None
        if not found:
            problem = (
                "API Management sends to Application Insights, but doesn't say which resource. "
                "Enter it below."
                if any(settings.values())
                else "API Management has no Application Insights setting, so this gateway sends "
                "its telemetry nowhere. Connect one in API Management first."
            )
        return RuntimeUsageResources(
            resources=sorted(found.values(), key=lambda item: item.name.casefold()),
            problem=problem,
        )

    async def _settings(
        self, gateway: Gateway, apis: Sequence[str]
    ) -> dict[str | None, InsightsDiagnostic | None]:
        """What API Management sends to Application Insights for each API.

        The service's own setting, for All APIs, is under None. An API's setting replaces it.
        """

        client: ApimClient = self._client_factory(gateway.arm_resource())
        slots = asyncio.Semaphore(_SETTING_READS)

        async def read(api_name: str | None) -> JsonObject | None:
            async with slots:
                if api_name is None:
                    return await client.get_diagnostic(APPLICATION_INSIGHTS)
                return await client.get_api_diagnostic(api_name, APPLICATION_INSIGHTS)

        shared, *own = await asyncio.gather(read(None), *(read(name) for name in apis))
        loggers: dict[str, JsonObject | None] = {}
        found: dict[str | None, InsightsDiagnostic | None] = {}
        for name, setting in ((None, shared), *zip(apis, own, strict=True)):
            parsed = insights_diagnostic(setting if setting is not None else shared)
            if parsed is not None and parsed.logger_name is not None:
                if parsed.logger_name not in loggers:
                    loggers[parsed.logger_name] = await client.get_logger(parsed.logger_name)
                parsed = parsed.sent_through(loggers[parsed.logger_name])
            found[name] = parsed
        return found

    async def check(
        self, actor: Actor, gateway_id: str, runtime_id: str, resource_id: str
    ) -> RuntimeUsageChecks:
        """Whether MOSAIC could count this gateway from a resource. Changes nothing."""

        gateway, runtime = await self._runtime(actor, gateway_id, runtime_id)
        resource = _resource(resource_id)
        apis = await self._apis(runtime)
        settings, probe = await asyncio.gather(
            self._known_settings(gateway, [api.api_name for api in apis]),
            self._probe(gateway, runtime, resource),
        )
        access, rows = probe
        checks = [access]
        if rows is not None:
            by_source = {str(row.get("source")): row for row in rows}
            calls = by_source.get("calls", {})
            arrived = int(calls.get("rows") or 0)
            checks.append(self._calls_check(resource, apis, settings, arrived))
            if any(api.is_llm for api in apis):
                metered = int(by_source.get("tokens", {}).get("rows") or 0)
                checks.append(self._tokens_check(settings, arrived, metered))
            checks.append(self._sampling_check(arrived, int(calls.get("sampled") or 0)))
        return RuntimeUsageChecks(
            source=resource,
            ready=all(item.status == "ok" for item in checks),
            checked_at=self._clock(),
            checks=checks,
        )

    async def _known_settings(
        self, gateway: Gateway, apis: Sequence[str]
    ) -> list[InsightsDiagnostic | None] | None:
        """Each API's setting, or the service's while the gateway serves none. None if unread."""

        try:
            found = await self._settings(gateway, apis)
        except DomainError:
            return None
        return [found[name] for name in apis] if apis else [found[None]]

    async def _probe(
        self, gateway: Gateway, runtime: SelfHostedGateway, resource: InsightsResource
    ) -> tuple[RuntimeUsageCheck, list[Row] | None]:
        now = self._clock()
        logs = self._logs_factory(gateway) if self._logs_factory else self._logs
        if logs is None:
            return (
                RuntimeUsageCheck(
                    id="access",
                    status="unknown",
                    title="MOSAIC can't check this resource",
                    detail="This deployment doesn't read gateway telemetry.",
                ),
                None,
            )
        try:
            rows = await logs.query(
                resource.resource_id,
                runtime_probe_query(served_by(runtime.parent_gateway_id, runtime.gateway_name)),
                start=now - timedelta(hours=PROBE_HOURS),
                end=now,
            )
        except LogQueryAccessError:
            command = monitoring_reader_command(
                resource.resource_id, await self._telemetry.principal_for(gateway)
            )
            return (
                RuntimeUsageCheck(
                    id="access",
                    status="error",
                    title="MOSAIC can't read it yet",
                    detail=(
                        f"Give MOSAIC's identity Monitoring Reader on {resource.name}. It can take "
                        "a few minutes to work."
                    ),
                    command=(
                        f"az cloud set --name AzureUSGovernment && {command}"
                        if gateway.azure_cloud == "government"
                        else command
                    ),
                ),
                None,
            )
        except UpstreamNotFoundError:
            return (
                RuntimeUsageCheck(
                    id="access",
                    status="error",
                    title="MOSAIC can't find it",
                    detail="Check the resource ID, and that the resource still exists.",
                ),
                None,
            )
        except DomainError as error:
            return (
                RuntimeUsageCheck(
                    id="access",
                    status="unknown",
                    title="MOSAIC couldn't check this resource",
                    detail=error.message,
                ),
                None,
            )
        return (
            RuntimeUsageCheck(
                id="access",
                status="ok",
                title="MOSAIC can read it",
                detail=f"MOSAIC's identity can query {resource.name}.",
            ),
            rows,
        )

    @staticmethod
    def _calls_check(
        resource: InsightsResource,
        apis: Sequence[RolledUpApi],
        settings: Sequence[InsightsDiagnostic | None] | None,
        arrived: int,
    ) -> RuntimeUsageCheck:
        problem: str | None = None
        for setting in settings or ():
            if setting is None:
                problem = (
                    "API Management has no Application Insights setting for some of this gateway's "
                    "APIs. Connect one, for All APIs or for each API."
                )
            elif (
                setting.resource_id is not None
                and setting.resource_id.casefold() != resource.resource_id.casefold()
            ):
                other = _resource(setting.resource_id).name
                problem = f"API Management sends this gateway's telemetry to {other} instead."
            elif not setting.keeps_traces:
                problem = (
                    "API Management's Application Insights setting keeps only errors. Set its "
                    "verbosity to Information."
                )
            if problem is not None:
                break
        if problem is None and arrived:
            return RuntimeUsageCheck(
                id="calls",
                status="ok",
                title="Calls are arriving",
                detail=f"This gateway reported calls in the last {PROBE_HOURS} hours.",
            )
        if problem is None:
            problem = (
                "Nothing is published on this gateway yet."
                if not apis
                else f"None arrived in the last {PROBE_HOURS} hours. If the gateway was called, "
                "what's published on it may be older than usage reporting: close it, apply, and "
                "prove it again."
            )
        return RuntimeUsageCheck(
            id="calls",
            status="warning",
            title="Some calls may not arrive" if arrived else "No calls have arrived yet",
            detail=problem,
        )

    @staticmethod
    def _tokens_check(
        settings: Sequence[InsightsDiagnostic | None] | None, arrived: int, metered: int
    ) -> RuntimeUsageCheck:
        silent = any(setting is not None and not setting.metrics for setting in settings or ())
        if metered and not silent:
            return RuntimeUsageCheck(
                id="tokens",
                status="ok",
                title="Token counts are arriving",
                detail=f"This gateway reported tokens in the last {PROBE_HOURS} hours.",
            )
        if silent:
            detail = (
                'API Management\'s Application Insights setting needs "metrics": true. Without it, '
                "calls count but their tokens and cost don't."
            )
        elif arrived:
            detail = (
                "Calls arrive without them, so tokens and cost aren't counted. In Application "
                "Insights, turn on custom metrics with dimensions."
            )
        else:
            detail = "They arrive with the first model call."
        return RuntimeUsageCheck(
            id="tokens",
            status="warning",
            title="Some token counts may not arrive"
            if metered
            else "No token counts have arrived yet",
            detail=detail,
        )

    @staticmethod
    def _sampling_check(arrived: int, sampled: int) -> RuntimeUsageCheck:
        if sampled:
            return RuntimeUsageCheck(
                id="sampling",
                status="warning",
                title="Application Insights drops some calls",
                detail="Set its data sampling to 100%. MOSAIC doesn't guess what was dropped.",
            )
        if not arrived:
            return RuntimeUsageCheck(
                id="sampling",
                status="unknown",
                title="Sampling isn't known yet",
                detail="MOSAIC can tell once calls arrive.",
            )
        return RuntimeUsageCheck(
            id="sampling",
            status="ok",
            title="Application Insights keeps every call it gets",
            detail="Nothing was sampled out.",
        )

    async def count(
        self, actor: Actor, gateway_id: str, runtime_id: str, resource_id: str
    ) -> RuntimeUsage:
        """Count a self-hosted gateway's calls from a resource, as far back as MOSAIC reads."""

        resource = _resource(resource_id)
        gateway, saved, before = await self._save(
            actor,
            gateway_id,
            runtime_id,
            SelfHostedUsageSource(resource_id=resource.resource_id, set_at=self._clock()),
            "gateway.runtimeUsageSourceSet",
        )
        changed = before is None or before.casefold() != resource.resource_id.casefold()
        if self._rollups is not None and changed:
            await self._rollups.read_runtime_again(gateway, saved.id)
        return await self._status(gateway, saved)

    async def stop(self, actor: Actor, gateway_id: str, runtime_id: str) -> RuntimeUsage:
        """Stop counting. What was counted already stays in every report."""

        gateway, saved, _ = await self._save(
            actor, gateway_id, runtime_id, None, "gateway.runtimeUsageSourceCleared"
        )
        if self._rollups is not None:
            await self._rollups.stop_runtime(actor.tenant_id, gateway.id, saved.id)
        return await self._status(gateway, saved)

    async def _save(
        self,
        actor: Actor,
        gateway_id: str,
        runtime_id: str,
        source: SelfHostedUsageSource | None,
        action: str,
    ) -> tuple[Gateway, SelfHostedGateway, str | None]:
        async with publication_lock(
            self._gateways, actor.tenant_id, gateway_mutation_scope(gateway_id)
        ):
            gateway, runtime = await self._runtime(actor, gateway_id, runtime_id)
            before = runtime.usage_source.resource_id if runtime.usage_source else None
            saved = runtime.model_copy(update={"usage_source": source})
            await self._gateways.save_self_hosted_gateway(
                saved,
                AuditEvent(
                    id=new_id("audit"),
                    tenant_id=actor.tenant_id,
                    action=action,
                    resource_type="gateway",
                    resource_id=gateway.id,
                    actor_object_id=actor.object_id,
                    details={
                        "runtimeId": runtime.id,
                        "resourceId": source.resource_id if source else None,
                        "previousResourceId": before,
                    },
                ),
            )
        return gateway, saved, before
