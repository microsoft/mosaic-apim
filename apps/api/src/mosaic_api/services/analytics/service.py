"""Administrator analytics over MOSAIC's usage rollups. See ADR 0019.

Every report reads the ``usage-rollups`` container and never Log Analytics, so a request costs a
few Cosmos reads however much traffic the gateways carry. Breakdowns read whole months from monthly
summaries and the days either side from daily ones, so a long range reads few items.
"""

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from mosaic_api.domain import EntitlementSubjectKind, utc_now
from mosaic_api.errors import ConflictError, NotFoundError
from mosaic_api.integrations.graph import DirectoryLookup
from mosaic_api.observed import ObservedModelDeployment
from mosaic_api.pricing import month_first, month_last
from mosaic_api.repositories import (
    CostCenterRepository,
    DirectoryRepository,
    EntitlementRepository,
    EnvironmentRepository,
    GatewayRepository,
    ModelEndpointRepository,
    UsageRollupRepository,
)
from mosaic_api.role_budgets import BudgetPeriod, PeriodUse, PersonUse, period_start
from mosaic_api.services.analytics.consumers import consumers_report
from mosaic_api.services.analytics.cost import CostBook, CostTally, changed_months
from mosaic_api.services.analytics.cost_report import (
    chargeback_columns,
    chargeback_rows,
    cost_report,
    spend_report,
)
from mosaic_api.services.analytics.export import COLUMNS, REPORT_FOR, filename, table, to_csv
from mosaic_api.services.analytics.limits import (
    HygieneInputs,
    LimitInputs,
    grant_links,
    hygiene_report,
    limited,
    limits_report,
)
from mosaic_api.services.analytics.models import (
    AnalyticsConsumers,
    AnalyticsCost,
    AnalyticsCostSummary,
    AnalyticsDataSource,
    AnalyticsFilters,
    AnalyticsGatewayHealth,
    AnalyticsHygiene,
    AnalyticsLimits,
    AnalyticsModels,
    AnalyticsOverview,
    AnalyticsReliability,
    AnalyticsReport,
    AnalyticsSpend,
    AnalyticsStatus,
    AnalyticsTags,
    AnalyticsUnattributed,
    BudgetSpend,
    ExportView,
)
from mosaic_api.services.analytics.rows import entries
from mosaic_api.services.analytics.scope import (
    NameCache,
    Scope,
    build_grants,
    is_application,
    resolve_gateways,
    resolve_resource,
)
from mosaic_api.services.analytics.tags import tags_report
from mosaic_api.services.analytics.views import (
    DENIAL_ROWS,
    ROW_LIMIT,
    Context,
    DeploymentInfo,
    deployment_model,
    lag_minutes,
    models_report,
    overview,
    reliability,
    resolved_caller,
    unattributed_report,
    within,
)
from mosaic_api.services.analytics.window import (
    Coverage,
    Window,
    add_months,
    coverage_of,
    resolve_window,
    split_months,
)
from mosaic_api.services.cost_centers import load_book
from mosaic_api.services.directory import Actor
from mosaic_api.services.environments import load_environment_catalog
from mosaic_api.services.model_access import with_inherited_limits
from mosaic_api.services.pricing import PricingService
from mosaic_api.services.tags import load_tags
from mosaic_api.services.telemetry import PublishedApis, published_apis, rollup_failing
from mosaic_api.services.usage import (
    UsageFreshness,
    current_window,
    quota_definitions,
    usage_freshness,
)
from mosaic_api.services.usage_rollup import UsageRollupService
from mosaic_api.tags import TagDefinition
from mosaic_api.usage_telemetry import (
    RolledUpApi,
    SummaryDimension,
    SummaryPeriod,
    UsageFact,
    UsageMetrics,
    UsageRollupState,
    UsageSummary,
    UsageSummaryEntry,
    period_bucket,
    reporting_states,
    served_since,
)

# An export keeps this many rows of each list, where the console keeps ROW_LIMIT.
EXPORT_LIMIT = 10_000
# Callers MOSAIC has no record of are looked up in the directory, at most this many a request.
NAME_LOOKUPS = 200
# Judging people against their own budgets needs to know which callers are people, so it looks up
# far more. What it finds is kept apart from the names, for a day and for this many callers, so each
# check gets further through a large estate instead of looking up the same callers again.
PERSON_LOOKUPS = 5_000
PERSON_CACHE = 100_000
PERSON_TTL_SECONDS = 86_400
# A grant is only judged unused while its gateway's figures are at most this old.
STALE_AFTER = timedelta(days=1)

NOT_CONFIGURED = (
    "This deployment doesn't read gateway telemetry, so MOSAIC has no measured usage to show. "
    "Set MOSAIC_USAGE_SOURCE to rollups to turn it on."
)
NO_GATEWAYS = (
    "No gateway in scope has a model API, model pool, or MCP server MOSAIC governs, so there are "
    "no calls to report."
)
PENDING = (
    "MOSAIC hasn't rolled up any gateway telemetry yet. Figures appear after the first rollup, "
    "which runs every {minutes} minutes."
)
SUBJECT_NOTE = (
    "The subject filter narrows people, applications, groups and grants. Totals, models and APIs "
    "still count every caller."
)
COST_CENTER_NOTE = (
    "The cost center filter counts only calls through grants charged to it, with each grant's "
    "calls counted against the API it grants. Refusals, unattributed calls, client "
    "applications, reserved capacity nobody called, and figures by the hour belong to no grant, "
    "so they're left out."
)
# Figures a cost-center filter keeps as they're rolled up: they're kept per grant. The on-behalf
# figures are kept per application's model grant, so they follow that grant's cost center. The tags
# read from a token are kept per grant too.
_GRANT_LINKED: frozenset[SummaryDimension] = frozenset(
    {"grant", "grantCaller", "onBehalf", "onBehalfUnresolved", "tag"}
)
# Figures kept per API, which a cost-center filter rebuilds from its grants' figures.
_FROM_GRANTS: frozenset[SummaryDimension] = frozenset({"total", "api", "model", "deployment"})
TAG_NOTE = (
    "The tag filter counts only calls through grants the tag has that value on, with each grant's "
    "calls counted against the API it grants. Refusals, unattributed calls, client applications, "
    "reserved capacity nobody called, and figures by the hour carry no tag, so they're left out."
)
CLAIM_TAG_NOTE = (
    "The tag filter counts only calls that recorded that value. MOSAIC keeps it for each grant, "
    "never for a person, so members of a security group aren't named here. Refusals, unattributed "
    "calls, client applications, reserved capacity nobody called, busiest minutes, and figures by "
    "the hour carry no tag, so they're left out."
)
SELF_HOSTED_TAG_NOTE = (
    "A self-hosted gateway reports tokens for a grant, not for each call. So its calls count here, "
    "but its tokens and cost are left out."
)
TAG_FILTER_IGNORED_NOTE = (
    "A tag read from the token belongs to calls, not to grants, so this page isn't filtered by it."
)
HOURS_NOTE = (
    "Breakdowns cover the whole UTC days the last 24 hours touch, because MOSAIC keeps only totals "
    "by the hour."
)
MONTHS_NOTE = "Ranges longer than 92 days are shown by whole calendar month."
MAY_MISS_NOTE = (
    "“At least” marks figures that include a self-hosted gateway, whose calls can go unreported."
)
NOT_COUNTED_NOTE = (
    "Calls through a self-hosted gateway aren't counted yet. Set up its usage reporting on its "
    "page under Gateways."
)
NOT_READ_NOTE = (
    "MOSAIC couldn't read a self-hosted gateway's latest calls. Its page under Gateways says why."
)
HYGIENE_NOTE = "Access hygiene always covers the last 30 days, whatever range is chosen."
NO_PRICES = "This deployment has no price list, so MOSAIC can't put a cost on usage."

Reader = Callable[..., Awaitable[AnalyticsReport]]


def _with_past_members(api: RolledUpApi, remembered: RolledUpApi | None) -> RolledUpApi:
    """A governed pool's API with the members its rollups remember, so their calls keep a price."""

    if api.kind != "pool" or remembered is None or not remembered.members:
        return api
    current = {member.deployment_key.casefold() for member in api.members}
    past = [
        member for member in remembered.members if member.deployment_key.casefold() not in current
    ]
    return api.model_copy(update={"members": [*api.members, *past]}) if past else api


def _deployment_split(api: RolledUpApi, metrics: UsageMetrics) -> list[tuple[str, UsageMetrics]]:
    """A grant's calls by the deployment that served them, keyed as the deployment figures are.

    A pool's calls MOSAIC couldn't place on a member reach no deployment it can name. A grant's
    peak covers the whole pool, so it says nothing of any one member's.
    """

    if api.kind != "pool":
        key = api.deployment_key
        return [(key, metrics)] if key else []
    return [
        (
            key,
            UsageMetrics(
                requests=usage.requests,
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                total_tokens=usage.total_tokens,
                best_effort=metrics.best_effort,
                peaks_unknown=True,
            ),
        )
        for key, usage in sorted((metrics.members or {}).items())
    ]


def _best_effort_apis(
    published: PublishedApis, states: Sequence[UsageRollupState], since: date | None
) -> dict[tuple[str, str], UsageRollupState | None]:
    """The APIs whose figures from ``since`` on may be missing calls, and what reports them.

    That's what self-hosted gateways serve now, and what they served until some day in that range.
    An API unpublished or moved to a managed gateway before it has nothing missing.
    """

    by_runtime = {state.runtime_id: state for state in states}
    found: dict[tuple[str, str], UsageRollupState | None] = {}
    for runtime_id, apis in published.self_hosted.items():
        state = by_runtime.get(runtime_id)
        for api in apis:
            found[(published.runtime_gateways[runtime_id], api.api_name)] = (
                state if state is not None and state.stopped_at is None else None
            )
    for state, api, _ in served_since(states, since):
        found.setdefault((state.gateway_id, api.api_name), state)
    return found


def _tag_named(scope: Scope, key: str) -> TagDefinition:
    found = next((tag for tag in scope.tags if tag.key == key), None)
    if found is None:
        raise NotFoundError("No tag has that name", details={"tag": key})
    return found


# The dimensions a tag's figures stand in for, which keep a grant's figures without its callers.
_TAGGED_AS: tuple[Literal["grant", "grantCaller"], ...] = ("grant", "grantCaller")


def _with_tag(
    summary: UsageSummary, dimension: Literal["grant", "grantCaller"], key: str, value: str
) -> UsageSummary:
    """A ``tag`` summary's figures for one value, as the same grants' own figures would be kept.

    Except their peaks, which the rollup keeps for a grant and not for a value.
    """

    ending = f"|{key}|{value}"
    return summary.model_copy(
        update={
            "dimension": dimension,
            "entries": [
                entry.model_copy(
                    update={
                        "key": entry.key.removesuffix(ending)
                        + ("|" if dimension == "grantCaller" else ""),
                        "metrics": entry.metrics.model_copy(update={"peaks_unknown": True}),
                    }
                )
                for entry in summary.entries
                if entry.key.endswith(ending)
            ],
        }
    )


def _day(value: date) -> str:
    return f"{value.day} {value:%B %Y}"


async def _nothing() -> list[UsageSummary]:
    return []


class AnalyticsService:
    def __init__(
        self,
        repository: UsageRollupRepository,
        *,
        gateway_repository: GatewayRepository,
        entitlement_repository: EntitlementRepository,
        directory_repository: DirectoryRepository,
        environment_repository: EnvironmentRepository | None = None,
        endpoint_repository: ModelEndpointRepository | None = None,
        rollups: UsageRollupService | None = None,
        directory_lookup: DirectoryLookup | None = None,
        pricing: PricingService | None = None,
        configured: bool = True,
        interval_seconds: int = 900,
        retention_days: int = 400,
        clock: Callable[[], datetime] = utc_now,
        cost_center_repository: CostCenterRepository | None = None,
    ) -> None:
        self._repository = repository
        self._cost_centers = cost_center_repository
        self._gateways = gateway_repository
        self._entitlements = entitlement_repository
        self._directory = directory_repository
        self._environments = environment_repository
        self._endpoints = endpoint_repository
        self._rollups = rollups
        self._names = NameCache(directory_lookup)
        self._people = NameCache(
            directory_lookup, ttl_seconds=PERSON_TTL_SECONDS, max_entries=PERSON_CACHE
        )
        self._pricing = pricing
        self._configured = configured
        self._interval = timedelta(seconds=interval_seconds)
        self._retention_days = retention_days
        self._clock = clock

    @property
    def _source(self) -> AnalyticsDataSource:
        return "logAnalytics" if self._configured else "notConfigured"

    # -- what a request may see -------------------------------------------------------------

    async def _scope(
        self,
        actor: Actor,
        filters: AnalyticsFilters,
        *,
        grants: bool = True,
        since: date | None = None,
    ) -> Scope:
        """What a request may see. ``since`` is the first day its figures can come from."""

        tenant = actor.tenant_id
        gateways, catalog, published, states, runtime_states = await asyncio.gather(
            self._gateways.list_gateways(tenant),
            load_environment_catalog(self._environments, tenant),
            published_apis(self._gateways, tenant, now=self._clock()),
            self._repository.list_rollup_states(tenant),
            self._repository.list_runtime_rollup_states(tenant),
        )
        all_gateways = {gateway.id: gateway for gateway in gateways}
        selected, gateway_ids = resolve_gateways(filters, all_gateways, catalog)
        if filters.azure_cloud is not None:
            historical = {
                state.gateway_id
                for state in (*states, *runtime_states)
                if state.azure_cloud == filters.azure_cloud and state.gateway_id not in all_gateways
            }
            if filters.gateway_id is None and filters.environment is None:
                gateway_ids = sorted(set(gateway_ids or []) | historical)
        governed = published.managed
        self_hosted = published.self_hosted_by_gateway()
        # APIs a gateway no longer has are still named from what its rollups remember.
        apis: dict[tuple[str, str], RolledUpApi] = {}
        for state in (*runtime_states, *states):
            for api in state.apis:
                apis[(state.gateway_id, api.api_name)] = api
        published_now = self_hosted | {
            (gateway_id, api.api_name): api
            for gateway_id, found in governed.items()
            for api in found
        }
        for name, api in published_now.items():
            remembered = apis.get(name)
            apis[name] = _with_past_members(api.with_publication_history(remembered), remembered)
        allowed_apis: set[tuple[str, str]] | None = None
        resource_ids: set[str] | None = None
        if filters.resource_id is not None:
            allowed_apis, resource_ids = resolve_resource(filters.resource_id, apis)
            reached = {gateway_id for gateway_id, _ in allowed_apis}
            gateway_ids = sorted(reached if gateway_ids is None else reached & set(gateway_ids))
            selected = {key: gateway for key, gateway in selected.items() if key in reached}
        scope = Scope(
            tenant_id=tenant,
            filters=filters,
            all_gateways=all_gateways,
            gateways=selected,
            gateway_ids=gateway_ids,
            states=reporting_states(states, runtime_states),
            best_effort_apis=_best_effort_apis(published, runtime_states, since),
            self_hosted=frozenset(self_hosted),
            governed=governed,
            apis=apis,
            allowed_apis=allowed_apis,
            resource_ids=resource_ids,
            environments={item.key: item.display_name for item in catalog.environments},
            grants={},
            links_by_entitlement={},
            entitlements={},
            principals_by_object={},
            principals_by_id={},
            principals_by_app={},
            groups={},
            subject_names={},
        )
        # A cost center's or a tag's figures are its grants' figures, so either filter needs them.
        if grants or filters.cost_center_id is not None or filters.tag is not None:
            await self._add_grants(scope)
        if filters.tag is not None:
            key, _, scope.tag_value = filters.tag.partition(":")
            scope.tag = _tag_named(scope, key)
        return scope

    async def _add_grants(self, scope: Scope) -> None:
        tenant = scope.tenant_id
        records, entitlements, principals, groups, book, tags = await asyncio.gather(
            self._repository.list_attribution_records(tenant),
            self._entitlements.list_entitlements(tenant),
            self._directory.list_principals(tenant),
            self._directory.list_groups(tenant),
            load_book(self._cost_centers, tenant),
            load_tags(self._cost_centers, tenant),
        )
        scope.tags = tags.definitions if tags is not None else []
        scope.cost_centers = {key: value.ref() for key, value in book.by_id.items()}
        wanted = scope.filters.cost_center_id
        if (
            wanted is not None
            and wanted not in scope.cost_centers
            and not any(record.cost_center_id == wanted for record in records)
        ):
            raise NotFoundError("No cost center has that ID", details={"costCenterId": wanted})
        scope.principals_by_id = {principal.id: principal for principal in principals}
        scope.principals_by_object = {
            principal.object_id.casefold(): principal for principal in principals
        }
        scope.principals_by_app = {
            principal.detail.casefold(): principal
            for principal in principals
            if is_application(principal) and principal.detail
        }
        scope.groups = {group.id: group for group in groups}
        # Limits a grant takes from its cost center count as its own, as the gateway applies them.
        scope.entitlements = {
            entitlement.id: with_inherited_limits(entitlement, book) for entitlement in entitlements
        }
        scope.grants = build_grants(records, entitlements, scope.principals_by_id, scope.groups)
        links: dict[str, set[str]] = defaultdict(set)
        names: dict[str, str] = {}
        for key, grant in scope.grants.items():
            if grant.entitlement_id:
                links[grant.entitlement_id].add(key)
            if grant.subject_object_id and grant.subject_name:
                names.setdefault(grant.subject_object_id, grant.subject_name)
        scope.links_by_entitlement = dict(links)
        scope.subject_names = names

    async def _name(
        self, scope: Scope, summaries: Iterable[UsageSummary], *, people: bool = False
    ) -> None:
        """Look up callers MOSAIC has no record of, busiest first.

        A name kept from a past grant is enough to show a caller, but doesn't say what they are.
        With ``people``, those callers are looked up too.
        """

        calls: dict[str, int] = defaultdict(int)
        for summary in summaries:
            if (
                summary.azure_cloud == "government"
                or scope.gateway_cloud(summary.gateway_id) == "government"
            ):
                # Unmapped Government identities are not commercial directory identities.
                continue
            if summary.dimension not in {"grantCaller", "denial", "onBehalf"}:
                continue
            for entry in summary.entries:
                if summary.dimension == "grantCaller":
                    callers = [entry.key.rpartition("|")[2]]
                elif summary.dimension == "denial":
                    callers = [[*entry.key.split("|", 3), "", ""][1]]
                else:
                    # The application that called the model, and the person it called for.
                    callers = entry.key.rsplit("|", 3)[1:3]
                for caller in callers:
                    folded = caller.casefold()
                    if (
                        folded
                        and folded not in scope.principals_by_object
                        and (people or folded not in scope.subject_names)
                    ):
                        calls[folded] += entry.metrics.requests
        if calls:
            ordered = sorted(calls, key=lambda object_id: (-calls[object_id], object_id))
            scope.directory = await (
                self._people.resolve(ordered, limit=PERSON_LOOKUPS)
                if people
                else self._names.resolve(ordered, limit=NAME_LOOKUPS)
            )

    async def _name_models(
        self,
        scope: Scope,
        summaries: Iterable[UsageSummary],
        observed: dict[str, DeploymentInfo] | None = None,
    ) -> None:
        """Name the model of calls whose LLM log named none, from what MOSAIC knows of the API."""

        unnamed = {
            (summary.gateway_id, entry.key.rpartition("|")[2])
            for summary in summaries
            if summary.dimension == "model"
            for entry in summary.entries
            if not entry.key.rpartition("|")[0]
        }
        if not unnamed:
            return
        known = observed if observed is not None else await self._deployments(scope)
        for gateway_id, api_name in unnamed:
            model = deployment_model(scope.apis.get((gateway_id, api_name)), known)
            if model:
                scope.models[(gateway_id, api_name)] = model

    # -- reading summaries ------------------------------------------------------------------

    def _horizon(self, window: Window) -> date | None:
        """The first day MOSAIC still keeps daily figures for, when a window is read by day."""

        if window.granularity == "month":
            return None
        return window.today - timedelta(days=self._retention_days - 1)

    def _span(self, window: Window) -> tuple[date, date]:
        horizon = self._horizon(window)
        first = window.first_day if horizon is None else max(window.first_day, horizon)
        return first, window.last_day

    async def _read(
        self,
        scope: Scope,
        period: SummaryPeriod,
        first: date,
        last: date,
        dimensions: Sequence[SummaryDimension],
    ) -> list[UsageSummary]:
        if first > last or (scope.gateway_ids is not None and not scope.gateway_ids):
            return []
        if scope.by_grant:
            return await self._read_by_grant(scope, period, first, last, dimensions)
        return await self._repository.list_summaries(
            scope.tenant_id,
            period=period,
            start=first.isoformat(),
            end=last.isoformat(),
            dimensions=list(dimensions),
            gateway_ids=scope.gateway_ids,
        )

    async def _read_by_grant(
        self,
        scope: Scope,
        period: SummaryPeriod,
        first: date,
        last: date,
        dimensions: Sequence[SummaryDimension],
    ) -> list[UsageSummary]:
        """One cost center's or tag value's figures: only what the grants in scope carried.

        The rollups keep totals, APIs, models and deployments by API rather than by grant, so
        those are rebuilt from the grants' figures, each grant counted against the API it grants.
        Refusals, unattributed calls and client applications belong to no grant, so there are none.

        A tag from the token is kept for each grant without its callers, so its figures name only
        the subjects of direct grants, and no person an MCP server called models for.
        """

        kept = [dimension for dimension in dimensions if dimension in _GRANT_LINKED]
        rebuilt = [dimension for dimension in dimensions if dimension in _FROM_GRANTS]
        read: list[SummaryDimension] = [*kept]
        if rebuilt and "grant" not in read:
            read.append("grant")
        if not read:
            return []
        if (claim := scope.claim_tag) is not None:
            read = ["tag"]
        summaries = await self._repository.list_summaries(
            scope.tenant_id,
            period=period,
            start=first.isoformat(),
            end=last.isoformat(),
            dimensions=read,
            gateway_ids=scope.gateway_ids,
        )
        if claim is not None:
            summaries = [
                _with_tag(summary, dimension, claim.key, scope.tag_value)
                for summary in summaries
                for dimension in _TAGGED_AS
            ]
        found = [summary for summary in summaries if summary.dimension in kept]
        if rebuilt:
            # A pool's API calls several models, so its grants are named from what MOSAIC
            # observed of the deployments that served them.
            observed = (
                await self._deployments(scope)
                if "model" in rebuilt and any(api.kind == "pool" for api in scope.apis.values())
                else {}
            )
            found.extend(
                self._from_grants(
                    scope,
                    [summary for summary in summaries if summary.dimension == "grant"],
                    rebuilt,
                    observed,
                )
            )
        return found

    def _from_grants(
        self,
        scope: Scope,
        grants: Sequence[UsageSummary],
        dimensions: Sequence[SummaryDimension],
        observed: dict[str, DeploymentInfo] | None = None,
    ) -> list[UsageSummary]:
        groups: dict[tuple[SummaryPeriod, str, str, SummaryDimension], dict[str, UsageMetrics]]
        groups = defaultdict(lambda: defaultdict(UsageMetrics))
        for summary, entry in entries(grants, scope, "grant"):
            base = (summary.period, summary.period_start, summary.gateway_id)
            if "total" in dimensions:
                groups[(*base, "total")][""].add(entry.metrics)
            grant = scope.grants.get(entry.key)
            api = scope.grant_api(summary.gateway_id, grant)
            if api is None:
                continue
            if "api" in dimensions:
                groups[(*base, "api")][api.api_name].add(entry.metrics)
            if "deployment" in dimensions:
                for key, usage in _deployment_split(api, entry.metrics):
                    groups[(*base, "deployment")][key].add(usage)
            if "model" in dimensions and api.kind == "model":
                # A grant's figures name no model, so they count under the one MOSAIC knows the
                # API calls, as any call whose LLM log named none does.
                groups[(*base, "model")][f"|{api.api_name}"].add(entry.metrics)
            elif "model" in dimensions and api.kind == "pool":
                # A pool grant is one of the pool's models, whichever member served it: the model
                # those members run, else the pool model granted, else none MOSAIC can name.
                served = ((observed or {}).get(key) for key in entry.metrics.members or {})
                named = (info.model_name for info in served if info and info.model_name)
                model = next(named, None) or (grant.resource_name if grant else None) or ""
                groups[(*base, "model")][f"{model.casefold()}|{api.api_name}"].add(entry.metrics)
        return [
            UsageSummary(
                id=f"costcenter-{dimension}-{gateway_id}-{period}-{period_start}",
                tenant_id=scope.tenant_id,
                period=period,
                period_start=period_start,
                bucket=period_bucket(period, period_start),
                gateway_id=gateway_id,
                azure_cloud=scope.gateway_cloud(gateway_id) or "commercial",
                dimension=dimension,
                entries=[
                    UsageSummaryEntry(key=key, metrics=metrics)
                    for key, metrics in sorted(values.items())
                ],
            )
            for (period, period_start, gateway_id, dimension), values in sorted(groups.items())
        ]

    async def _breakdown(
        self,
        scope: Scope,
        window: Window,
        dimensions: Sequence[SummaryDimension],
        costs: CostBook | None = None,
    ) -> list[UsageSummary]:
        """A window's summaries for breakdowns: whole months by the month, the rest by day.

        A whole month in which a price changes is read by the day when MOSAIC still keeps its
        days, so each day is priced at its own price.
        """

        first, last = self._span(window)
        if window.granularity == "month":
            return await self._months(scope, first, last, dimensions, costs, window.today)
        months, ranges = split_months(first, last)
        if costs is not None:
            demoted = changed_months(costs.pricer, months)
            ranges = [*ranges, *((month, month_last(month)) for month in sorted(demoted))]
            months = [month for month in months if month not in demoted]
        reads = [self._read(scope, "day", start, end, dimensions) for start, end in ranges]
        if months:
            reads.append(self._read(scope, "month", months[0], months[-1], dimensions))
        return [
            summary
            for part in await asyncio.gather(*reads)
            for summary in part
            if summary.period == "day" or date.fromisoformat(summary.period_start) in months
        ]

    async def _months(
        self,
        scope: Scope,
        first: date,
        last: date,
        dimensions: Sequence[SummaryDimension],
        costs: CostBook | None,
        today: date,
    ) -> list[UsageSummary]:
        """Whole months, except those with a price change whose days MOSAIC still keeps."""

        months: list[date] = []
        cursor = first
        while cursor <= last:
            months.append(cursor)
            cursor = add_months(cursor, 1)
        kept = today - timedelta(days=self._retention_days - 1)
        demoted = (
            {month for month in changed_months(costs.pricer, months) if month >= kept}
            if costs is not None
            else set()
        )
        reads = [self._read(scope, "month", first, last, dimensions)]
        reads.extend(
            self._read(scope, "day", month, month_last(month), dimensions)
            for month in sorted(demoted)
        )
        return [
            summary
            for part in await asyncio.gather(*reads)
            for summary in part
            if summary.period == "day" or date.fromisoformat(summary.period_start) not in demoted
        ]

    async def _priced_read(
        self,
        scope: Scope,
        window: Window,
        first: date,
        last: date,
        dimensions: Sequence[SummaryDimension],
        costs: CostBook | None,
    ) -> list[UsageSummary]:
        """Summaries at the window's own grain, with priced months read by the day."""

        if window.period == "month":
            return await self._months(scope, first, last, dimensions, costs, window.today)
        return await self._read(scope, "day", first, last, dimensions)

    async def _costs(self, scope: Scope, window: Window) -> CostBook | None:
        """What prices this request's usage, or None when this deployment has no price list."""

        if self._pricing is None or not self._configured:
            return None
        endpoint_ids = {
            endpoint_id for api in scope.apis.values() for endpoint_id in api.endpoint_ids()
        }
        pricer = await self._pricing.pricer(scope.tenant_id, endpoint_ids)
        first = min(window.previous_first_day, window.first_day, month_first(window.today))
        provisioned = await self._pricing.provisioned_tokens(
            scope.tenant_id, pricer.provisioned_keys(), first, window.today
        )
        return CostBook(pricer, scope, window.today, provisioned)

    async def _spend(self, scope: Scope, costs: CostBook | None) -> AnalyticsSpend | None:
        if costs is None:
            return None
        today = costs.today
        api = await self._read(scope, "day", month_first(today), today, ["api"])
        coverage = coverage_of(scope.live_states())
        through = min(self._clock(), coverage.through) if coverage is not None else None
        return spend_report(costs, scope, api, today, through)

    async def cost_center_spend(self, tenant_id: str, cost_center_id: str) -> AnalyticsSpend | None:
        """This month's spend and its forecast for one cost center, for background checks.

        The calls its grants carried, priced from MOSAIC's price list, exactly as the Cost tab's
        spend shows them under the cost center filter. Reserved capacity nobody called is no cost
        center's. None when this deployment has no price list.
        """

        actor = Actor(object_id="system:cost-centers", tenant_id=tenant_id)
        filters = AnalyticsFilters(cost_center_id=cost_center_id)
        window = resolve_window(filters, self._clock())
        scope = await self._scope(
            actor, filters, since=min(window.first_day, month_first(window.today))
        )
        return await self._spend(scope, await self._costs(scope, window))

    async def budget_spend(
        self, tenant_id: str, cost_center_ids: Sequence[str], *, organization: bool = True
    ) -> BudgetSpend | None:
        """This month's spend for the organization and for several cost centers, in one read.

        Each cost center's figures are exactly what ``cost_center_spend`` returns for it. The
        organization's are the whole estate's, as the Dashboard shows them: unattributed calls
        and reserved capacity nobody called count there, and nowhere else. One scope, one price
        list, and one read of the month's grant figures serve them all, so the budget check costs
        the same however many budgets there are. None when this deployment has no price list.
        """

        actor = Actor(object_id="system:budgets", tenant_id=tenant_id)
        filters = AnalyticsFilters()
        window = resolve_window(filters, self._clock())
        scope = await self._scope(
            actor, filters, since=min(window.first_day, month_first(window.today))
        )
        costs = await self._costs(scope, window)
        if costs is None:
            return None
        spend = BudgetSpend(organization=await self._spend(scope, costs) if organization else None)
        wanted = list(dict.fromkeys(cost_center_ids))
        if not wanted:
            return spend
        today = costs.today
        coverage = coverage_of(scope.live_states())
        through = min(self._clock(), coverage.through) if coverage is not None else None
        grants = (
            await self._repository.list_summaries(
                scope.tenant_id,
                period="day",
                start=month_first(today).isoformat(),
                end=today.isoformat(),
                dimensions=["grant"],
                gateway_ids=scope.gateway_ids,
            )
            if scope.gateway_ids is None or scope.gateway_ids
            else []
        )
        for cost_center_id in wanted:
            narrowed = replace(scope, filters=replace(filters, cost_center_id=cost_center_id))
            book = CostBook(costs.pricer, narrowed, today, costs.provisioned_tokens)
            api = self._from_grants(narrowed, grants, ["api"])
            spend.cost_centers[cost_center_id] = spend_report(book, narrowed, api, today, through)
        return spend

    async def person_use(
        self, tenant_id: str, cost_center_ids: Sequence[str]
    ) -> dict[str, dict[str, PersonUse]] | None:
        """What each caller used under each cost center, this UTC day, week and month.

        By cost center, then by the caller's object ID in lowercase. The calls are those Analytics
        shows for the caller under the cost center's grants, priced the same way. A key's calls
        count for the person its grant names. Someone whose grant is on a self-hosted gateway is
        here with no use at all, as their calls can go unreported; ``reported`` tells them apart.
        None when this deployment has no price list.
        """

        actor = Actor(object_id="system:budgets", tenant_id=tenant_id)
        filters = AnalyticsFilters()
        now = self._clock()
        window = resolve_window(filters, now)
        starts: dict[BudgetPeriod, date] = {
            "day": period_start("day", now),
            "week": period_start("week", now),
            "month": period_start("month", now),
        }
        scope = await self._scope(actor, filters, since=min(starts.values()))
        costs = await self._costs(scope, window)
        if costs is None:
            return None
        wanted = set(cost_center_ids)
        summaries = await self._read(
            scope, "day", min(starts.values()), window.today, ["grantCaller"]
        )
        relevant: list[UsageSummary] = []
        metrics: dict[tuple[str, str, BudgetPeriod], UsageMetrics] = defaultdict(UsageMetrics)
        tallies: dict[tuple[str, str, BudgetPeriod], CostTally] = defaultdict(CostTally)
        best_effort: set[tuple[str, str, BudgetPeriod]] = set()
        for summary, entry in entries(summaries, scope, "grantCaller"):
            grant_key, _, caller = entry.key.rpartition("|")
            grant = scope.grants.get(grant_key)
            object_id = resolved_caller(scope, grant_key, caller)
            if grant is None or grant.cost_center_id not in wanted or not object_id:
                continue
            day = date.fromisoformat(summary.period_start)
            if not relevant or relevant[-1] is not summary:
                relevant.append(summary)
            for period, start in starts.items():
                if day < start:
                    continue
                key = (str(grant.cost_center_id), object_id.lower(), period)
                metrics[key].add(entry.metrics)
                if summary.runtime_id is not None:
                    best_effort.add(key)
                costs.grant_cost(
                    summary.gateway_id, grant_key, "day", day, entry.metrics, tallies[key]
                )
        await self._name(scope, relevant, people=True)
        # Their figures may be missing calls even when none was reported, as in every report.
        may_miss = {
            (str(grant.cost_center_id), grant.subject_object_id.lower()): grant.subject_kind
            for grant in scope.best_effort_grants().values()
            if grant.subject_object_id
        }
        found: dict[str, dict[str, PersonUse]] = {item: {} for item in wanted}
        for key, used in metrics.items():
            cost_center_id, object_id, period = key
            people = found[cost_center_id]
            if object_id not in people:
                name = scope.caller(object_id)
                people[object_id] = PersonUse(
                    object_id=object_id,
                    name=name.label,
                    detail=name.detail,
                    person=None if name.kind is None else name.kind == "person",
                )
            tally = tallies[key]
            unpriced = tally.unpriced_tokens > 0 or tally.incomplete_usage
            people[object_id].periods[period] = PeriodUse(
                tokens=used.total_tokens or used.prompt_tokens + used.completion_tokens,
                cost=tally.total if tally.total is not None else (None if unpriced else 0.0),
                lower_bound=unpriced,
                best_effort=key in best_effort or (cost_center_id, object_id) in may_miss,
            )
        for (cost_center_id, object_id), kind in may_miss.items():
            # Only a person's own grant: a group's object ID isn't anyone who calls.
            if cost_center_id not in wanted or kind != EntitlementSubjectKind.USER:
                continue
            use = found[cost_center_id].setdefault(
                object_id, PersonUse(object_id=object_id, name="", reported=False)
            )
            for period in starts:
                use.periods.setdefault(period, PeriodUse(best_effort=True))
        return found

    async def _facts(self, scope: Scope, day: date, links: set[str]) -> list[UsageFact]:
        if not links or (scope.gateway_ids is not None and not scope.gateway_ids):
            return []
        return await self._repository.list_facts(
            scope.tenant_id,
            start_day=day.isoformat(),
            end_day=day.isoformat(),
            link_keys=sorted({link.partition(":")[2] for link in links}),
            gateway_ids=scope.gateway_ids,
        )

    async def _deployments(self, scope: Scope) -> dict[str, DeploymentInfo]:
        """What MOSAIC last observed of each deployment a governed model API or pool calls."""

        if self._endpoints is None:
            return {}
        endpoint_ids = sorted(
            {endpoint_id for api in scope.apis.values() for endpoint_id in api.endpoint_ids()}
        )
        if not endpoint_ids:
            return {}
        endpoints = {
            endpoint.id: endpoint
            for endpoint in await self._endpoints.list_endpoints(scope.tenant_id)
        }
        observed = await asyncio.gather(
            *(
                self._endpoints.list_observed_for_endpoint(
                    ObservedModelDeployment,
                    scope.tenant_id,
                    endpoint_id,
                    "observedModelDeployment",
                )
                for endpoint_id in endpoint_ids
                if endpoint_id in endpoints
            )
        )
        found: dict[str, DeploymentInfo] = {}
        for deployments in observed:
            for deployment in deployments:
                endpoint = endpoints.get(deployment.endpoint_id)
                found[f"{deployment.endpoint_id}/{deployment.deployment_name}"] = DeploymentInfo(
                    azure_cloud=endpoint.azure_cloud if endpoint else None,
                    endpoint_name=endpoint.name if endpoint else None,
                    model_name=deployment.model_name,
                    model_format=deployment.model_format,
                    sku_name=deployment.sku_name,
                    sku_capacity=deployment.sku_capacity,
                )
        return found

    # -- what every report carries ----------------------------------------------------------

    def _freshness(self, scope: Scope, now: datetime) -> UsageFreshness:
        # A self-hosted gateway that's no longer counted isn't late. Its figures are just older.
        stopped = [state for state in scope.live_states() if state.stopped_at is not None]
        return usage_freshness(
            [state for state in scope.live_states() if state.stopped_at is None],
            gateways=len(scope.live_gateways()) - len(stopped),
            now=now,
            interval=self._interval,
        )

    def _health(self, scope: Scope, now: datetime) -> list[AnalyticsGatewayHealth]:
        rows: list[AnalyticsGatewayHealth] = []
        for gateway in sorted(scope.gateways.values(), key=lambda item: item.name.casefold()):
            governed = scope.governed.get(gateway.id, [])
            state = scope.states.get(gateway.id) or UsageRollupState(
                id=f"pending-{gateway.id}", tenant_id=gateway.tenant_id, gateway_id=gateway.id
            )
            freshness = usage_freshness(
                [state],
                gateways=1 if governed or (state.runtime_id and state.stopped_at is None) else 0,
                now=now,
                interval=self._interval,
            )
            rows.append(
                AnalyticsGatewayHealth(
                    gateway_id=gateway.id,
                    azure_cloud=gateway.azure_cloud,
                    name=gateway.name,
                    environment=gateway.environment,
                    environment_name=scope.environment_name(gateway.environment),
                    status=freshness.status,
                    governed_apis=len(governed),
                    instrumented_apis=len(
                        {api.api_name for api in governed}.intersection(state.instrumented_apis)
                    ),
                    last_run_at=state.last_run_at,
                    last_success_at=state.last_success_at,
                    queried_through=state.queried_through,
                    lag_minutes=lag_minutes(now, state.queried_through),
                    data_available_from=state.data_available_from,
                    last_error=state.last_error,
                    last_error_at=state.last_error_at,
                    backfill_status=state.backfill_status,
                    backfill_from=state.backfill_from,
                    backfill_next=state.backfill_next,
                    unknown_trace_versions=state.unknown_trace_versions,
                    diagnostics_error=state.diagnostics_error,
                )
            )
        return rows

    def _context(self, scope: Scope, window: Window, now: datetime, *, limit: int) -> Context:
        coverage = coverage_of(scope.live_states())
        freshness = self._freshness(scope, now)
        horizon = self._horizon(window)
        clamped = False
        if horizon is not None and coverage is not None and coverage.first_day < horizon:
            coverage = Coverage(first_day=horizon, through=coverage.through)
            clamped = True
        notes: list[str] = []
        if not self._configured:
            notes.append(NOT_CONFIGURED)
        elif freshness.status == "notLinked" and coverage is None:
            notes.append(NO_GATEWAYS)
        elif coverage is None:
            notes.append(PENDING.format(minutes=freshness.interval_minutes))
        elif coverage.first_start > window.start:
            notes.append(
                f"MOSAIC keeps daily figures for {self._retention_days} days, so this range has "
                f"none before {_day(coverage.first_day)}. Choose 12 months to see older usage by "
                "month."
                if clamped
                else f"MOSAIC has figures from {_day(coverage.first_day)}, so earlier parts of "
                "this range show no data."
            )
        if scope.filters.subject_kind is not None:
            notes.append(SUBJECT_NOTE)
        if scope.filters.cost_center_id is not None:
            notes.append(COST_CENTER_NOTE)
        if scope.tag is not None:
            notes.append(CLAIM_TAG_NOTE if scope.claim_tag is not None else TAG_NOTE)
        if window.granularity == "hour":
            notes.append(HOURS_NOTE)
        elif window.range == "custom" and window.granularity == "month":
            notes.append(MONTHS_NOTE)
        best_effort = scope.best_effort()
        if best_effort:
            if scope.claim_tag is not None:
                notes.append(SELF_HOSTED_TAG_NOTE)
            notes.append(MAY_MISS_NOTE)
            sources = scope.best_effort_sources()
            if any(state is None for state in sources):
                notes.append(NOT_COUNTED_NOTE)
            if any(state is not None and rollup_failing(state) for state in sources):
                notes.append(NOT_READ_NOTE)
        base = {
            "data_source": self._source,
            "generated_at": now,
            "window": window.model(),
            "freshness": freshness,
            "notes": notes,
            "best_effort": best_effort,
        }
        top_limit = limit if limit > ROW_LIMIT else DENIAL_ROWS
        return Context(
            scope=scope,
            window=window,
            coverage=coverage,
            base=base,
            limit=limit,
            top_limit=top_limit,
        )

    async def _prepare(
        self,
        actor: Actor,
        filters: AnalyticsFilters,
        *,
        limit: int,
        grants: bool = True,
        since: date | None = None,
        by_claim: bool = True,
    ) -> tuple[Context, datetime]:
        """What a report is built from. ``by_claim`` is false for one a claim tag can't narrow."""

        now = self._clock()
        window = resolve_window(filters, now)
        # A cost report's month to date can start before the range chosen.
        first = min(window.first_day, month_first(window.today), since or window.first_day)
        scope = await self._scope(actor, filters, grants=grants, since=first)
        ignored = not by_claim and scope.claim_tag is not None
        if ignored:
            scope.tag = None
        context = self._context(scope, window, now, limit=limit)
        if ignored:
            context.notes.append(TAG_FILTER_IGNORED_NOTE)
        return context, now

    # -- reports ----------------------------------------------------------------------------

    async def status(self, actor: Actor) -> AnalyticsStatus:
        now = self._clock()
        scope = await self._scope(actor, AnalyticsFilters(), grants=False)
        return AnalyticsStatus(
            data_source=self._source,
            rollups_enabled=self._rollups is not None,
            generated_at=now,
            freshness=self._freshness(scope, now),
            gateways=self._health(scope, now),
        )

    async def gateway(self, actor: Actor, gateway_id: str) -> AnalyticsGatewayHealth:
        """One gateway's rollup health, as the overview reports it."""

        now = self._clock()
        scope = await self._scope(actor, AnalyticsFilters(gateway_id=gateway_id), grants=False)
        return self._health(scope, now)[0]

    async def refresh(self, actor: Actor) -> AnalyticsStatus:
        """Roll up every gateway now instead of at the next interval."""

        if self._rollups is None:
            raise ConflictError(
                "This deployment doesn't roll up gateway telemetry, so there is nothing to refresh"
            )
        await self._rollups.request_refresh(actor)
        return await self.status(actor)

    async def overview(
        self, actor: Actor, filters: AnalyticsFilters, *, limit: int = ROW_LIMIT
    ) -> AnalyticsOverview:
        context, now = await self._prepare(actor, filters, limit=limit)
        scope, window = context.scope, context.window
        first, last = self._span(window)
        hourly = window.granularity == "hour"
        costs = await self._costs(scope, window)
        # The last 24 hours compare with the 24 before, which the same daily items hold.
        current, previous, breakdown, spend = await asyncio.gather(
            self._priced_read(
                scope,
                window,
                window.previous_first_day if hourly else first,
                last,
                ["api", "model"],
                costs,
            ),
            _nothing()
            if hourly
            else self._priced_read(
                scope,
                window,
                window.previous_first_day,
                window.previous_last_day,
                ["api"],
                costs,
            ),
            self._breakdown(scope, window, ["grantCaller", "unattributed"], costs),
            self._spend(scope, costs),
        )
        await asyncio.gather(self._name(scope, breakdown), self._name_models(scope, current))
        return overview(
            context,
            api=[summary for summary in current if summary.dimension == "api"],
            previous_api=previous,
            models=[
                summary
                for summary in current
                if summary.dimension == "model" and within(summary, first, last)
            ],
            callers=breakdown,
            unattributed=breakdown,
            gateways=self._health(scope, now),
            costs=costs,
            spend=spend,
        )

    async def tags(
        self, actor: Actor, filters: AnalyticsFilters, *, limit: int = ROW_LIMIT
    ) -> AnalyticsTags:
        """The window's linked calls by each value of one tag: the one asked for, or the first."""

        context, _ = await self._prepare(actor, filters, limit=limit, by_claim=False)
        scope = context.scope
        tag = (
            _tag_named(scope, filters.split_by)
            if filters.split_by is not None
            else next(iter(scope.tags), None)
        )
        costs = await self._costs(scope, context.window)
        summaries = (
            await self._breakdown(scope, context.window, ["grant", "tag"], costs)
            if tag is not None
            else []
        )
        return tags_report(context, tag=tag, tags=scope.tags, summaries=summaries, costs=costs)

    async def consumers(
        self, actor: Actor, filters: AnalyticsFilters, *, limit: int = ROW_LIMIT
    ) -> AnalyticsConsumers:
        context, _ = await self._prepare(actor, filters, limit=limit)
        costs = await self._costs(context.scope, context.window)
        summaries = await self._breakdown(
            context.scope,
            context.window,
            ["grantCaller", "clientApp", "onBehalf", "onBehalfUnresolved"],
            costs,
        )
        await self._name(context.scope, summaries)
        return consumers_report(
            context, callers=summaries, clients=summaries, costs=costs, on_behalf=summaries
        )

    async def models(
        self, actor: Actor, filters: AnalyticsFilters, *, limit: int = ROW_LIMIT
    ) -> AnalyticsModels:
        context, _ = await self._prepare(actor, filters, limit=limit, grants=False)
        scope, window = context.scope, context.window
        first, last = self._span(window)
        costs = await self._costs(scope, window)
        # Deployments are read by the day, which is where their hourly peaks are kept.
        summaries, observed = await asyncio.gather(
            self._priced_read(scope, window, first, last, ["api", "model", "deployment"], costs),
            self._deployments(scope),
        )
        await self._name_models(scope, summaries, observed)
        return models_report(
            context,
            api=summaries,
            models=summaries,
            deployments=summaries,
            observed=observed,
            costs=costs,
        )

    async def cost(
        self, actor: Actor, filters: AnalyticsFilters, *, limit: int = ROW_LIMIT
    ) -> AnalyticsCost:
        """What the window's usage cost, this month's spend, and what couldn't be priced."""

        context, now = await self._prepare(actor, filters, limit=limit)
        scope, window = context.scope, context.window
        first, last = self._span(window)
        costs = await self._costs(scope, window)
        if costs is None:
            return AnalyticsCost(
                **context.report(NO_PRICES),
                spend=None,
                cost=AnalyticsCostSummary(total=None),
                trend=[],
                models=[],
                deployments=[],
                consumers=[],
                apis=[],
                priced=False,
            )
        summaries, callers, spend = await asyncio.gather(
            self._priced_read(scope, window, first, last, ["api", "model", "deployment"], costs),
            self._breakdown(scope, window, ["grantCaller"], costs),
            self._spend(scope, costs),
        )
        await asyncio.gather(self._name(scope, callers), self._name_models(scope, summaries))
        return cost_report(
            context,
            api=summaries,
            models=summaries,
            deployments=summaries,
            callers=callers,
            costs=costs,
            spend=spend,
            now=now,
        )

    async def chargeback(
        self, actor: Actor, filters: AnalyticsFilters
    ) -> tuple[AnalyticsReport, list[tuple[str, str]], list[dict[str, Any]]]:
        """Each month's cost by who it's charged to and the model that served it, with its columns.

        Each tag set by hand has a column of its own.
        """

        context, _ = await self._prepare(actor, filters, limit=EXPORT_LIMIT)
        costs = await self._costs(context.scope, context.window)
        report = AnalyticsReport(**context.report())
        columns = chargeback_columns(context.scope.tags)
        if costs is None:
            return report, columns, []
        summaries = await self._breakdown(
            context.scope, context.window, ["grant", "unattributed", "onBehalf"], costs
        )
        await self._name(context.scope, summaries)
        rows = chargeback_rows(
            context, grants=summaries, unattributed=summaries, costs=costs, on_behalf=summaries
        )
        return report, columns, rows[:EXPORT_LIMIT]

    async def reliability(
        self, actor: Actor, filters: AnalyticsFilters, *, limit: int = ROW_LIMIT
    ) -> AnalyticsReliability:
        context, _ = await self._prepare(actor, filters, limit=limit)
        scope, window = context.scope, context.window
        first, last = self._span(window)
        api, denials = await asyncio.gather(
            self._read(scope, window.period, first, last, ["api"]),
            self._breakdown(scope, window, ["denial"]),
        )
        await self._name(scope, denials)
        return reliability(context, api=api, trend_api=api, denials=denials)

    async def limits(
        self, actor: Actor, filters: AnalyticsFilters, *, limit: int = ROW_LIMIT
    ) -> AnalyticsLimits:
        # A quota can run for a year, whatever range is chosen.
        context, now = await self._prepare(
            actor,
            filters,
            limit=limit,
            since=date(self._clock().astimezone(UTC).year, 1, 1),
            by_claim=False,
        )
        scope, window = context.scope, context.window
        today = window.today
        week_start = current_window(now, "Weekly")[0].date()
        hourly: set[str] = set()
        for entitlement in limited(scope):
            if any(period == "Hourly" for _, _, period in quota_definitions(entitlement)):
                hourly.update(grant_links(scope, entitlement))
        in_window, days, months, facts = await asyncio.gather(
            self._breakdown(scope, window, ["grantCaller"]),
            self._read(scope, "day", week_start, today, ["grantCaller"]),
            self._read(scope, "month", date(today.year, 1, 1), today, ["grantCaller"]),
            self._facts(scope, today, hourly),
        )
        await self._name(scope, [*in_window, *days, *months])
        inputs = LimitInputs(facts=facts, days=days, months=months, window=in_window)
        return limits_report(context, inputs, now)

    async def hygiene(
        self, actor: Actor, filters: AnalyticsFilters, *, limit: int = ROW_LIMIT
    ) -> AnalyticsHygiene:
        """Unused grants and keys over the last 30 days, whatever range the request chose."""

        fixed = replace(filters, range="30d", start=None, end=None)
        context, now = await self._prepare(actor, fixed, limit=limit, by_claim=False)
        if filters.range != "30d":
            context.notes.append(HYGIENE_NOTE)
        scope, window = context.scope, context.window
        current, history = await asyncio.gather(
            self._breakdown(scope, window, ["grant", "denial"]),
            self._read(
                scope, "month", add_months(window.first_day, -12), window.first_day, ["grant"]
            ),
        )
        await self._name(scope, current)
        inputs = HygieneInputs(grants=current, history=history, denials=current)
        return hygiene_report(context, inputs, now, stale_after=STALE_AFTER)

    async def unattributed(
        self, actor: Actor, filters: AnalyticsFilters, *, limit: int = ROW_LIMIT
    ) -> AnalyticsUnattributed:
        context, _ = await self._prepare(actor, filters, limit=limit, grants=False)
        costs = await self._costs(context.scope, context.window)
        summaries = await self._breakdown(
            context.scope, context.window, ["api", "unattributed"], costs
        )
        return unattributed_report(context, api=summaries, unattributed=summaries, costs=costs)

    async def export(
        self, actor: Actor, filters: AnalyticsFilters, view: ExportView
    ) -> tuple[str, str]:
        """One view's rows as CSV, with the file name to save it under."""

        if view == "chargeback":
            report, columns, rows = await self.chargeback(actor, filters)
            window = report.window
            return (
                filename(view, window.breakdown_start, window.breakdown_end),
                to_csv(
                    [*columns, ("Cloud scope", "cloud_scope")],
                    ({**row, "cloud_scope": filters.azure_cloud or "all"} for row in rows),
                ),
            )
        readers: dict[str, Reader] = {
            "overview": self.overview,
            "consumers": self.consumers,
            "models": self.models,
            "reliability": self.reliability,
            "limits": self.limits,
            "hygiene": self.hygiene,
            "unattributed": self.unattributed,
            "cost": self.cost,
            "tags": self.tags,
        }
        report = await readers[REPORT_FOR[view]](actor, filters, limit=EXPORT_LIMIT)
        window = report.window
        gateways, states, runtime_states = await asyncio.gather(
            self._gateways.list_gateways(actor.tenant_id),
            self._repository.list_rollup_states(actor.tenant_id),
            self._repository.list_runtime_rollup_states(actor.tenant_id),
        )
        clouds = {state.gateway_id: state.azure_cloud for state in (*runtime_states, *states)}
        clouds.update({gateway.id: gateway.azure_cloud for gateway in gateways})
        endpoint_clouds = {
            endpoint.id: endpoint.azure_cloud
            for endpoint in (
                await self._endpoints.list_endpoints(actor.tenant_id)
                if self._endpoints is not None
                else []
            )
        }
        return (
            filename(view, window.breakdown_start, window.breakdown_end),
            to_csv(
                [*COLUMNS[view], ("Cloud", "azure_cloud"), ("Cloud scope", "cloud_scope")],
                (
                    {
                        **row,
                        "azure_cloud": (
                            row.get("azure_cloud")
                            or clouds.get(row.get("gateway_id") or "")
                            or endpoint_clouds.get(row.get("endpoint_id") or "")
                            or filters.azure_cloud
                            or "all"
                        ),
                        "cloud_scope": filters.azure_cloud or "all",
                    }
                    for row in table(view, report)
                ),
            ),
        )
