from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal, Protocol

from pydantic import Field

from mosaic_api.cost_centers import CostCenterBook
from mosaic_api.domain import (
    CostCenterRef,
    Entitlement,
    EntitlementBinding,
    EntitlementResource,
    EntitlementResourceKind,
    MosaicModel,
    QuotaPeriod,
    ResolvedEntitlement,
    ResourceSummary,
)
from mosaic_api.environments import EnvironmentCatalog, is_production
from mosaic_api.model_pools import PoolModel
from mosaic_api.observed import ObservedModelDeployment
from mosaic_api.pricing import (
    BEDROCK_COST_NOTE,
    PriceOrigin,
    Pricer,
    PricingBasis,
    deployment_key,
    month_first,
    token_amount,
)
from mosaic_api.repositories import (
    CostCenterRepository,
    EntitlementRepository,
    EnvironmentRepository,
    GatewayRepository,
    ModelEndpointRepository,
    UsageRollupRepository,
)
from mosaic_api.services.cost_centers import load_book
from mosaic_api.services.directory import Actor
from mosaic_api.services.environments import load_environment_catalog
from mosaic_api.services.model_access import with_inherited_limits
from mosaic_api.services.pool_access import pool_model_offered
from mosaic_api.services.portal import PortalService
from mosaic_api.services.pricing import PricingService
from mosaic_api.services.telemetry import published_apis
from mosaic_api.usage_telemetry import (
    AttributionRecord,
    MemberUsage,
    RolledUpApi,
    UsageFact,
    UsageHour,
    UsageMetrics,
    UsageRollupState,
    iso_day,
    month_start,
    reporting_states,
    rollup_stale_after,
    served_since,
    subscription_attribution_key,
)

UsagePeriod = Literal["7d", "30d", "90d"]
UsageDataSource = Literal["simulated", "logAnalytics"]
UsageAttribution = Literal["simulated", "measured", "unattributed"]
Metric = Literal["tokens", "requests"]
# How MOSAIC counts a grant's calls through a self-hosted gateway. ``bestEffort`` figures come from
# the gateway's own reports, which can be lost, so they're a minimum. ``notReported`` calls aren't
# counted at all: no source has been read for the gateway.
SelfHostedUsage = Literal["bestEffort", "notReported"]
FreshnessStatus = Literal["current", "delayed", "failing", "pending", "notLinked"]

_PERIOD_DAYS: Mapping[UsagePeriod, int] = {"7d": 7, "30d": 30, "90d": 90}
_PERIOD_ORDER: Mapping[QuotaPeriod, int] = {
    "Hourly": 0,
    "Daily": 1,
    "Weekly": 2,
    "Monthly": 3,
    "Yearly": 4,
}

# Illustrative prices only: USD per 1K prompt/input and completion/output tokens.
_ILLUSTRATIVE_MODEL_RATES: Mapping[str, tuple[float, float]] = {
    "text-embedding-3-large": (0.00013, 0.0),
    "text-embedding-3-small": (0.00002, 0.0),
    "gpt-4o-mini": (0.00015, 0.0006),
    "gpt-4.1-mini": (0.0004, 0.0016),
    "gpt-35-turbo": (0.0005, 0.0015),
    "gpt-4.1": (0.002, 0.008),
    "gpt-4o": (0.0025, 0.01),
    "o3-mini": (0.0011, 0.0044),
    "o4-mini": (0.0011, 0.0044),
}


class UsageTotals(MosaicModel):
    requests: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    estimated_cost: float | None
    cost_excluded_resources: int
    # Measured usage only; None when the figures are simulated.
    throttled: int | None = None
    quota_refused: int | None = None
    errors: int | None = None
    last_used_at: datetime | None = None


class UsageTimelinePoint(MosaicModel):
    azure_cloud: Literal["commercial", "government"] = "commercial"
    date: str
    entitlement_id: str
    environment: str | None
    requests: int | None
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    estimated_cost: float | None
    # Measured usage only. Throttled calls hit a rate limit, quota-refused calls found the quota
    # spent, and errors are other 4xx and 5xx responses. Peaks are the day's busiest minute.
    throttled: int | None = None
    quota_refused: int | None = None
    errors: int | None = None
    peak_minute_tokens: int | None = None
    peak_minute_requests: int | None = None


class UsageHourPoint(MosaicModel):
    """One UTC hour of measured usage. Figures are None when MOSAIC has no data for the hour."""

    hour: datetime
    requests: int | None
    total_tokens: int | None
    throttled: int | None
    quota_refused: int | None
    errors: int | None
    peak_minute_tokens: int | None
    peak_minute_requests: int | None


class UsageEnvironmentBreakdown(MosaicModel):
    environment: str | None
    resources: int
    requests: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    estimated_cost: float | None
    cost_excluded_resources: int
    # Resources whose usage MOSAIC can't measure. The figures above leave them out.
    unmeasured_resources: int = 0


class UsageQuota(MosaicModel):
    metric: Metric
    limit: int
    period: QuotaPeriod
    window_start: datetime
    window_end: datetime
    used: float | None
    utilization: float | None
    # True when MOSAIC has no figures for part of the window, so ``used`` is a lower bound.
    partial: bool = False


class UsageRateLimit(MosaicModel):
    metric: Metric
    limit: int
    window_seconds: int
    # Measured usage only: the busiest minute in the report period, when the limit is per minute.
    peak: int | None = None
    utilization: float | None = None


class UsageResourceRow(MosaicModel):
    azure_cloud: Literal["commercial", "government"] = "commercial"
    entitlement_id: str
    resource: EntitlementResource
    resource_summary: ResourceSummary
    environment: str | None
    via: Literal["direct", "group", "securityGroup"]
    via_group_name: str | None
    enabled: bool
    bound: bool
    linked_by: Literal["gatewayLog", "subscription"] | None
    attribution: UsageAttribution
    model: str | None
    requests: int | None
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    estimated_cost: float | None
    cost_note: str | None
    quotas: list[UsageQuota]
    rate_limits: list[UsageRateLimit]
    # Measured usage only.
    throttled: int | None = None
    quota_refused: int | None = None
    errors: int | None = None
    peak_minute_tokens: int | None = None
    peak_minute_requests: int | None = None
    last_used_at: datetime | None = None
    recent_hours: list[UsageHourPoint] = Field(default_factory=list)
    # The cost center the grant charges.
    cost_center: CostCenterRef | None = None
    # Set only for an API a self-hosted gateway serves.
    self_hosted: SelfHostedUsage | None = None


class CostCenterResourceUsage(MosaicModel):
    """Everyone's calls under a cost center to one of the caller's resources, this month."""

    resource: EntitlementResource
    display_name: str | None = None
    requests: int
    # None for an MCP server, which carries no tokens.
    total_tokens: int | None
    pool_tokens: int | None = None
    pool_calls: int | None = None
    # The larger share of the pool spent, of tokens or of calls. None without a pool.
    utilization: float | None = None
    # Whether a self-hosted gateway serves some of it, so its use is at least this much.
    best_effort: bool = False


class CostCenterUsage(MosaicModel):
    """A cost center's calendar month so far, as one total of everyone's calls.

    Only totals: what every grant under the cost center carried, whoever called. Never who called
    or how much any one person used. Resources are the caller's own grants under it.
    """

    cost_center: CostCenterRef
    month_start: date
    requests: int
    total_tokens: int
    resources: list[CostCenterResourceUsage] = Field(default_factory=list)
    # Whether a grant under it is on a self-hosted gateway, so the totals may be missing calls.
    best_effort: bool = False


class UsageFreshness(MosaicModel):
    """How current measured usage is, across the gateways the caller's grants are on."""

    status: FreshnessStatus
    # The oldest of those gateways' last successful rollups.
    updated_at: datetime | None
    # The first day every one of those gateways has figures for.
    data_from: str | None
    gateways: int
    interval_minutes: int


class UsageOnBehalfRow(MosaicModel):
    """The caller's own model calls that an MCP server made for them, as its application.

    Only the calls MOSAIC attributed to the caller: never the application's own, nor anyone else's.
    They were made on the application's own grant on the model, so that grant's cost center was
    charged, not one of the caller's. A row covers one MCP server, model resource and cost center.
    See ADR 0025.
    """

    key: str
    mcp_server: ResourceSummary
    # The model resource the application's grant covers.
    resource: ResourceSummary
    model: str | None
    requests: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    estimated_cost: float | None
    cost_note: str | None
    # The cost center of the application's grant, which the calls were charged to.
    cost_center: CostCenterRef | None
    last_used_at: datetime | None = None


class MyUsageReport(MosaicModel):
    data_source: UsageDataSource
    period: UsagePeriod
    start: str
    end: str
    generated_at: datetime
    currency: Literal["USD"]
    pricing_basis: PricingBasis = "publicSeed"
    totals: UsageTotals
    timeline: list[UsageTimelinePoint]
    by_environment: list[UsageEnvironmentBreakdown]
    by_resource: list[UsageResourceRow]
    notes: list[str]
    # Measured usage only: how current the figures are, and the last 24 hours across every grant.
    freshness: UsageFreshness | None = None
    recent_hours: list[UsageHourPoint] = Field(default_factory=list)
    # Measured usage only: each of the caller's cost centers' month so far, in total.
    cost_centers: list[CostCenterUsage] = Field(default_factory=list)
    # Measured usage only: the caller's model use through MCP servers, which the MCP servers'
    # applications' grants paid for. Not in the totals, which are the caller's own grants'.
    on_behalf: list[UsageOnBehalfRow] = Field(default_factory=list)


@dataclass
class DailyUsage:
    requests: int | None
    prompt_tokens: int | None
    completion_tokens: int | None
    # The measured total, when the gateway log reports one; otherwise prompt plus completion.
    tokens: int | None = None
    throttled: int | None = None
    quota_refused: int | None = None
    errors: int | None = None
    peak_minute_tokens: int | None = None
    peak_minute_requests: int | None = None
    hours: dict[int, UsageHour] = field(default_factory=dict)
    last_seen: datetime | None = None
    # A pool model's calls by the deployment that served them, for pricing only. Never shown.
    members: dict[str, MemberUsage] = field(default_factory=dict)
    metered_requests: int | None = None
    successful_requests: int | None = None
    azure_cloud: Literal["commercial", "government"] | None = None

    @property
    def total_tokens(self) -> int | None:
        if self.tokens is not None:
            return self.tokens
        if self.prompt_tokens is None or self.completion_tokens is None:
            return None
        return self.prompt_tokens + self.completion_tokens


UsageSeries = Mapping[str, Mapping[date, DailyUsage] | None]


@dataclass(frozen=True)
class NotificationUsageContext:
    """Measured, caller-attributed inputs; never substitute grant totals for a person's series."""

    entitlements: Sequence[ResolvedEntitlement]
    series: UsageSeries
    costs: Mapping[str, Mapping[date, float | None]]
    freshness: UsageFreshness | None
    coverage_start: datetime | None
    through: datetime | None
    measured: bool
    shared_monthly: Sequence[CostCenterUsage] = ()


@dataclass
class OnBehalfUse:
    """One day of the caller's model calls that an MCP server's application made for them.

    ``metrics`` are only the caller's share of the application's fact, never the fact's own
    figures. ``record`` is what the application's grant link stands for, and ``mcp`` and
    ``model_api`` are the MCP server's and the model's APIs as the gateway's rollups know them.
    """

    day: date
    gateway_id: str
    mcp_api: str
    metrics: UsageMetrics
    record: AttributionRecord | None = None
    mcp: RolledUpApi | None = None
    model_api: RolledUpApi | None = None


class UsageSource(Protocol):
    data_source: UsageDataSource

    async def daily_usage(
        self,
        actor: Actor,
        entitlements: Sequence[ResolvedEntitlement],
        *,
        start: date,
        end: date,
    ) -> UsageSeries:
        """Each grant's usage by day, or None for a grant MOSAIC can't link to telemetry.

        A day missing from a grant's series is one MOSAIC has no figures for.
        """
        ...

    async def freshness(
        self,
        actor: Actor,
        entitlements: Sequence[ResolvedEntitlement],
        *,
        gateway_ids: Iterable[str] = (),
    ) -> UsageFreshness | None:
        """How current the figures are on the grants' gateways, and on ``gateway_ids``."""
        ...

    async def grant_totals(
        self, tenant_id: str, grants: Sequence[Entitlement], *, start: date, end: date
    ) -> Mapping[str, UsageMetrics] | None:
        """Every call through these grants, whoever made it, totalled by grant and never by caller.

        None when the figures are simulated, which say nothing about anyone else's calls.
        """
        ...

    async def self_hosted(
        self, tenant_id: str, grants: Sequence[Entitlement], *, since: date
    ) -> Mapping[str, SelfHostedUsage]:
        """How calls are counted for each grant on an API a self-hosted gateway serves.

        One it served on some day from ``since`` is here too, though a managed gateway has it now:
        the calls it took then can still be missing.
        """
        ...

    async def on_behalf_usage(
        self, actor: Actor, *, start: date, end: date
    ) -> Sequence[OnBehalfUse]:
        """The caller's own model calls that MCP servers' applications made for them, by day.

        Only the caller's: the applications' own calls, and calls made for anyone else, are never
        counted. Empty when the figures are simulated. See ADR 0025.
        """
        ...


class SimulatedUsageSource:
    data_source: UsageDataSource = "simulated"

    def __init__(
        self,
        *,
        environment_repository: EnvironmentRepository,
    ) -> None:
        self._environments = environment_repository

    async def daily_usage(
        self,
        actor: Actor,
        entitlements: Sequence[ResolvedEntitlement],
        *,
        start: date,
        end: date,
    ) -> UsageSeries:
        catalog = await load_environment_catalog(self._environments, actor.tenant_id)
        return {
            item.entitlement.id: self._series_for(actor, item, catalog, start=start, end=end)
            for item in entitlements
        }

    async def freshness(
        self,
        actor: Actor,
        entitlements: Sequence[ResolvedEntitlement],
        *,
        gateway_ids: Iterable[str] = (),
    ) -> UsageFreshness | None:
        return None

    async def grant_totals(
        self, tenant_id: str, grants: Sequence[Entitlement], *, start: date, end: date
    ) -> Mapping[str, UsageMetrics] | None:
        return None

    async def self_hosted(
        self, tenant_id: str, grants: Sequence[Entitlement], *, since: date
    ) -> Mapping[str, SelfHostedUsage]:
        return {}

    async def on_behalf_usage(
        self, actor: Actor, *, start: date, end: date
    ) -> Sequence[OnBehalfUse]:
        return []

    def _series_for(
        self,
        actor: Actor,
        resolved: ResolvedEntitlement,
        catalog: EnvironmentCatalog,
        *,
        start: date,
        end: date,
    ) -> Mapping[date, DailyUsage]:
        entitlement = resolved.entitlement
        summary = _summary_for(resolved)
        is_mcp = entitlement.resource.kind == EntitlementResourceKind.MCP_SERVER
        # Quotas cap each whole window, so every window a report touches is simulated in full and
        # trimmed afterwards. A day then shows the same figures whichever period includes it.
        first, last = _generation_range(entitlement, start, end)
        series: dict[date, DailyUsage] = {}
        for day in _days(first, last):
            if not entitlement.enabled or day < entitlement.created_at.astimezone(UTC).date():
                series[day] = _zero_usage(is_mcp)
                continue
            requests, prompt, completion = self._raw_day(
                actor, entitlement, summary.environment, catalog, day, is_mcp=is_mcp
            )
            series[day] = DailyUsage(
                requests=requests,
                prompt_tokens=None if is_mcp else prompt,
                completion_tokens=None if is_mcp else completion,
            )

        self._apply_rate_caps(entitlement, series, is_mcp=is_mcp)
        self._apply_quota_caps(entitlement, series, is_mcp=is_mcp)
        return {day: usage for day, usage in series.items() if start <= day <= end}

    def _raw_day(
        self,
        actor: Actor,
        entitlement: Entitlement,
        environment: str | None,
        catalog: EnvironmentCatalog,
        day: date,
        *,
        is_mcp: bool,
    ) -> tuple[int, int, int]:
        digest = _digest(actor, entitlement.id, day)
        volume = _environment_multiplier(catalog, environment)
        if day.weekday() >= 5:
            volume *= 0.62
        request_seed = _fraction(digest[:8])
        token_seed = _fraction(digest[8:16])
        completion_seed = _fraction(digest[16:24])
        base_requests = 22 if is_mcp else 38
        requests = max(1, int(base_requests * volume * (0.55 + request_seed * 1.35)))
        if is_mcp:
            return requests, 0, 0
        prompt_per_request = int(520 + token_seed * 1480)
        completion_per_request = int(160 + completion_seed * 680)
        return requests, requests * prompt_per_request, requests * completion_per_request

    def _apply_rate_caps(
        self, entitlement: Entitlement, series: dict[date, DailyUsage], *, is_mcp: bool
    ) -> None:
        enforcement = entitlement.enforcement
        if enforcement is None:
            return
        if not is_mcp and enforcement.tokens and enforcement.tokens.tokens_per_minute:
            daily_cap = int(enforcement.tokens.tokens_per_minute * 1440 * 0.12)
            for usage in series.values():
                _scale_tokens_to(usage, daily_cap)
        if (
            enforcement.requests
            and enforcement.requests.calls
            and enforcement.requests.renewal_period_seconds
        ):
            intervals = 86400 / enforcement.requests.renewal_period_seconds
            daily_cap = int(enforcement.requests.calls * intervals * 0.2)
            for usage in series.values():
                _scale_requests_to(usage, daily_cap)

    def _apply_quota_caps(
        self, entitlement: Entitlement, series: dict[date, DailyUsage], *, is_mcp: bool
    ) -> None:
        quotas: list[tuple[Metric, int, QuotaPeriod]] = []
        enforcement = entitlement.enforcement
        if enforcement is None:
            return
        if (
            not is_mcp
            and enforcement.tokens
            and enforcement.tokens.token_quota
            and enforcement.tokens.token_quota_period
        ):
            quotas.append(
                ("tokens", enforcement.tokens.token_quota, enforcement.tokens.token_quota_period)
            )
        if (
            enforcement.requests
            and enforcement.requests.call_quota
            and enforcement.requests.call_quota_period
        ):
            quotas.append(
                (
                    "requests",
                    enforcement.requests.call_quota,
                    enforcement.requests.call_quota_period,
                )
            )

        for metric, limit, period in sorted(quotas, key=lambda item: _PERIOD_ORDER[item[2]]):
            if period == "Hourly":
                cap = limit * 24
                for usage in series.values():
                    _scale_metric_to(usage, metric, cap)
                continue
            if period == "Daily":
                for usage in series.values():
                    _scale_metric_to(usage, metric, limit)
                continue
            grouped: dict[date, list[DailyUsage]] = defaultdict(list)
            for day, usage in series.items():
                grouped[_window_start_for(day, period)].append(usage)
            for usages in grouped.values():
                total = sum(_metric_value(usage, metric) or 0 for usage in usages)
                cap = int(limit * 0.9)
                if total > cap:
                    factor = cap / total
                    for usage in usages:
                        _scale_metric_by(usage, metric, factor)


@dataclass
class _GrantLinks:
    keys: set[str] = field(default_factory=set)
    gateway_ids: set[str] = field(default_factory=set)


MCP_COST_NOTE = "MCP servers are billed by their own service, not by tokens."
PRODUCT_COST_NOTE = "Products bundle several APIs, so MOSAIC can't price them."
UNKNOWN_DEPLOYMENT_NOTE = "MOSAIC doesn't know which deployment this API calls."
UNKNOWN_MODEL_API = "Unknown model API"
# A pool model MOSAIC no longer has. It's never named by its pool, which is the admins' to see.
UNKNOWN_POOL_MODEL = "Unknown model"
# A pool model's notes never say where its calls ran: the pool's deployments are the admins'.
POOL_UNPRICED_NOTE = "MOSAIC can't price this model's calls."
POOL_PART_UNPRICED_NOTE = "MOSAIC can't price all of this model's calls."


def _member_usage(served: MemberUsage) -> DailyUsage:
    return DailyUsage(
        requests=served.requests,
        prompt_tokens=served.prompt_tokens,
        completion_tokens=served.completion_tokens,
        tokens=served.total_tokens,
    )


@dataclass
class _MeasuredPricing:
    """Prices one person's measured usage, day by day, at the price in effect each day."""

    pricer: Pricer
    # Each grant's deployment, keyed as rollups key it, and its model.
    deployments: dict[str, tuple[str | None, str | None]]
    # Each provisioned deployment's tokens by month, across every caller.
    tokens: dict[tuple[str, date], int]
    today: date
    reserved: bool = False
    # Each pool model grant's deployments, current and past, keyed as rollups key them.
    members: dict[str, list[str]] = field(default_factory=dict)
    origins: set[PriceOrigin] = field(default_factory=set)
    unobservable_grants: set[str] = field(default_factory=set)

    def _provisioned(self, key: str) -> bool:
        facts = self.pricer.facts_for(key)
        return facts is not None and facts.provisioned

    def _record_provisioned_origins(self, key: str, month: date) -> None:
        for month_day in self.pricer.month_days(month, self.today):
            rate = self.pricer.rate(key, month_day)
            if rate.kind == "provisioned" and rate.entry is not None:
                self.origins.add(rate.entry.origin)

    def cost(self, key: str, day: date, usage: DailyUsage) -> float | None:
        """What one day's calls cost, or None when MOSAIC can't price them."""

        total = usage.total_tokens or 0
        if self._provisioned(key):
            # A provisioned deployment's month is shared by its callers' share of its tokens,
            # whichever day of the month they called.
            month = month_first(day)
            monthly = self.pricer.reserved_cost(key, month, self.today)
            if monthly is None:
                return None
            self.reserved = True
            self._record_provisioned_origins(key, month)
            if total <= 0:
                return 0.0
            shared = max(self.tokens.get((key.casefold(), month), 0), total)
            return monthly * total / shared
        rate = self.pricer.rate(key, day)
        if rate.kind == "tokens" and rate.entry is not None:
            amount = token_amount(
                rate.entry, usage.prompt_tokens or 0, usage.completion_tokens or 0
            )
            if amount is not None and total > 0:
                self.origins.add(rate.entry.origin)
            return amount
        return None

    def pricing_basis(self) -> PricingBasis:
        return self.pricer.pricing_basis(day=self.today, origins=self.origins)

    def why(self, key: str, day: date) -> str:
        """Why calls on ``day`` have no cost."""

        rate = self.pricer.rate(key, day)
        if rate.unpriced is not None:
            return rate.unpriced.message
        if rate.kind == "tokens":
            return "The price lists no output price for this model."
        return "MOSAIC has no price for this model."

    def note(
        self, entitlement: Entitlement, key: str | None, series: Mapping[date, DailyUsage] | None
    ) -> str | None:
        """Why a grant can't be priced at all, whatever its usage, or None when it might be."""

        kind = entitlement.resource.kind
        if entitlement.id in self.unobservable_grants:
            return BEDROCK_COST_NOTE
        if kind == EntitlementResourceKind.MCP_SERVER:
            return MCP_COST_NOTE
        if kind == EntitlementResourceKind.PRODUCT:
            return PRODUCT_COST_NOTE
        if key is None and kind != EntitlementResourceKind.POOL_MODEL:
            return UNKNOWN_DEPLOYMENT_NOTE
        if series is None:
            return "MOSAIC can't measure this grant's usage yet, so it can't price it."
        return None

    def _priced_on(self, key: str, day: date) -> bool:
        if self._provisioned(key):
            return self.pricer.reserved_cost(key, month_first(day), self.today) is not None
        return self.pricer.rate(key, day).kind == "tokens"

    def price_pool_days(
        self, keys: Sequence[str], figures: Sequence[tuple[date, DailyUsage | None]], end: date
    ) -> tuple[float | None, dict[date, float | None], str | None]:
        """A pool model grant's cost over the period, each day's cost, and why any has no price.

        Each day's calls are priced at the deployment that served them. Calls MOSAIC couldn't
        place on one, or that one has no price for, are never counted as free, and the note never
        says where any of them ran.
        """

        costs: dict[date, float | None] = {}
        total: float | None = None
        missing = False
        used = False
        for day, usage in figures:
            if usage is None:
                continue
            value: float | None = None
            placed = 0
            for key, served in sorted(usage.members.items()):
                placed += served.total_tokens
                cost = self.cost(key, day, _member_usage(served))
                if cost is None:
                    missing = missing or served.total_tokens > 0
                else:
                    value = (value or 0.0) + cost
            tokens = usage.total_tokens or 0
            if tokens > placed:
                missing = True
            if tokens <= 0:
                if value is None and any(self._priced_on(key, day) for key in keys):
                    value = 0.0
                costs[day] = value
                continue
            costs[day] = value
            used = True
            if value is not None:
                total = (total or 0.0) + value
        if not used:
            priced = [self._priced_on(key, end) for key in keys]
            if not any(priced):
                return None, costs, POOL_UNPRICED_NOTE
            return 0.0, costs, None if all(priced) else POOL_PART_UNPRICED_NOTE
        if total is None:
            return None, costs, POOL_UNPRICED_NOTE
        return total, costs, POOL_PART_UNPRICED_NOTE if missing else None

    def price_days(
        self, key: str, figures: Sequence[tuple[date, DailyUsage | None]], end: date
    ) -> tuple[float | None, dict[date, float | None], str | None]:
        """A grant's cost over the period, each day's cost, and why any of it has no price.

        Usage nothing prices is never counted as free: a grant whose calls can't be priced has
        no cost, and one only some of whose calls can be priced says so. A grant nobody called
        costs nothing if its deployment has a price today.
        """

        costs: dict[date, float | None] = {}
        total: float | None = None
        missing: str | None = None
        used = False
        for day, usage in figures:
            if usage is None:
                continue
            value = self.cost(key, day, usage)
            costs[day] = value
            if (usage.total_tokens or 0) <= 0:
                continue
            used = True
            if value is None:
                missing = missing or self.why(key, day)
            else:
                total = (total or 0.0) + value
        if not used:
            if self._provisioned(key):
                priced = self.pricer.reserved_cost(key, month_first(end), self.today) is not None
            else:
                priced = self.pricer.rate(key, end).kind == "tokens"
            return (0.0, costs, None) if priced else (None, costs, self.why(key, end))
        if total is None:
            return None, costs, missing
        if missing is not None:
            return total, costs, f"Part of this usage has no price. {missing}"
        return total, costs, None


def binding_link_keys(binding: EntitlementBinding) -> list[str]:
    """The keys a binding links gateway calls to its grant by, as facts record them."""

    keys: list[str] = []
    if binding.attribution_key:
        keys.append(binding.attribution_key.casefold())
    if binding.apim_subscription_name:
        keys.append(
            subscription_attribution_key(binding.gateway_id, binding.apim_subscription_name)
        )
    return keys


def usage_freshness(
    states: Sequence[UsageRollupState],
    *,
    gateways: int,
    now: datetime,
    interval: timedelta,
) -> UsageFreshness:
    """How current rolled-up usage is across some gateways, judged by their slowest."""

    interval_minutes = max(1, int(interval.total_seconds() // 60))
    if gateways == 0:
        return UsageFreshness(
            status="notLinked",
            updated_at=None,
            data_from=None,
            gateways=0,
            interval_minutes=interval_minutes,
        )
    succeeded = [state for state in states if state.last_success_at is not None]
    if not succeeded:
        # A gateway whose first rollup failed is failing rather than pending, so the reason shows.
        failed = any(state.last_error_at is not None for state in states)
        return UsageFreshness(
            status="failing" if failed else "pending",
            updated_at=None,
            data_from=None,
            gateways=gateways,
            interval_minutes=interval_minutes,
        )
    updated_at = min(state.last_success_at for state in succeeded if state.last_success_at)
    starts = [state.data_available_from for state in succeeded if state.data_available_from]
    status: FreshnessStatus = "current"
    if any(
        state.last_error_at is not None
        and (state.last_success_at is None or state.last_error_at > state.last_success_at)
        for state in states
    ):
        status = "failing"
    elif len(succeeded) < gateways or now - updated_at > rollup_stale_after(interval):
        status = "delayed"
    return UsageFreshness(
        status=status,
        updated_at=updated_at,
        data_from=max(starts) if starts else None,
        gateways=gateways,
        interval_minutes=interval_minutes,
    )


class RollupUsageSource:
    """Measured usage, read from the ``usage-rollups`` container. See ADR 0019.

    A grant's calls are found by every key that ever linked them to it: the grant keys and
    subscriptions its bindings have carried, from the attribution registry, plus its current
    binding's, in case the registry hasn't caught up yet. A security-group grant is shared by its
    members, so only the calls the caller made count here.

    A day is in a grant's series once its gateway's calls for that day have been rolled up; days
    before that, or after the last successful rollup, are ones MOSAIC has no figures for. For an
    API a self-hosted gateway serves, that gateway's own source is what counts, so its calls are
    never shown as zero on the strength of the API Management service's logs.
    """

    data_source: UsageDataSource = "logAnalytics"

    def __init__(
        self,
        repository: UsageRollupRepository,
        *,
        interval_seconds: float = 900,
        clock: Callable[[], datetime] | None = None,
        gateway_repository: GatewayRepository | None = None,
    ) -> None:
        self._repository = repository
        self._gateways = gateway_repository
        self._interval = timedelta(seconds=interval_seconds)
        self._clock = clock or (lambda: datetime.now(UTC))

    async def _links(
        self, tenant_id: str, entitlements: Sequence[ResolvedEntitlement]
    ) -> dict[str, _GrantLinks]:
        wanted = {item.entitlement.id for item in entitlements}
        links: dict[str, _GrantLinks] = {}
        for record in await self._repository.list_attribution_records(tenant_id):
            if record.entitlement_id in wanted:
                link = links.setdefault(record.entitlement_id, _GrantLinks())
                link.keys.add(record.key)
                link.gateway_ids.add(record.gateway_id)
        for item in entitlements:
            binding = item.entitlement.binding
            keys = binding_link_keys(binding) if binding else []
            if binding is not None and keys:
                link = links.setdefault(item.entitlement.id, _GrantLinks())
                link.keys.update(keys)
                link.gateway_ids.add(binding.gateway_id)
        return links

    async def _states(self, tenant_id: str) -> dict[str, UsageRollupState]:
        return reporting_states(
            await self._repository.list_rollup_states(tenant_id),
            await self._repository.list_runtime_rollup_states(tenant_id),
        )

    async def _runtime_states(
        self, tenant_id: str, grants: Sequence[Entitlement]
    ) -> dict[str, UsageRollupState | None]:
        """The source's state for each grant on a self-hosted gateway's API; None without one."""

        served = (
            (await published_apis(self._gateways, tenant_id)).self_hosted
            if self._gateways is not None
            else {}
        )
        if not served:
            return {}
        states = {
            state.runtime_id: state
            for state in await self._repository.list_runtime_rollup_states(tenant_id)
        }
        return {
            grant.id: states.get(runtime_id)
            for grant in grants
            for runtime_id, apis in served.items()
            # The API itself, not its deployment, which the managed gateway may publish as well.
            if any(api.resource_id == grant.resource.id for api in apis)
        }

    async def self_hosted(
        self, tenant_id: str, grants: Sequence[Entitlement], *, since: date
    ) -> Mapping[str, SelfHostedUsage]:
        runtimes = await self._repository.list_runtime_rollup_states(tenant_id)
        served = {api.resource_id for _, api, _ in served_since(runtimes, since)}
        found: dict[str, SelfHostedUsage] = {
            grant.id: "bestEffort" for grant in grants if grant.resource.id in served
        }
        # What serves the API now decides for the grants on it.
        for grant_id, state in (await self._runtime_states(tenant_id, grants)).items():
            counted = state is not None and state.last_success_at is not None
            found[grant_id] = "bestEffort" if counted else "notReported"
        return found

    async def daily_usage(
        self,
        actor: Actor,
        entitlements: Sequence[ResolvedEntitlement],
        *,
        start: date,
        end: date,
    ) -> UsageSeries:
        return await self._daily_usage(actor, entitlements, start=start, end=end)

    async def notification_daily_usage(
        self,
        actor: Actor,
        entitlements: Sequence[ResolvedEntitlement],
        *,
        start: date,
        end: date,
    ) -> UsageSeries:
        return await self._daily_usage(
            actor, entitlements, start=start, end=end, require_member_scope=True
        )

    async def _daily_usage(
        self,
        actor: Actor,
        entitlements: Sequence[ResolvedEntitlement],
        *,
        start: date,
        end: date,
        require_member_scope: bool = False,
    ) -> UsageSeries:
        links = await self._links(actor.tenant_id, entitlements)
        states = await self._states(actor.tenant_id)
        runtimes = await self._runtime_states(
            actor.tenant_id, [item.entitlement for item in entitlements]
        )
        keys = sorted({key for link in links.values() for key in link.keys})
        facts = (
            await self._repository.list_facts(
                actor.tenant_id, start_day=iso_day(start), end_day=iso_day(end), link_keys=keys
            )
            if keys
            else []
        )
        caller = actor.object_id.casefold()
        shared_ids = {
            item.entitlement.id for item in entitlements
            if item.entitlement.subject.kind in {"group", "securityGroup"}
        }
        shared_keys = {
            key for identity, link in links.items() if identity in shared_ids for key in link.keys
        }
        ambiguous_keys = {
            fact.link_key for fact in facts
            if require_member_scope and fact.link_key in shared_keys and not fact.per_member
        }
        by_key: dict[str, list[UsageFact]] = defaultdict(list)
        for fact in facts:
            if fact.per_member and (fact.caller_object_id or "").casefold() != caller:
                continue
            by_key[fact.link_key].append(fact)

        series: dict[str, Mapping[date, DailyUsage] | None] = {}
        for item in entitlements:
            entitlement = item.entitlement
            link = links.get(entitlement.id)
            if link is None or (
                require_member_scope and entitlement.id in shared_ids
                and (
                    entitlement.binding is None
                    or not entitlement.binding.attribution_per_member
                    or bool(link.keys & ambiguous_keys)
                )
            ):
                series[entitlement.id] = None
                continue
            is_mcp = entitlement.resource.kind == EntitlementResourceKind.MCP_SERVER
            days: dict[date, DailyUsage] = {}
            covered = _coverage(
                [states[gateway_id] for gateway_id in link.gateway_ids if gateway_id in states]
                if entitlement.id not in runtimes
                else [state]
                if (state := runtimes[entitlement.id]) is not None
                else []
            )
            if covered is not None:
                for day in _days(max(start, covered[0]), min(end, covered[1])):
                    days[day] = _measured_zero(is_mcp)
            for key in sorted(link.keys):
                for fact in by_key.get(key, []):
                    day = date.fromisoformat(fact.day)
                    usage = days.get(day)
                    if usage is None:
                        usage = days[day] = _measured_zero(is_mcp)
                    _add_fact(usage, fact, is_mcp=is_mcp)
            series[entitlement.id] = dict(sorted(days.items()))
        return series

    async def grant_totals(
        self, tenant_id: str, grants: Sequence[Entitlement], *, start: date, end: date
    ) -> Mapping[str, UsageMetrics] | None:
        wanted = {grant.id for grant in grants}
        owners: dict[str, str] = {}
        for record in await self._repository.list_attribution_records(tenant_id):
            if record.entitlement_id in wanted:
                owners[record.key] = record.entitlement_id
        for grant in grants:
            if grant.binding is not None:
                for key in binding_link_keys(grant.binding):
                    owners.setdefault(key, grant.id)
        if not owners:
            return {}
        facts = await self._repository.list_facts(
            tenant_id, start_day=iso_day(start), end_day=iso_day(end), link_keys=sorted(owners)
        )
        totals: dict[str, UsageMetrics] = defaultdict(UsageMetrics)
        for fact in facts:
            owner = owners.get(fact.link_key)
            if owner is not None:
                totals[owner].add(fact.metrics)
        return totals

    async def freshness(
        self,
        actor: Actor,
        entitlements: Sequence[ResolvedEntitlement],
        *,
        gateway_ids: Iterable[str] = (),
    ) -> UsageFreshness:
        links = await self._links(actor.tenant_id, entitlements)
        runtimes = await self._runtime_states(
            actor.tenant_id, [item.entitlement for item in entitlements]
        )
        gateways = {
            gateway_id
            for grant_id, link in links.items()
            if grant_id not in runtimes
            for gateway_id in link.gateway_ids
        }
        gateways.update(gateway_ids)
        states = await self._states(actor.tenant_id)
        # A self-hosted gateway that isn't counted has no figures to be current.
        sources = {
            state.id: state
            for state in runtimes.values()
            if state is not None and state.stopped_at is None
        }
        return usage_freshness(
            [
                *(states[gateway_id] for gateway_id in sorted(gateways) if gateway_id in states),
                *(sources[state_id] for state_id in sorted(sources)),
            ],
            gateways=len(gateways) + len(sources),
            now=self._clock(),
            interval=self._interval,
        )

    async def notification_coverage(
        self, actor: Actor, entitlements: Sequence[ResolvedEntitlement]
    ) -> tuple[datetime | None, datetime | None]:
        """Intersection, not union, of authoritative coverage on every relevant gateway."""

        links = await self._links(actor.tenant_id, entitlements)
        states = await self._states(actor.tenant_id)
        if await self._runtime_states(
            actor.tenant_id, [item.entitlement for item in entitlements]
        ):
            # A self-hosted gateway's reports can be lost, so they never prove what wasn't used.
            return None, None
        resources = {item.entitlement.resource.id for item in entitlements}
        runtimes = await self._repository.list_runtime_rollup_states(actor.tenant_id)
        # Nor do they for the days before an API moved to a managed gateway.
        left = [at for _, api, at in served_since(runtimes, None) if api.resource_id in resources]
        starts: list[datetime] = [at.astimezone(UTC) for at in left if at is not None]
        if len(starts) != len(left):
            return None, None
        ends: list[datetime] = []
        for item in entitlements:
            link = links.get(item.entitlement.id)
            if link is None or not link.gateway_ids:
                return None, None
            for gateway_id in link.gateway_ids:
                state = states.get(gateway_id)
                if (
                    state is None
                    or state.runtime_id is not None
                    or state.last_success_at is None
                    or state.data_available_from is None
                    or state.queried_through is None
                    or state.backfill_status in {"running", "failed"}
                ):
                    return None, None
                apis = [api for api in state.apis if _serves(api, item.entitlement.resource)]
                if (
                    state.diagnostics_error
                    or not apis
                    or not all(api.api_name in state.instrumented_apis for api in apis)
                ):
                    return None, None
                starts.append(
                    datetime.combine(
                        date.fromisoformat(state.data_available_from), time.min, tzinfo=UTC
                    )
                )
                ends.append(state.queried_through.astimezone(UTC))
        return (max(starts), min(ends)) if ends else (None, None)

    async def on_behalf_usage(self, actor: Actor, *, start: date, end: date) -> list[OnBehalfUse]:
        """Only the caller's own entries, from the facts that hold any. See ADR 0025.

        A fact that holds them is still the application's: its own figures, and every other
        person's entries, are the application's and those people's, and are never read here.
        """

        person = actor.object_id.casefold()
        if not person:
            return []
        facts = await self._repository.list_facts(
            actor.tenant_id,
            start_day=iso_day(start),
            end_day=iso_day(end),
            on_behalf_object_id=person,
        )
        if not facts:
            return []
        records = {
            (record.kind, record.key): record
            for record in await self._repository.list_attribution_records(actor.tenant_id)
        }
        states = await self._states(actor.tenant_id)
        uses: list[OnBehalfUse] = []
        for fact in facts:
            mine = [item for item in fact.on_behalf if item.object_id.casefold() == person]
            if not mine:
                continue
            record = records.get(
                ("grant" if fact.link == "trace" else "subscription", fact.link_key)
            )
            state = states.get(fact.gateway_id)
            apis = {api.api_name: api for api in state.apis} if state is not None else {}
            for item in mine:
                uses.append(
                    OnBehalfUse(
                        day=date.fromisoformat(fact.day),
                        gateway_id=fact.gateway_id,
                        mcp_api=item.mcp_api,
                        metrics=item.metrics,
                        record=record,
                        mcp=apis.get(item.mcp_api),
                        model_api=_model_api(fact, record, apis),
                    )
                )
        return uses


def _serves(api: RolledUpApi, resource: EntitlementResource) -> bool:
    """Whether calls to a granted resource go through this API."""

    granted = (
        resource.scope_id if resource.kind == EntitlementResourceKind.POOL_MODEL else resource.id
    )
    return api.resource_id == granted or (
        resource.kind == EntitlementResourceKind.MODEL_DEPLOYMENT
        and api.model_endpoint_id == resource.scope_id
        and api.deployment_name == resource.id
    )


def _coverage(states: Iterable[UsageRollupState]) -> tuple[date, date] | None:
    """The days any of these sources has rolled up, from its earliest through its latest."""

    firsts: list[date] = []
    lasts: list[date] = []
    for state in states:
        if (
            state.last_success_at is None
            or state.queried_through is None
            or state.data_available_from is None
        ):
            continue
        firsts.append(date.fromisoformat(state.data_available_from))
        lasts.append(state.queried_through.astimezone(UTC).date())
    if not firsts:
        return None
    return min(firsts), max(lasts)


def _measured_zero(is_mcp: bool) -> DailyUsage:
    return DailyUsage(
        requests=0,
        prompt_tokens=None if is_mcp else 0,
        completion_tokens=None if is_mcp else 0,
        tokens=None if is_mcp else 0,
        throttled=0,
        quota_refused=0,
        errors=0,
        peak_minute_tokens=None if is_mcp else 0,
        peak_minute_requests=0,
        metered_requests=0,
        successful_requests=0,
    )


def _model_api(
    fact: UsageFact, record: AttributionRecord | None, apis: Mapping[str, RolledUpApi]
) -> RolledUpApi | None:
    """The model API a fact's calls reached: its grant's, else the one API all its calls named.

    A pool model grant's calls reach its pool's API.
    """

    if record is not None:
        resource = record.resource
        for api in apis.values():
            if resource.kind == EntitlementResourceKind.POOL_MODEL:
                if api.kind == "pool" and resource.scope_id == api.resource_id:
                    return api
            elif resource.id in {api.resource_id, api.publication_id}:
                return api
    names = {item.api_name for item in fact.breakdown}
    return apis.get(next(iter(names))) if len(names) == 1 else None


@dataclass
class _OnBehalfGroup:
    """The caller's model use through one MCP server, on one model resource and cost center."""

    first: OnBehalfUse
    resource: EntitlementResource
    cost_center_id: str | None
    days: dict[date, DailyUsage] = field(default_factory=dict)


@dataclass
class _OnBehalfModel:
    """What MOSAIC knows of a model resource the caller's model use through MCP servers reached."""

    # The deployment its calls reach, keyed as rollups key it, and its model.
    key: str | None = None
    model: str | None = None
    # A pool model's deployments today, or None when it isn't a pool model. Its calls are priced
    # at the deployment that served each, so it's named by the model alone, never by its pool.
    members: list[str] | None = None
    display_name: str | None = None
    available: bool = False
    # Every deployment to load a price for, keyed as rollups key them.
    prices: set[str] = field(default_factory=set)


def _on_behalf_resource(use: OnBehalfUse) -> EntitlementResource:
    """The model resource the application's grant covers, or the model API its calls reached.

    Without the grant, a pool's calls are to one of its models, though MOSAIC can't say which.
    """

    if use.record is not None:
        return use.record.resource
    api = use.model_api
    if api is not None and api.kind == "pool":
        return EntitlementResource(
            kind=EntitlementResourceKind.POOL_MODEL, id=api.resource_id, scope_id=api.resource_id
        )
    api_id = api.resource_id if api else f"unknown:{use.gateway_id}"
    return EntitlementResource(kind=EntitlementResourceKind.MODEL_API, id=api_id)


def _resource_key(resource: EntitlementResource) -> tuple[str, str, str]:
    return (str(resource.kind), resource.id, resource.scope_id or "")


def _add_metrics(usage: DailyUsage, metrics: UsageMetrics) -> None:
    usage.requests = (usage.requests or 0) + metrics.requests
    usage.prompt_tokens = (usage.prompt_tokens or 0) + metrics.prompt_tokens
    usage.completion_tokens = (usage.completion_tokens or 0) + metrics.completion_tokens
    usage.tokens = (usage.tokens or 0) + metrics.total_tokens
    if metrics.last_seen is not None and (
        usage.last_seen is None or metrics.last_seen > usage.last_seen
    ):
        usage.last_seen = metrics.last_seen
    for key, served in (metrics.members or {}).items():
        usage.members[key] = usage.members.get(key, MemberUsage()).plus(served)


def _cost_center_ref(
    book: CostCenterBook, record: AttributionRecord | None, cost_center_id: str | None
) -> CostCenterRef | None:
    """A cost center by its current name, or as the record last copied it once it's gone."""

    if not cost_center_id:
        return None
    current = book.ref(cost_center_id)
    if current is not None:
        return current
    copied = record is not None and record.cost_center_id == cost_center_id
    return CostCenterRef(
        id=cost_center_id,
        name=((record.cost_center_name or record.cost_center_code) if copied and record else None)
        or "Removed cost center",
        code=(record.cost_center_code or "") if copied and record else "",
    )


def _add_fact(usage: DailyUsage, fact: UsageFact, *, is_mcp: bool) -> None:
    usage.azure_cloud = fact.azure_cloud
    metrics = fact.metrics
    usage.requests = (usage.requests or 0) + metrics.requests
    usage.metered_requests = (usage.metered_requests or 0) + metrics.metered_requests
    usage.successful_requests = (usage.successful_requests or 0) + metrics.ok
    if not is_mcp:
        usage.prompt_tokens = (usage.prompt_tokens or 0) + metrics.prompt_tokens
        usage.completion_tokens = (usage.completion_tokens or 0) + metrics.completion_tokens
        usage.tokens = (usage.tokens or 0) + metrics.total_tokens
        usage.peak_minute_tokens = max(usage.peak_minute_tokens or 0, metrics.peak_minute_tokens)
        for key, served in (metrics.members or {}).items():
            usage.members[key] = usage.members.get(key, MemberUsage()).plus(served)
    usage.throttled = (usage.throttled or 0) + metrics.throttled
    usage.quota_refused = (usage.quota_refused or 0) + metrics.quota
    usage.errors = (usage.errors or 0) + metrics.errors
    usage.peak_minute_requests = max(usage.peak_minute_requests or 0, metrics.peak_minute_requests)
    for hour in fact.hours:
        slot = usage.hours.setdefault(hour.hour, UsageHour(hour=hour.hour))
        slot.requests += hour.requests
        slot.total_tokens += hour.total_tokens
        slot.throttled += hour.throttled
        slot.quota += hour.quota
        slot.denied += hour.denied
        slot.errors += hour.errors
        slot.peak_minute_tokens = max(slot.peak_minute_tokens, hour.peak_minute_tokens)
        slot.peak_minute_requests = max(slot.peak_minute_requests, hour.peak_minute_requests)
    if metrics.last_seen is not None and (
        usage.last_seen is None or metrics.last_seen > usage.last_seen
    ):
        usage.last_seen = metrics.last_seen


class UsageService:
    def __init__(
        self,
        portal: PortalService,
        *,
        source: UsageSource,
        gateway_repository: GatewayRepository,
        endpoint_repository: ModelEndpointRepository,
        environment_repository: EnvironmentRepository,
        pricing: PricingService | None = None,
        clock: Callable[[], datetime] | None = None,
        entitlement_repository: EntitlementRepository | None = None,
        cost_center_repository: CostCenterRepository | None = None,
    ) -> None:
        self._portal = portal
        self._source = source
        self._grants = entitlement_repository
        self._cost_centers = cost_center_repository
        self._gateways = gateway_repository
        self._endpoints = endpoint_repository
        self._environments = environment_repository
        self._pricing = pricing
        self._clock = clock or (lambda: datetime.now(UTC))

    async def _measured_pricing(
        self,
        actor: Actor,
        entitlements: Sequence[ResolvedEntitlement],
        usage: UsageSeries,
        *,
        start: date,
        end: date,
        extra: Iterable[str] = (),
    ) -> _MeasuredPricing | None:
        """The prices for the caller's grants, and each provisioned deployment's monthly tokens.

        A pool model grant is priced by the deployments that served its calls, so their prices
        are loaded too: the model's members today, and any that served it earlier in the period.
        ``extra`` names more deployments to price, keyed as rollups key them: those that served
        the caller's model use through MCP servers.
        """

        if self._pricing is None:
            return None
        deployments: dict[str, tuple[str | None, str | None]] = {}
        members: dict[str, list[str]] = {}
        unobservable: set[str] = set()
        keys: set[str] = set()
        for resolved in entitlements:
            entitlement = resolved.entitlement
            if entitlement.resource.kind != EntitlementResourceKind.POOL_MODEL:
                if await self._unobservable_cost(actor.tenant_id, entitlement.resource):
                    unobservable.add(entitlement.id)
                found = await self._deployment_for(actor.tenant_id, entitlement)
                deployments[entitlement.id] = found
                if found[0]:
                    keys.add(found[0])
                continue
            pool_model = await self._pool_model_for(actor.tenant_id, entitlement.resource)
            deployments[entitlement.id] = (None, _pool_model_name(pool_model))
            members[entitlement.id] = (
                [
                    deployment_key(member.model_endpoint_id, member.deployment_name)
                    for member in pool_model.active_members()
                ]
                if pool_model is not None
                else []
            )
            if pool_model is not None:
                keys.update(
                    deployment_key(member.model_endpoint_id, member.deployment_name)
                    for member in pool_model.members
                )
            for day in (usage.get(entitlement.id) or {}).values():
                keys.update(day.members)
        keys.update(extra)
        endpoint_ids = {key.partition("/")[0] for key in keys}
        pricer = await self._pricing.pricer(actor.tenant_id, endpoint_ids)
        provisioned = sorted(
            key
            for key in keys
            if (facts := pricer.facts_for(key)) is not None and facts.provisioned
        )
        tokens = (
            await self._pricing.provisioned_tokens(actor.tenant_id, provisioned, start, end)
            if provisioned
            else {}
        )
        return _MeasuredPricing(
            pricer=pricer, deployments=deployments, tokens=tokens, today=end, members=members,
            unobservable_grants=unobservable,
        )

    async def my_usage(self, actor: Actor, period: UsagePeriod = "30d") -> MyUsageReport:
        now = self._clock().astimezone(UTC)
        end = now.date()
        start = end - timedelta(days=_PERIOD_DAYS[period] - 1)
        book = await load_book(self._cost_centers, actor.tenant_id)
        # A grant's limits are its own, or its cost center's per-person limits when it has none.
        entitlements = [
            item.model_copy(update={"entitlement": with_inherited_limits(item.entitlement, book)})
            for item in await self._usage_entitlements(actor)
        ]
        quota_start = self._earliest_quota_window_start(entitlements, now).date()
        recent_start = (now - timedelta(hours=23)).date()
        generation_start = min(start, quota_start, recent_start)
        usage = await self._source.daily_usage(actor, entitlements, start=generation_start, end=end)
        measured = self._source.data_source != "simulated"
        # A row's figures reach back to the period's start, or to its longest quota's if earlier.
        self_hosted = await self._source.self_hosted(
            actor.tenant_id,
            [item.entitlement for item in entitlements],
            since=min(start, quota_start),
        )
        # The caller's model use through MCP servers: only their own share of each application's
        # calls. It's reported apart, because the applications' grants paid for it.
        behalf = await self._source.on_behalf_usage(actor, start=start, end=end) if measured else []
        behalf_models = await self._on_behalf_models(actor.tenant_id, behalf)
        freshness = await self._source.freshness(
            actor, entitlements, gateway_ids={use.gateway_id for use in behalf}
        )
        catalog = await load_environment_catalog(self._environments, actor.tenant_id)
        pricing = (
            await self._measured_pricing(
                actor,
                entitlements,
                usage,
                start=start,
                end=end,
                extra=sorted({key for model in behalf_models.values() for key in model.prices}),
            )
            if measured
            else None
        )

        timeline: list[UsageTimelinePoint] = []
        rows: list[UsageResourceRow] = []
        cost_excluded_resources = 0
        env_buckets: dict[str | None, _EnvironmentBucket] = {}

        for resolved in entitlements:
            entitlement = resolved.entitlement
            summary = _summary_for(resolved)
            linked_by = _linked_by(entitlement.binding)
            bound = linked_by is not None
            series = usage.get(entitlement.id)
            if not summary.available and series:
                remembered_cloud = next(
                    (point.azure_cloud for point in series.values() if point.azure_cloud), None
                )
                if remembered_cloud is not None:
                    summary = summary.model_copy(update={"azure_cloud": remembered_cloud})
            if pricing is not None:
                key, model = pricing.deployments.get(entitlement.id, (None, None))
                cost_note = pricing.note(entitlement, key, series)
            else:
                key = None
                model = await self._model_for(actor.tenant_id, entitlement)
                cost_note = _cost_note(entitlement, model, priced=not measured)
            attribution: UsageAttribution = (
                "simulated"
                if not measured
                else "measured"
                if series is not None
                else "unattributed"
            )
            report_figures = [
                (day, None if series is None else series.get(day)) for day in _days(start, end)
            ]
            present = [item for _, item in report_figures if item is not None]
            resource_cost: float | None = None
            point_costs: dict[date, float | None] = {}
            pool_members = None if pricing is None else pricing.members.get(entitlement.id)
            if cost_note is None and pricing is not None and pool_members is not None:
                resource_cost, point_costs, cost_note = pricing.price_pool_days(
                    pool_members, report_figures, end
                )
            elif cost_note is None and pricing is not None and key is not None:
                resource_cost, point_costs, cost_note = pricing.price_days(key, report_figures, end)
            elif cost_note is None:
                # Simulated figures use illustrative rates. A grant costs nothing until called.
                simulated_cost = 0.0
                for day, item in report_figures:
                    if item is None:
                        continue
                    value = _price(model, item.prompt_tokens, item.completion_tokens)
                    point_costs[day] = value
                    simulated_cost += value or 0.0
                resource_cost = simulated_cost
            if cost_note is not None:
                cost_excluded_resources += 1
            resource_requests = _sum_optional(item.requests for item in present)
            resource_prompt = _sum_optional(item.prompt_tokens for item in present)
            resource_completion = _sum_optional(item.completion_tokens for item in present)
            resource_tokens = _sum_optional(item.total_tokens for item in present)
            if series is None:
                resource_requests = None
                resource_prompt = None
                resource_completion = None
                resource_tokens = None
                resource_cost = None

            for day, item in report_figures:
                point_cost = None if item is None else point_costs.get(day)
                timeline.append(
                    UsageTimelinePoint(
                        date=day.isoformat(),
                        entitlement_id=entitlement.id,
                        azure_cloud=summary.azure_cloud,
                        environment=summary.environment,
                        requests=None if item is None else item.requests,
                        prompt_tokens=None if item is None else item.prompt_tokens,
                        completion_tokens=None if item is None else item.completion_tokens,
                        total_tokens=None if item is None else item.total_tokens,
                        estimated_cost=None if point_cost is None else round(point_cost, 6),
                        throttled=None if item is None else item.throttled,
                        quota_refused=None if item is None else item.quota_refused,
                        errors=None if item is None else item.errors,
                        peak_minute_tokens=None if item is None else item.peak_minute_tokens,
                        peak_minute_requests=None if item is None else item.peak_minute_requests,
                    )
                )

            peak_tokens = _max_optional(item.peak_minute_tokens for item in present)
            peak_requests = _max_optional(item.peak_minute_requests for item in present)
            quotas = self._quotas(entitlement, series, now, measured=measured)
            row = UsageResourceRow(
                azure_cloud=summary.azure_cloud,
                entitlement_id=entitlement.id,
                resource=entitlement.resource,
                resource_summary=summary,
                environment=summary.environment,
                via=resolved.via,
                via_group_name=resolved.via_group_name,
                enabled=entitlement.enabled,
                bound=bound,
                linked_by=linked_by,
                attribution=attribution,
                model=model,
                requests=resource_requests,
                prompt_tokens=resource_prompt,
                completion_tokens=resource_completion,
                total_tokens=resource_tokens,
                estimated_cost=None if resource_cost is None else round(resource_cost, 4),
                cost_note=cost_note,
                quotas=quotas,
                rate_limits=self._rate_limits(
                    entitlement,
                    peak_tokens=peak_tokens if measured else None,
                    peak_requests=peak_requests if measured else None,
                ),
                throttled=_sum_optional(item.throttled for item in present),
                quota_refused=_sum_optional(item.quota_refused for item in present),
                errors=_sum_optional(item.errors for item in present),
                peak_minute_tokens=peak_tokens,
                peak_minute_requests=peak_requests,
                last_used_at=_last_seen(series),
                recent_hours=_recent_hours(series, now) if measured and series else [],
                cost_center=book.ref(entitlement.cost_center_id),
                self_hosted=self_hosted.get(entitlement.id),
            )
            rows.append(row)

            bucket = env_buckets.setdefault(summary.environment, _EnvironmentBucket())
            bucket.resources += 1
            if row.attribution == "unattributed":
                bucket.unmeasured_resources += 1
            if row.requests is not None:
                bucket.requests += row.requests
            if row.prompt_tokens is not None:
                bucket.prompt_tokens += row.prompt_tokens
            if row.completion_tokens is not None:
                bucket.completion_tokens += row.completion_tokens
            if row.total_tokens is not None:
                bucket.total_tokens += row.total_tokens
            if row.estimated_cost is not None:
                bucket.estimated_cost = (bucket.estimated_cost or 0.0) + row.estimated_cost
            if row.cost_note is not None:
                bucket.cost_excluded_resources += 1

        by_environment = [
            UsageEnvironmentBreakdown(
                environment=environment,
                resources=bucket.resources,
                requests=bucket.requests,
                prompt_tokens=bucket.prompt_tokens,
                completion_tokens=bucket.completion_tokens,
                total_tokens=bucket.total_tokens,
                estimated_cost=None
                if bucket.estimated_cost is None
                else round(bucket.estimated_cost, 4),
                cost_excluded_resources=bucket.cost_excluded_resources,
                unmeasured_resources=bucket.unmeasured_resources,
            )
            for environment, bucket in sorted(
                env_buckets.items(), key=lambda item: _environment_sort(catalog, item[0])
            )
        ]
        estimated_costs = [row.estimated_cost for row in rows if row.estimated_cost is not None]
        last_used = [row.last_used_at for row in rows if row.last_used_at is not None]
        totals = UsageTotals(
            requests=sum(row.requests or 0 for row in rows),
            prompt_tokens=sum(row.prompt_tokens or 0 for row in rows),
            completion_tokens=sum(row.completion_tokens or 0 for row in rows),
            total_tokens=sum(row.total_tokens or 0 for row in rows),
            estimated_cost=round(sum(estimated_costs), 4) if estimated_costs else None,
            cost_excluded_resources=cost_excluded_resources,
            throttled=sum(row.throttled or 0 for row in rows) if measured else None,
            quota_refused=sum(row.quota_refused or 0 for row in rows) if measured else None,
            errors=sum(row.errors or 0 for row in rows) if measured else None,
            last_used_at=max(last_used) if last_used else None,
        )
        behalf_rows = await self._on_behalf_rows(
            actor.tenant_id, behalf, behalf_models, pricing, book, start=start, end=end
        )
        pricing_basis: PricingBasis = (
            pricing.pricing_basis() if pricing is not None else "publicSeed"
        )
        return MyUsageReport(
            data_source=self._source.data_source,
            period=period,
            start=start.isoformat(),
            end=end.isoformat(),
            generated_at=now,
            currency="USD",
            pricing_basis=pricing_basis,
            totals=totals,
            timeline=timeline,
            by_environment=by_environment,
            by_resource=rows,
            notes=_notes(
                data_source=self._source.data_source,
                unbound=sum(1 for row in rows if row.attribution == "unattributed")
                if measured
                else sum(
                    1 for item in entitlements if _linked_by(item.entitlement.binding) is None
                ),
                cost_excluded=cost_excluded_resources,
                freshness=freshness,
                priced=pricing is not None,
                reserved=pricing is not None and pricing.reserved,
                pricing_basis=pricing_basis,
            ),
            freshness=freshness,
            recent_hours=_combine_hours([row.recent_hours for row in rows], now)
            if measured
            else [],
            cost_centers=(
                await self._cost_center_usage(actor, entitlements, book, now) if measured else []
            ),
            on_behalf=behalf_rows,
        )

    async def notification_entitlements(self, actor: Actor) -> list[ResolvedEntitlement]:
        """Current eligible report subjects, also used for producer publication revalidation."""

        book = await load_book(self._cost_centers, actor.tenant_id)
        return [
            item.model_copy(
                update={"entitlement": with_inherited_limits(item.entitlement, book)}
            )
            for item in await self._usage_entitlements(actor)
            if item.entitlement.enabled
            and item.entitlement.revocation is None
            and item.effective
            and (item.resource_summary is None or item.resource_summary.available)
        ]

    async def notification_context(
        self, actor: Actor, *, start: date, end: date
    ) -> NotificationUsageContext:
        """Calendar producers reuse the portal's exact visibility, attribution and pricing.

        Dates are inclusive UTC query bounds, not the summary's local accounting boundaries.
        Hour slicing and conservative completeness checks belong to the notification source.
        """

        if end < start:
            raise ValueError("Usage query dates must be ordered")
        entitlements = await self.notification_entitlements(actor)
        measured = self._source.data_source == "logAnalytics"
        series: UsageSeries = {}
        if measured:
            if isinstance(self._source, RollupUsageSource):
                series = await self._source.notification_daily_usage(
                    actor, entitlements, start=start, end=end
                )
            else:
                series = await self._source.daily_usage(actor, entitlements, start=start, end=end)
        freshness = await self._source.freshness(actor, entitlements) if measured else None
        coverage_start, through = (
            await self._source.notification_coverage(actor, entitlements)
            if isinstance(self._source, RollupUsageSource)
            else (None, None)
        )
        pricing = (
            await self._measured_pricing(actor, entitlements, series, start=start, end=end)
            if measured
            else None
        )
        costs: dict[str, Mapping[date, float | None]] = {}
        if pricing is not None:
            for item in entitlements:
                grant = item.entitlement
                figures = [
                    (day, (series.get(grant.id) or {}).get(day)) for day in _days(start, end)
                ]
                key, _ = pricing.deployments.get(grant.id, (None, None))
                if grant.id in pricing.unobservable_grants:
                    costs[grant.id] = {day: None for day, _ in figures}
                    continue
                members = pricing.members.get(grant.id)
                if members is not None:
                    _, points, note = pricing.price_pool_days(members, figures, end)
                    costs[grant.id] = {
                        day: value if note is None else None for day, value in points.items()
                    }
                elif key is not None:
                    _, points, _ = pricing.price_days(key, figures, end)
                    costs[grant.id] = points
                costs[grant.id] = {
                    day: (
                        value
                        if (point_usage := (series.get(grant.id) or {}).get(day)) is not None
                        and point_usage.metered_requests is not None
                        and point_usage.successful_requests is not None
                        and point_usage.metered_requests >= point_usage.successful_requests
                        else None
                    )
                    for day, value in costs.get(grant.id, {}).items()
                }
        return NotificationUsageContext(
            entitlements=entitlements,
            series=series,
            costs=costs,
            freshness=freshness,
            coverage_start=coverage_start,
            through=through,
            measured=measured,
            shared_monthly=(
                await self._cost_center_usage(
                    actor, entitlements, await load_book(self._cost_centers, actor.tenant_id),
                    self._clock().astimezone(UTC),
                )
                if measured
                else []
            ),
        )

    async def _on_behalf_models(
        self, tenant_id: str, uses: Sequence[OnBehalfUse]
    ) -> dict[tuple[str, str, str], _OnBehalfModel]:
        """What MOSAIC knows of each model resource of the caller's MCP model use, by resource.

        A pool model's calls are priced at the deployments that served them, so those are priced
        too, current or not.
        """

        found: dict[tuple[str, str, str], _OnBehalfModel] = {}
        for use in uses:
            resource = _on_behalf_resource(use)
            known = _resource_key(resource)
            model = found.get(known)
            if model is None:
                model = found[known] = await self._on_behalf_model(
                    tenant_id, resource, use.model_api
                )
            if model.members is not None:
                model.prices.update(use.metrics.members or {})
        return found

    async def _on_behalf_model(
        self, tenant_id: str, resource: EntitlementResource, api: RolledUpApi | None
    ) -> _OnBehalfModel:
        """A resource's deployment and model, or a pool model's deployments, name and state.

        A resource MOSAIC can't follow to a deployment falls back to the deployment its model API
        fronted on the gateway, as the rollups last knew it.
        """

        if resource.kind == EntitlementResourceKind.POOL_MODEL:
            pool = (
                await self._gateways.get_model_pool(tenant_id, resource.scope_id)
                if resource.scope_id
                else None
            )
            pool_model = pool.pool_model(resource.id) if pool is not None else None
            if pool is None or pool_model is None:
                return _OnBehalfModel(members=[], display_name=UNKNOWN_POOL_MODEL)
            return _OnBehalfModel(
                model=_pool_model_name(pool_model),
                members=[
                    deployment_key(member.model_endpoint_id, member.deployment_name)
                    for member in pool_model.active_members()
                ],
                display_name=pool_model.display_name,
                available=pool_model_offered(pool, resource.id),
                prices={
                    deployment_key(member.model_endpoint_id, member.deployment_name)
                    for member in pool_model.members
                },
            )
        key, model = await self._deployment_for_resource(tenant_id, resource)
        if key is None and api is not None and api.deployment_key is not None:
            key = api.deployment_key
            model = await self._observed_model_name(
                tenant_id, api.model_endpoint_id or "", api.deployment_name or ""
            )
        return _OnBehalfModel(key=key, model=model, prices={key} if key else set())

    async def _on_behalf_rows(
        self,
        tenant_id: str,
        uses: Sequence[OnBehalfUse],
        models: Mapping[tuple[str, str, str], _OnBehalfModel],
        pricing: _MeasuredPricing | None,
        book: CostCenterBook,
        *,
        start: date,
        end: date,
    ) -> list[UsageOnBehalfRow]:
        """The caller's model use through MCP servers, a row per server, model and cost center.

        Each row is priced through its model's deployment, as the caller's own model rows are,
        and names the cost center of the application's grant, which paid for it. A pool model's
        calls are priced at the deployment that served each, and the row names the model alone:
        never its pool, nor where its calls ran.
        """

        if not uses:
            return []
        gateways = {
            gateway.id: gateway for gateway in await self._gateways.list_gateways(tenant_id)
        }
        charged = await self._charged_cost_centers(tenant_id, uses)
        groups: dict[tuple[str, ...], _OnBehalfGroup] = {}
        for use in uses:
            resource = _on_behalf_resource(use)
            cost_center_id = charged.get(use.record.entitlement_id if use.record else "")
            group_key = (
                use.gateway_id,
                use.mcp_api,
                *_resource_key(resource),
                cost_center_id or "",
            )
            group = groups.get(group_key)
            if group is None:
                group = groups[group_key] = _OnBehalfGroup(
                    first=use, resource=resource, cost_center_id=cost_center_id
                )
            day = group.days.setdefault(use.day, DailyUsage(0, 0, 0, tokens=0))
            _add_metrics(day, use.metrics)
        rows: list[UsageOnBehalfRow] = []
        for group in groups.values():
            use = group.first
            known = models.get(_resource_key(group.resource)) or _OnBehalfModel()
            figures = [(day, group.days.get(day)) for day in _days(start, end)]
            present = [usage for _, usage in figures if usage is not None]
            cost: float | None = None
            note: str | None
            if pricing is None:
                note = "No price list yet."
            elif group.resource.kind == EntitlementResourceKind.PRODUCT:
                note = PRODUCT_COST_NOTE
            elif (
                use.model_api is not None and use.model_api.cost_telemetry == "aggregateOnly"
            ) or await self._unobservable_cost(tenant_id, group.resource):
                note = BEDROCK_COST_NOTE
            elif known.members is not None:
                cost, _, note = pricing.price_pool_days(known.members, figures, end)
            elif known.key is None:
                note = UNKNOWN_DEPLOYMENT_NOTE
            else:
                cost, _, note = pricing.price_days(known.key, figures, end)
            gateway = gateways.get(use.gateway_id)
            if known.members is not None:
                display_name = known.display_name or UNKNOWN_POOL_MODEL
                available = known.available and gateway is not None
            else:
                display_name = (
                    use.model_api.display_name
                    if use.model_api
                    else (use.record.resource_name if use.record else None)
                ) or UNKNOWN_MODEL_API
                available = use.model_api is not None and use.model_api.removed_at is None
            seen = [usage.last_seen for usage in present if usage.last_seen is not None]
            rows.append(
                UsageOnBehalfRow(
                    key="|".join(
                        [
                            f"{use.gateway_id}/{use.mcp_api}",
                            f"{group.resource.kind}:{group.resource.id}",
                            group.cost_center_id or "",
                        ]
                    ),
                    mcp_server=ResourceSummary(
                        azure_cloud=gateway.azure_cloud
                        if gateway
                        else use.record.azure_cloud
                        if use.record
                        else "commercial",
                        kind=EntitlementResourceKind.MCP_SERVER,
                        id=use.mcp.resource_id if use.mcp else use.mcp_api,
                        display_name=use.mcp.display_name if use.mcp else use.mcp_api,
                        gateway_id=use.gateway_id,
                        gateway_name=gateway.name if gateway else None,
                        environment=gateway.environment if gateway else None,
                        available=use.mcp is not None and use.mcp.removed_at is None,
                    ),
                    resource=ResourceSummary(
                        azure_cloud=gateway.azure_cloud
                        if gateway
                        else use.record.azure_cloud
                        if use.record
                        else "commercial",
                        kind=group.resource.kind,
                        id=group.resource.id,
                        scope_id=group.resource.scope_id,
                        display_name=display_name,
                        gateway_id=use.gateway_id,
                        gateway_name=gateway.name if gateway else None,
                        environment=gateway.environment if gateway else None,
                        available=available,
                    ),
                    model=known.model,
                    requests=sum(usage.requests or 0 for usage in present),
                    prompt_tokens=sum(usage.prompt_tokens or 0 for usage in present),
                    completion_tokens=sum(usage.completion_tokens or 0 for usage in present),
                    total_tokens=sum(usage.total_tokens or 0 for usage in present),
                    estimated_cost=None if cost is None else round(cost, 4),
                    cost_note=note,
                    cost_center=_cost_center_ref(book, use.record, group.cost_center_id),
                    last_used_at=max(seen) if seen else None,
                )
            )
        return sorted(
            rows,
            key=lambda row: (
                (row.mcp_server.display_name or "").casefold(),
                (row.resource.display_name or "").casefold(),
                row.cost_center.name.casefold() if row.cost_center else "",
                row.key,
            ),
        )

    async def _charged_cost_centers(
        self, tenant_id: str, uses: Sequence[OnBehalfUse]
    ) -> dict[str, str | None]:
        """The cost center each application grant charges, by grant, as its record copied it.

        A record copied before cost centers names none, so the grant itself is read for those.
        """

        charged: dict[str, str | None] = {}
        for use in uses:
            record = use.record
            if record is None or record.entitlement_id in charged:
                continue
            cost_center_id = record.cost_center_id
            if not cost_center_id and self._grants is not None:
                grant = await self._grants.get_entitlement(tenant_id, record.entitlement_id)
                cost_center_id = grant.cost_center_id if grant else None
            charged[record.entitlement_id] = cost_center_id
        return charged

    async def _center_totals(
        self,
        tenant_id: str,
        grants: Sequence[Entitlement],
        self_hosted: Mapping[str, SelfHostedUsage],
        now: datetime,
    ) -> tuple[UsageMetrics, dict[tuple[str, str, str], UsageMetrics]] | None:
        """This month so far over every one of a cost center's grants, and by exact resource.

        ``self_hosted`` marks the figures that include a self-hosted gateway, even one that has
        reported no calls.
        """

        totals = await self._source.grant_totals(
            tenant_id, grants, start=month_start(now.date()), end=now.date()
        )
        if totals is None:
            return None
        overall = UsageMetrics()
        by_resource: dict[tuple[str, str, str], UsageMetrics] = defaultdict(UsageMetrics)
        for grant in grants:
            metrics = totals.get(grant.id)
            if grant.id in self_hosted:
                metrics = (metrics or UsageMetrics()).model_copy(update={"best_effort": True})
            if metrics is None:
                continue
            overall.add(metrics)
            resource = grant.resource
            by_resource[(str(resource.kind), resource.id, resource.scope_id or "")].add(metrics)
        return overall, by_resource

    async def center_resource_use(
        self, tenant_id: str, cost_center_id: str
    ) -> dict[tuple[str, str, str], UsageMetrics] | None:
        """One cost center's month so far by (kind, ID, scope), for its pooled quotas.

        Callers must have authorized the person for the whole cost center first. None when this
        deployment doesn't measure usage.
        """

        if self._grants is None:
            return None
        everyone = await self._grants.list_entitlements(tenant_id)
        grants = [item for item in everyone if item.cost_center_id == cost_center_id]
        now = self._clock().astimezone(UTC)
        totals = await self._center_totals(
            tenant_id,
            grants,
            await self._source.self_hosted(tenant_id, grants, since=month_start(now.date())),
            now,
        )
        return totals[1] if totals is not None else None

    async def _cost_center_usage(
        self,
        actor: Actor,
        entitlements: Sequence[ResolvedEntitlement],
        book: CostCenterBook,
        now: datetime,
    ) -> list[CostCenterUsage]:
        """Each of the caller's cost centers' month so far, totalled over everyone's calls.

        Only cost centers the caller holds an enabled grant under, and only totals: the figures
        are summed over every grant charged to the cost center, so nothing in them is any one
        person's. Someone whose grants were turned off or revoked no longer sees its totals. A
        resource's own total is shown only against a pooled quota on it, which is what it's for:
        without one, a model that one other person uses would show their use.
        """

        if self._grants is None:
            return []
        mine: dict[str, list[ResolvedEntitlement]] = defaultdict(list)
        for item in entitlements:
            if not item.entitlement.enabled or item.entitlement.revocation is not None:
                continue
            mine[item.entitlement.cost_center_id].append(item)
        if not mine:
            return []
        everyone = await self._grants.list_entitlements(actor.tenant_id)
        first = month_start(now.date())
        self_hosted = await self._source.self_hosted(actor.tenant_id, everyone, since=first)
        found: list[CostCenterUsage] = []
        for cost_center_id, held in sorted(mine.items()):
            cost_center = book.get(cost_center_id)
            if cost_center is None:
                continue
            totals = await self._center_totals(
                actor.tenant_id,
                [item for item in everyone if item.cost_center_id == cost_center_id],
                self_hosted,
                now,
            )
            if totals is None:
                continue
            overall, by_resource = totals
            resources: list[CostCenterResourceUsage] = []
            seen: set[tuple[str, str, str]] = set()
            for item in held:
                resource = item.entitlement.resource
                key = (str(resource.kind), resource.id, resource.scope_id or "")
                if key in seen:
                    continue
                seen.add(key)
                limit = cost_center.limit_for(resource)
                pool = limit.pool if limit is not None else None
                if pool is None:
                    continue
                metrics = by_resource.get(key) or UsageMetrics()
                is_mcp = resource.kind == EntitlementResourceKind.MCP_SERVER
                shares = [
                    used / allowed
                    for used, allowed in (
                        (metrics.total_tokens, pool.monthly_tokens if pool else None),
                        (metrics.requests, pool.monthly_calls if pool else None),
                    )
                    if allowed
                ]
                resources.append(
                    CostCenterResourceUsage(
                        resource=resource,
                        display_name=(
                            item.resource_summary.display_name if item.resource_summary else None
                        ),
                        requests=metrics.requests,
                        total_tokens=None if is_mcp else metrics.total_tokens,
                        pool_tokens=pool.monthly_tokens if pool else None,
                        pool_calls=pool.monthly_calls if pool else None,
                        utilization=round(max(shares), 4) if shares else None,
                        best_effort=metrics.best_effort,
                    )
                )
            found.append(
                CostCenterUsage(
                    cost_center=cost_center.ref(),
                    month_start=first,
                    requests=overall.requests,
                    total_tokens=overall.total_tokens,
                    resources=sorted(
                        resources,
                        key=lambda row: ((row.display_name or "").casefold(), row.resource.id),
                    ),
                    best_effort=overall.best_effort,
                )
            )
        return sorted(
            found, key=lambda item: (item.cost_center.name.casefold(), item.cost_center.id)
        )

    def _earliest_quota_window_start(
        self, entitlements: Sequence[ResolvedEntitlement], now: datetime
    ) -> datetime:
        starts = [now]
        for resolved in entitlements:
            for _, _, period in quota_definitions(resolved.entitlement):
                starts.append(current_window(now, period)[0])
        return min(starts)

    async def _usage_entitlements(self, actor: Actor) -> Sequence[ResolvedEntitlement]:
        # The portal access list hides disabled grants, but the usage contract shows them with
        # explicit zero usage so users understand the grant exists but is not active.
        return await self._portal.my_entitlements(actor, include_disabled=True)

    async def _deployment_for(
        self, tenant_id: str, entitlement: Entitlement
    ) -> tuple[str | None, str | None]:
        """The deployment a grant's calls reach, keyed as rollups key it, and its model."""

        return await self._deployment_for_resource(tenant_id, entitlement.resource)

    async def _unobservable_cost(self, tenant_id: str, resource: EntitlementResource) -> bool:
        if resource.kind != EntitlementResourceKind.MODEL_API:
            return False
        api = await self._gateways.get_model_api(tenant_id, resource.id)
        if api is None or api.publication_id is None:
            return False
        publication = await self._gateways.get_publication(tenant_id, api.publication_id)
        return publication is not None and publication.provider == "awsBedrock"

    async def _deployment_for_resource(
        self, tenant_id: str, resource: EntitlementResource
    ) -> tuple[str | None, str | None]:
        """The deployment calls to a resource reach, keyed as rollups key it, and its model."""

        if resource.kind == EntitlementResourceKind.MODEL_API:
            model_api = await self._gateways.get_model_api(tenant_id, resource.id)
            if model_api is None or model_api.publication_id is None:
                return None, None
            publication = await self._gateways.get_publication(tenant_id, model_api.publication_id)
            if publication is None:
                return None, None
            model = await self._observed_model_name(
                tenant_id, publication.model_endpoint_id, publication.deployment_name
            )
            return (
                deployment_key(publication.model_endpoint_id, publication.deployment_name),
                model,
            )
        if resource.kind == EntitlementResourceKind.MODEL_DEPLOYMENT and resource.scope_id:
            model = await self._observed_model_name(tenant_id, resource.scope_id, resource.id)
            return deployment_key(resource.scope_id, resource.id), model
        if resource.kind == EntitlementResourceKind.POOL_MODEL:
            # Many deployments serve a pool model, so it has no one deployment to name.
            return None, _pool_model_name(await self._pool_model_for(tenant_id, resource))
        return None, None

    async def _pool_model_for(
        self, tenant_id: str, resource: EntitlementResource
    ) -> PoolModel | None:
        if resource.kind != EntitlementResourceKind.POOL_MODEL or not resource.scope_id:
            return None
        pool = await self._gateways.get_model_pool(tenant_id, resource.scope_id)
        return None if pool is None else pool.pool_model(resource.id)

    async def _model_for(self, tenant_id: str, entitlement: Entitlement) -> str | None:
        return (await self._deployment_for(tenant_id, entitlement))[1]

    async def _observed_model_name(
        self, tenant_id: str, endpoint_id: str, deployment_name: str
    ) -> str | None:
        deployments = await self._endpoints.list_observed_for_endpoint(
            ObservedModelDeployment,
            tenant_id,
            endpoint_id,
            "observedModelDeployment",
        )
        for deployment in deployments:
            if deployment.deployment_name == deployment_name or deployment.id == deployment_name:
                return deployment.model_name
        return None

    def _quotas(
        self,
        entitlement: Entitlement,
        series: Mapping[date, DailyUsage] | None,
        now: datetime,
        *,
        measured: bool,
    ) -> list[UsageQuota]:
        is_mcp = entitlement.resource.kind == EntitlementResourceKind.MCP_SERVER
        quotas: list[UsageQuota] = []
        for metric, limit, period in quota_definitions(entitlement):
            window_start, window_end = current_window(now, period)
            partial = False
            used: float | None
            if series is None or (is_mcp and metric == "tokens"):
                used = None
            elif period == "Hourly":
                today = series.get(now.date())
                if today is None:
                    used = None
                elif measured:
                    slot = today.hours.get(now.hour)
                    used = float(_hour_value(slot, metric) if slot else 0)
                else:
                    used = (_metric_value(today, metric) or 0) / 24
            elif period == "Daily":
                today = series.get(now.date())
                used = None if today is None else float(_metric_value(today, metric) or 0)
            else:
                window_days = _days(window_start.date(), now.date())
                known = [series[day] for day in window_days if day in series]
                partial = measured and len(known) < len(window_days)
                used = (
                    float(sum(_metric_value(usage, metric) or 0 for usage in known))
                    if known or not measured
                    else None
                )
            quotas.append(
                UsageQuota(
                    metric=metric,
                    limit=limit,
                    period=period,
                    window_start=window_start,
                    window_end=window_end,
                    used=None if used is None else round(used, 4),
                    utilization=None if used is None else round(used / limit, 4),
                    partial=partial and used is not None,
                )
            )
        return quotas

    def _rate_limits(
        self,
        entitlement: Entitlement,
        *,
        peak_tokens: int | None = None,
        peak_requests: int | None = None,
    ) -> list[UsageRateLimit]:
        enforcement = entitlement.enforcement
        if enforcement is None:
            return []
        limits: list[UsageRateLimit] = []
        if enforcement.tokens and enforcement.tokens.tokens_per_minute:
            limit = enforcement.tokens.tokens_per_minute
            limits.append(
                UsageRateLimit(
                    metric="tokens",
                    limit=limit,
                    window_seconds=60,
                    peak=peak_tokens,
                    utilization=None if peak_tokens is None else round(peak_tokens / limit, 4),
                )
            )
        if (
            enforcement.requests
            and enforcement.requests.calls
            and enforcement.requests.renewal_period_seconds
        ):
            limit = enforcement.requests.calls
            window = enforcement.requests.renewal_period_seconds
            # Peaks are measured per minute, so they only compare with a per-minute limit.
            peak = peak_requests if window == 60 else None
            limits.append(
                UsageRateLimit(
                    metric="requests",
                    limit=limit,
                    window_seconds=window,
                    peak=peak,
                    utilization=None if peak is None else round(peak / limit, 4),
                )
            )
        return limits


@dataclass
class _EnvironmentBucket:
    resources: int = 0
    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: float | None = None
    cost_excluded_resources: int = 0
    unmeasured_resources: int = 0


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


def _digest(actor: Actor, entitlement_id: str, day: date) -> str:
    return hashlib.sha256(
        f"{actor.tenant_id}|{actor.object_id}|{entitlement_id}|{day.isoformat()}".encode()
    ).hexdigest()


def _fraction(hex_value: str) -> float:
    return int(hex_value, 16) / float(16 ** len(hex_value) - 1)


def _environment_multiplier(catalog: EnvironmentCatalog, environment: str | None) -> float:
    if is_production(catalog, environment):
        return 4.0
    if environment in {None, "development", "sandbox"}:
        return 0.8
    return 2.0


def _summary_for(resolved: ResolvedEntitlement) -> ResourceSummary:
    if resolved.resource_summary is not None:
        return resolved.resource_summary
    resource = resolved.entitlement.resource
    return ResourceSummary(
        kind=resource.kind,
        id=resource.id,
        scope_id=resource.scope_id,
        display_name="Unavailable resource",
        available=False,
    )


def _zero_usage(is_mcp: bool) -> DailyUsage:
    return DailyUsage(
        requests=0,
        prompt_tokens=None if is_mcp else 0,
        completion_tokens=None if is_mcp else 0,
    )


def _metric_value(usage: DailyUsage, metric: Metric) -> int | None:
    if metric == "requests":
        return usage.requests
    return usage.total_tokens


def _hour_value(slot: UsageHour, metric: Metric) -> int:
    return slot.requests if metric == "requests" else slot.total_tokens


def _max_optional(values: Iterable[int | None]) -> int | None:
    present = [value for value in values if value is not None]
    return max(present) if present else None


def _last_seen(series: Mapping[date, DailyUsage] | None) -> datetime | None:
    if not series:
        return None
    seen = [usage.last_seen for usage in series.values() if usage.last_seen is not None]
    return max(seen) if seen else None


def _recent_hour_starts(now: datetime) -> list[datetime]:
    current = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    return [current - timedelta(hours=offset) for offset in range(23, -1, -1)]


def _recent_hours(series: Mapping[date, DailyUsage], now: datetime) -> list[UsageHourPoint]:
    """The last 24 UTC hours, the current one included, for one grant."""

    points: list[UsageHourPoint] = []
    for hour in _recent_hour_starts(now):
        usage = series.get(hour.date())
        if usage is None:
            points.append(
                UsageHourPoint(
                    hour=hour,
                    requests=None,
                    total_tokens=None,
                    throttled=None,
                    quota_refused=None,
                    errors=None,
                    peak_minute_tokens=None,
                    peak_minute_requests=None,
                )
            )
            continue
        slot = usage.hours.get(hour.hour) or UsageHour(hour=hour.hour)
        metered = usage.tokens is not None
        points.append(
            UsageHourPoint(
                hour=hour,
                requests=slot.requests,
                total_tokens=slot.total_tokens if metered else None,
                throttled=slot.throttled,
                quota_refused=slot.quota,
                errors=slot.errors,
                peak_minute_tokens=slot.peak_minute_tokens if metered else None,
                peak_minute_requests=slot.peak_minute_requests,
            )
        )
    return points


def _combine_hours(
    per_grant: Sequence[Sequence[UsageHourPoint]], now: datetime
) -> list[UsageHourPoint]:
    """Every grant's last 24 hours added together. Peaks are each hour's busiest grant."""

    combined: list[UsageHourPoint] = []
    for index, hour in enumerate(_recent_hour_starts(now)):
        points = [hours[index] for hours in per_grant if len(hours) > index]
        combined.append(
            UsageHourPoint(
                hour=hour,
                requests=_sum_optional(point.requests for point in points),
                total_tokens=_sum_optional(point.total_tokens for point in points),
                throttled=_sum_optional(point.throttled for point in points),
                quota_refused=_sum_optional(point.quota_refused for point in points),
                errors=_sum_optional(point.errors for point in points),
                peak_minute_tokens=_max_optional(point.peak_minute_tokens for point in points),
                peak_minute_requests=_max_optional(point.peak_minute_requests for point in points),
            )
        )
    return combined


def _scale_metric_to(usage: DailyUsage, metric: Metric, cap: int) -> None:
    value = _metric_value(usage, metric)
    if value is not None and value > cap:
        _scale_metric_by(usage, metric, cap / value if value else 0.0)


def _scale_tokens_to(usage: DailyUsage, cap: int) -> None:
    _scale_metric_to(usage, "tokens", cap)


def _scale_requests_to(usage: DailyUsage, cap: int) -> None:
    _scale_metric_to(usage, "requests", cap)


def _scale_metric_by(usage: DailyUsage, metric: Metric, factor: float) -> None:
    if metric == "requests":
        if usage.requests is not None:
            usage.requests = int(usage.requests * factor)
        return
    if usage.prompt_tokens is not None:
        usage.prompt_tokens = int(usage.prompt_tokens * factor)
    if usage.completion_tokens is not None:
        usage.completion_tokens = int(usage.completion_tokens * factor)


def _window_start_for(day: date, period: QuotaPeriod) -> date:
    if period in {"Hourly", "Daily"}:
        return day
    if period == "Weekly":
        return day - timedelta(days=day.weekday())
    if period == "Monthly":
        return date(day.year, day.month, 1)
    return date(day.year, 1, 1)


def _window_last_day_for(day: date, period: QuotaPeriod) -> date:
    if period in {"Hourly", "Daily"}:
        return day
    if period == "Weekly":
        return _window_start_for(day, period) + timedelta(days=6)
    if period == "Monthly":
        following = (
            date(day.year + 1, 1, 1) if day.month == 12 else date(day.year, day.month + 1, 1)
        )
        return following - timedelta(days=1)
    return date(day.year, 12, 31)


def _generation_range(entitlement: Entitlement, start: date, end: date) -> tuple[date, date]:
    first, last = start, end
    for _, _, period in quota_definitions(entitlement):
        first = min(first, _window_start_for(start, period))
        last = max(last, _window_last_day_for(end, period))
    return first, last


def current_window(now: datetime, period: QuotaPeriod) -> tuple[datetime, datetime]:
    current = now.astimezone(UTC)
    if period == "Hourly":
        start = current.replace(minute=0, second=0, microsecond=0)
        return start, start + timedelta(hours=1)
    if period == "Daily":
        start = datetime.combine(current.date(), time.min, tzinfo=UTC)
        return start, start + timedelta(days=1)
    if period == "Weekly":
        start_date = current.date() - timedelta(days=current.weekday())
        start = datetime.combine(start_date, time.min, tzinfo=UTC)
        return start, start + timedelta(days=7)
    if period == "Monthly":
        start = datetime(current.year, current.month, 1, tzinfo=UTC)
        end = (
            datetime(current.year + 1, 1, 1, tzinfo=UTC)
            if current.month == 12
            else datetime(current.year, current.month + 1, 1, tzinfo=UTC)
        )
        return start, end
    start = datetime(current.year, 1, 1, tzinfo=UTC)
    return start, datetime(current.year + 1, 1, 1, tzinfo=UTC)


def quota_definitions(entitlement: Entitlement) -> list[tuple[Metric, int, QuotaPeriod]]:
    enforcement = entitlement.enforcement
    if enforcement is None:
        return []
    quotas: list[tuple[Metric, int, QuotaPeriod]] = []
    if (
        enforcement.tokens
        and enforcement.tokens.token_quota
        and enforcement.tokens.token_quota_period
    ):
        quotas.append(
            ("tokens", enforcement.tokens.token_quota, enforcement.tokens.token_quota_period)
        )
    if (
        enforcement.requests
        and enforcement.requests.call_quota
        and enforcement.requests.call_quota_period
    ):
        quotas.append(
            ("requests", enforcement.requests.call_quota, enforcement.requests.call_quota_period)
        )
    return quotas


def _normalize_model(model: str) -> str:
    return re.sub(r"[^a-z0-9.-]+", "", model.casefold())


def _pool_model_name(pool_model: PoolModel | None) -> str | None:
    """The model a pool model's deployments all serve, which is what a user knows it as."""

    if pool_model is None:
        return None
    return pool_model.model_name or pool_model.public_name


def _rate_for(model: str | None) -> tuple[float, float] | None:
    if model is None:
        return None
    normalized = _normalize_model(model)
    for prefix, rate in sorted(_ILLUSTRATIVE_MODEL_RATES.items(), key=lambda item: -len(item[0])):
        if normalized.startswith(prefix):
            return rate
    return None


def _price(
    model: str | None, prompt_tokens: int | None, completion_tokens: int | None
) -> float | None:
    rate = _rate_for(model)
    if rate is None or prompt_tokens is None or completion_tokens is None:
        return None
    prompt_rate, completion_rate = rate
    return round(prompt_tokens / 1000 * prompt_rate + completion_tokens / 1000 * completion_rate, 4)


def _cost_note(entitlement: Entitlement, model: str | None, *, priced: bool) -> str | None:
    kind = entitlement.resource.kind
    if kind == EntitlementResourceKind.MCP_SERVER:
        return MCP_COST_NOTE
    if kind == EntitlementResourceKind.PRODUCT:
        return PRODUCT_COST_NOTE
    if not priced:
        return "No price list yet."
    if model is None:
        return "MOSAIC doesn't know which model this API calls."
    if _rate_for(model) is None:
        return f'No illustrative rate for model "{model}".'
    return None


def _sum_optional(values: Iterable[int | None]) -> int | None:
    present = [value for value in values if value is not None]
    if not present:
        return None
    return sum(present)


def _environment_sort(catalog: EnvironmentCatalog, environment: str | None) -> tuple[int, str]:
    if environment is None:
        return (100_000, "")
    for definition in catalog.environments:
        if definition.key == environment:
            return (definition.order, definition.key)
    return (50_000, environment)


def _linked_by(binding: EntitlementBinding | None) -> Literal["gatewayLog", "subscription"] | None:
    if binding is None:
        return None
    if binding.attribution_key is not None:
        return "gatewayLog"
    if binding.apim_subscription_name is not None:
        return "subscription"
    return None


def _notes(
    *,
    data_source: UsageDataSource,
    unbound: int,
    cost_excluded: int,
    freshness: UsageFreshness | None = None,
    priced: bool = False,
    reserved: bool = False,
    pricing_basis: PricingBasis = "publicSeed",
) -> list[str]:
    if data_source == "simulated":
        notes = [
            "Usage figures are simulated from your real MOSAIC grants and limits.",
            "Estimated costs use illustrative model rates and are not a bill.",
        ]
    else:
        interval = freshness.interval_minutes if freshness else 15
        notes = [
            "Usage comes from API Management's gateway logs, which MOSAIC collects about every "
            f"{interval} minutes. Recent calls can take a little longer to appear.",
            "The gateway applies your limits as you call, so you can reach one before this page "
            "shows it.",
        ]
        if priced:
            if pricing_basis == "publicSeed":
                notes.append(
                    "Costs are estimates at list prices from MOSAIC's price list, before any "
                    "discount, and are not a bill. The gateway's logs don't separate cached prompt "
                    "tokens, so every prompt token is priced at the full input price."
                )
            else:
                notes.append(
                    "Costs are estimates from MOSAIC's price list using your organization's "
                    "approved model rates (including rates derived from prior-month billing where "
                    "configured, and public list prices elsewhere), and are not a bill. The "
                    "gateway's logs don't separate cached prompt tokens, so every prompt token is "
                    "priced at the full input price."
                )
            if reserved:
                notes.append(
                    "A provisioned deployment costs the same whether or not it's called, so "
                    "each month's cost is shared among its callers by their share of its tokens."
                )
        else:
            notes.append("Costs aren't shown yet because MOSAIC doesn't have a price list.")
    if unbound:
        notes.append(
            "1 resource isn't linked to API Management telemetry yet, so MOSAIC can't measure its "
            "usage."
            if unbound == 1
            else f"{unbound} resources aren't linked to API Management telemetry yet, so MOSAIC "
            "can't measure their usage."
        )
    if cost_excluded and (data_source == "simulated" or priced):
        notes.append(
            "Estimated cost leaves out 1 resource MOSAIC can't price; its row says why."
            if cost_excluded == 1
            else f"Estimated cost leaves out {cost_excluded} resources MOSAIC can't price; "
            "each row says why."
        )
    return notes
