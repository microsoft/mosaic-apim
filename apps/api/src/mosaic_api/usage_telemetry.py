"""What MOSAIC keeps from gateway telemetry, and how the figures combine.

API Management writes one gateway log row per call and, for language model APIs, one or more LLM
log rows carrying token counts. MOSAIC never serves views straight from Log Analytics. A background
job queries it per gateway, folds the rows into small documents in the ``usage-rollups`` Cosmos
container, and every usage view reads those. See ADR 0019.

Four kinds of document live there, all partitioned by tenant:

- :class:`UsageFact`: one per day, gateway, grant link and caller. The portal reads these.
- :class:`UsageSummary`: one per day or month, gateway and dimension. The console reads these.
- :class:`AttributionRecord`: which grant a gateway log's grant key or subscription stands for.
- :class:`UsageRollupState`: how far each gateway's telemetry has been rolled up.

A self-hosted gateway sends no resource logs, so its calls are read from the Application Insights
resource an administrator names for it. Its facts, summaries and state carry its ``runtime_id``
beside the API Management service's ``gateway_id``. Reports add them to that gateway's figures. The
job writes, replaces and re-folds the two apart, so neither source can change the other's.
"""

import hashlib
import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from pydantic import Field

from mosaic_api.domain import (
    EntitlementResource,
    EntitlementSubject,
    Entity,
    MosaicModel,
    _unset,
    deterministic_id,
)

# Upper bounds, in milliseconds, of every latency bucket but the last, which is open-ended.
LATENCY_BUCKETS_MS: tuple[int, ...] = (100, 250, 500, 1000, 2000, 5000, 10000, 30000, 60000)
LATENCY_BUCKET_COUNT = len(LATENCY_BUCKETS_MS) + 1
# Cosmos keeps an item whose ttl is -1 until it is deleted.
KEEP_FOREVER = -1
# Rolled-up usage counts as current while its last successful rollup is within this many rollup
# intervals, plus the time Log Analytics takes to ingest a gateway log.
STALE_INTERVALS = 2
INGESTION_ALLOWANCE = timedelta(minutes=30)


def rollup_stale_after(interval: timedelta) -> timedelta:
    """How old a gateway's last successful rollup can be before its figures count as delayed."""

    return interval * STALE_INTERVALS + INGESTION_ALLOWANCE


StatusClass = Literal["ok", "throttled", "quota", "denied", "clientError", "serverError"]
STATUS_CLASSES: tuple[StatusClass, ...] = (
    "ok",
    "throttled",
    "quota",
    "denied",
    "clientError",
    "serverError",
)
UsageLink = Literal["trace", "subscription"]
SummaryPeriod = Literal["day", "month"]
# What a summary's entries are keyed by:
#
# - `total`: one entry, keyed "", for every call including refused ones;
# - `caller`: the Entra object ID that made admitted, linked calls;
# - `grant`: `{link}:{linkKey}`, one grant link;
# - `grantCaller`: `{link}:{linkKey}|{caller}`, one grant link and caller;
# - `clientApp`: `{clientApp}|{api}`, the client application ID the attribution trace recorded;
# - `api`: the API Management API name;
# - `deployment`: `{modelEndpointId}/{deploymentName}`, for published model APIs and for each
#   model pool member that served calls;
# - `model`: `{model}|{api}`, the model name the LLM log reported, lowercased. Calls with token
#   counts whose LLM log named no model have an empty name, which reports resolve;
# - `denial`: `{reason}|{caller}|{clientApp}|{api}` for refused calls;
# - `unattributed`: `{api}|{subscription}` for admitted calls MOSAIC could not link;
# - `onBehalf`: `{link}:{linkKey}|{caller}|{person}|{mcpApi}`, a grant's calls that an MCP
#   server's application, its caller, made for the person who called that MCP server;
# - `onBehalfUnresolved`: `{link}:{linkKey}|{reason}`, a grant's calls that named an MCP call
#   MOSAIC couldn't attribute them through. See ADR 0025;
# - `tag`: `{link}:{linkKey}|{tag}|{value}`, a grant's calls whose trace recorded that value of a
#   tag read from the caller's token. It names no caller, so a rollup never ties a value to a
#   person. A call with several tags counts once under each. See ADR 0048;
# - `uncountedTokens`: how many of a managed gateway's calls had token counts in the LLM log that
#   MOSAIC leaves out, because the model didn't serve them. It's kept by day only, for the rollup
#   to compare, and no view reads it. It's a dimension rather than a figure in the others so that an
#   earlier version, which refuses a figure it doesn't know, still loads every one of those.
SummaryDimension = Literal[
    "total",
    "caller",
    "grant",
    "grantCaller",
    "clientApp",
    "api",
    "deployment",
    "model",
    "denial",
    "unattributed",
    "onBehalf",
    "onBehalfUnresolved",
    "tag",
    "uncountedTokens",
]
SUMMARY_DIMENSIONS: tuple[SummaryDimension, ...] = (
    "total",
    "caller",
    "grant",
    "grantCaller",
    "clientApp",
    "api",
    "deployment",
    "model",
    "denial",
    "unattributed",
    "onBehalf",
    "onBehalfUnresolved",
    "tag",
    "uncountedTokens",
)
# The dimensions a month adds up from its days.
MONTH_DIMENSIONS: tuple[SummaryDimension, ...] = tuple(
    dimension for dimension in SUMMARY_DIMENSIONS if dimension != "uncountedTokens"
)
# Why a model call that named an MCP call wasn't attributed to that call's caller:
#
# - `malformed`: the application sent something other than one MCP call's reference;
# - `missing`: no MCP call on the gateway has that reference, around that time;
# - `late`: the MCP call it names had ended, beyond the allowance, when it was made;
# - `caller`: the MCP server calls models as a different application, or none;
# - `unknown`: MOSAIC doesn't yet know whose grant the MCP call matched.
OnBehalfUnresolvedReason = Literal["malformed", "missing", "late", "caller", "unknown"]
# A summary item holds at most this many entries; larger dimensions are split into shards so no
# document nears Cosmos' 2 MB item limit. An entry that splits a pool's calls by member counts as
# more than one; see `summary_entry_weight`.
SUMMARY_SHARD_SIZE = 1000
# The most values of one tag kept for a gateway's day or month. The least used of any more count as
# ``other``, so a claim that differs on every call can't fill the rollups.
TAG_VALUES_KEPT = 200
# How many member splits weigh as much as one entry's own figures.
MEMBERS_PER_ENTRY = 4


def _zero_latency() -> list[int]:
    return [0] * LATENCY_BUCKET_COUNT


class MemberUsage(MosaicModel):
    """The calls one model pool member served, out of a pool API's figures.

    Never changed in place once made, so figures that share one stay correct.
    """

    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def plus(self, other: "MemberUsage") -> "MemberUsage":
        return MemberUsage(
            requests=self.requests + other.requests,
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
        )


def _no_members(value: object) -> bool:
    return not value


def _none_counted(value: object) -> bool:
    """Leave a count most figures never have out of stored documents, so they hash as before."""

    return value == 0


class UsageMetrics(MosaicModel):
    """Additive call figures, plus busiest-minute peaks that combine by maximum.

    Peaks are exact only at the grain they were measured at: a grant's counter for facts, and a
    model deployment for deployment summaries. Anywhere else the maximum of several peaks is a
    lower bound on the combined busiest minute, and views say so.
    """

    requests: int = 0
    # Only calls the model deployment served, with a 2xx status, carry tokens.
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    # Calls the model deployment served whose LLM log carried token counts. MCP calls, and calls
    # the gateway refused or the deployment throttled or failed, carry none.
    metered_requests: int = 0
    ok: int = 0
    throttled: int = 0
    quota: int = 0
    denied: int = 0
    client_errors: int = 0
    server_errors: int = 0
    # 429s the model deployment itself returned, whatever the gateway then answered.
    backend_throttled: int = 0
    # Calls that presented an API Management subscription key rather than only a token.
    key_requests: int = 0
    # Token calls whose cost center the gateway chose, because they named none or because a grant
    # says never to follow the name. Left out when zero, so earlier figures hash as before.
    inferred_requests: int = Field(default=0, exclude_if=_none_counted)
    # A self-hosted gateway's calls whose end was never reported. They count as requests, and
    # MOSAIC can't say how they were answered or how long they took.
    unknown_outcomes: int = Field(default=0, exclude_if=_none_counted)
    # Standalone Bedrock only: the served calls that couldn't use prompt caching, and their tokens,
    # which are part of the figures above. All their input is ordinary input, so its price is known.
    # A served call that isn't here may have cached, or was made before the gateway recorded it.
    # Left out when zero, so earlier figures load and hash as before.
    cache_free_requests: int = Field(default=0, exclude_if=_none_counted)
    cache_free_prompt_tokens: int = Field(default=0, exclude_if=_none_counted)
    cache_free_completion_tokens: int = Field(default=0, exclude_if=_none_counted)
    total_time_ms: int = 0
    backend_time_ms: int = 0
    latency: list[int] = Field(default_factory=_zero_latency)
    peak_minute_tokens: int = 0
    peak_minute_requests: int = 0
    last_seen: datetime | None = None
    # Model pool calls only: the calls each member deployment served, keyed
    # `{modelEndpointId}/{deploymentName}` like the deployment dimension, so they can be priced at
    # the member's own price. Calls MOSAIC couldn't place on a member count in the figures above
    # and in no member. Left out of stored documents when empty, so other figures hash as before.
    members: dict[str, MemberUsage] | None = Field(default=None, exclude_if=_no_members)
    # Whether these figures cover a self-hosted gateway, whose calls can go unreported. Set as a
    # report adds them up, and never stored.
    best_effort: bool = Field(default=False, exclude=True)
    # Whether some of these calls came without their peaks, so the peaks above miss them. Set as a
    # report splits figures further than peaks are kept, and never stored.
    peaks_unknown: bool = Field(default=False, exclude=True)

    @property
    def errors(self) -> int:
        return self.client_errors + self.server_errors

    @property
    def known_peaks(self) -> tuple[int | None, int | None]:
        """The busiest minute's tokens and requests, or None for each when they aren't known."""

        if self.peaks_unknown:
            return None, None
        return self.peak_minute_tokens, self.peak_minute_requests

    def without_members(self) -> "UsageMetrics":
        """A copy without the member split, for figures that don't price calls."""

        return self.model_copy(update={"members": None})

    def add(self, other: "UsageMetrics") -> None:
        self.requests += other.requests
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.total_tokens += other.total_tokens
        self.metered_requests += other.metered_requests
        self.ok += other.ok
        self.throttled += other.throttled
        self.quota += other.quota
        self.denied += other.denied
        self.client_errors += other.client_errors
        self.server_errors += other.server_errors
        self.backend_throttled += other.backend_throttled
        self.key_requests += other.key_requests
        self.inferred_requests += other.inferred_requests
        self.unknown_outcomes += other.unknown_outcomes
        self.cache_free_requests += other.cache_free_requests
        self.cache_free_prompt_tokens += other.cache_free_prompt_tokens
        self.cache_free_completion_tokens += other.cache_free_completion_tokens
        self.best_effort = self.best_effort or other.best_effort
        self.peaks_unknown = self.peaks_unknown or other.peaks_unknown
        self.total_time_ms += other.total_time_ms
        self.backend_time_ms += other.backend_time_ms
        latency = list(self.latency)
        for index, count in enumerate(other.latency[:LATENCY_BUCKET_COUNT]):
            latency[index] += count
        self.latency = latency
        self.peak_minute_tokens = max(self.peak_minute_tokens, other.peak_minute_tokens)
        self.peak_minute_requests = max(self.peak_minute_requests, other.peak_minute_requests)
        if other.last_seen is not None and (
            self.last_seen is None or other.last_seen > self.last_seen
        ):
            self.last_seen = other.last_seen
        if other.members:
            members = dict(self.members or {})
            for key, usage in other.members.items():
                current = members.get(key)
                members[key] = usage if current is None else current.plus(usage)
            self.members = members

    def count_status(self, status: StatusClass, count: int) -> None:
        if status == "ok":
            self.ok += count
        elif status == "throttled":
            self.throttled += count
        elif status == "quota":
            self.quota += count
        elif status == "denied":
            self.denied += count
        elif status == "clientError":
            self.client_errors += count
        else:
            self.server_errors += count


def combine(metrics: Iterable[UsageMetrics]) -> UsageMetrics:
    total = UsageMetrics()
    for item in metrics:
        total.add(item)
    return total


def latency_percentile(histogram: Sequence[int], percentile: float) -> float | None:
    """Estimate a latency percentile, in milliseconds, from bucket counts.

    Values are interpolated linearly inside the bucket the percentile falls in. The open-ended
    last bucket reports its lower bound, so a p95 there reads "at least a minute".
    """

    total = sum(histogram)
    if total <= 0:
        return None
    rank = percentile / 100 * total
    seen = 0.0
    for index, count in enumerate(histogram):
        if count <= 0:
            continue
        if seen + count >= rank:
            lower = 0 if index == 0 else LATENCY_BUCKETS_MS[index - 1]
            if index >= len(LATENCY_BUCKETS_MS):
                return float(lower)
            upper = LATENCY_BUCKETS_MS[index]
            fraction = (rank - seen) / count
            return round(lower + (upper - lower) * fraction, 1)
        seen += count
    return float(LATENCY_BUCKETS_MS[-1])


def latency_bucket(milliseconds: float) -> int:
    for index, bound in enumerate(LATENCY_BUCKETS_MS):
        if milliseconds < bound:
            return index
    return len(LATENCY_BUCKETS_MS)


class UsageHour(MosaicModel):
    """One UTC hour of calls. A grant counter's hours also keep the hour's busiest minute."""

    hour: int = Field(ge=0, le=23)
    requests: int = 0
    total_tokens: int = 0
    throttled: int = 0
    quota: int = 0
    denied: int = 0
    errors: int = 0
    unknown_outcomes: int = Field(default=0, exclude_if=_none_counted)
    peak_minute_tokens: int = 0
    peak_minute_requests: int = 0


class UsageBreakdown(MosaicModel):
    """A fact's calls split by where they went and which client made them."""

    api_name: str
    deployment: str | None = None
    model: str | None = None
    client_app_id: str | None = None
    metrics: UsageMetrics = Field(default_factory=UsageMetrics)


class UsageOnBehalf(MosaicModel):
    """A fact's calls that an MCP server's application made for one person. See ADR 0025.

    ``object_id`` is the person who called the MCP server: its call's validated member, or its
    grant's subject. ``mcp_api`` is the MCP server's API on the same gateway, and ``mcp_key`` the
    MCP grant key the person's call matched. The fact's own caller is still the application.
    """

    object_id: str
    mcp_api: str
    mcp_key: str
    metrics: UsageMetrics = Field(default_factory=UsageMetrics)
    hours: list[UsageHour] = Field(default_factory=list)


def _none_made(value: object) -> bool:
    """Whether an on-behalf field is empty, so it's left out of stored documents.

    A release from before ADR 0025 forbids fields it doesn't know, and can still read every fact
    no MCP server's call was attributed through.
    """

    return value == []


def day_bucket(day: str, runtime_id: str | None = None) -> str:
    """The bucket every item rolled up from one source's day shares, so a day replaces whole."""

    return period_bucket("day", day, runtime_id)


def period_bucket(period: SummaryPeriod, period_start: str, runtime_id: str | None = None) -> str:
    bucket = f"{period}:{period_start}"
    return f"runtime:{runtime_id}:{bucket}" if runtime_id else bucket


def _runtime_part(runtime_id: str | None) -> tuple[str, ...]:
    """What an ID adds for a self-hosted gateway. The managed gateway's IDs stay as they were."""

    return ("runtime", runtime_id) if runtime_id else ()


class UsageFact(Entity):
    """One day of calls on one gateway for one grant link and caller.

    ``link_key`` is what the calls were linked to the grant by: the attribution trace's grant key,
    which equals ``EntitlementBinding.attribution_key``, or the API Management subscription's
    registry key. Readers find a grant's facts by that key, so a fact written before MOSAIC knew
    which grant the key stands for still counts once it does.

    ``caller_object_id`` is the Entra object ID that made the calls: the validated member for a
    security-group grant, and otherwise the grant's own subject, because a direct grant and every
    key belong to exactly one subject. It is None when MOSAIC can't tell.

    ``on_behalf`` splits out the calls the caller, an MCP server's application, made for the
    people who called that MCP server. They stay the caller's calls too. See ADR 0025.
    """

    entity_type: Literal["usageFact"] = "usageFact"
    day: str
    bucket: str
    gateway_id: str
    runtime_id: str | None = Field(default=None, exclude_if=_unset)
    azure_cloud: Literal["commercial", "government"] = "commercial"
    link: UsageLink
    link_key: str
    caller_object_id: str | None = None
    entitlement_id: str | None = None
    publication_id: str | None = None
    per_member: bool = False
    metrics: UsageMetrics = Field(default_factory=UsageMetrics)
    hours: list[UsageHour] = Field(default_factory=list)
    breakdown: list[UsageBreakdown] = Field(default_factory=list)
    on_behalf: list[UsageOnBehalf] = Field(default_factory=list, exclude_if=_none_made)
    content_hash: str = ""
    ttl: int = KEEP_FOREVER


def usage_fact_id(
    tenant_id: str,
    day: str,
    gateway_id: str,
    link: UsageLink,
    link_key: str,
    caller_object_id: str | None,
    runtime_id: str | None = None,
) -> str:
    return deterministic_id(
        "usagefact",
        tenant_id,
        day,
        gateway_id,
        link,
        link_key,
        caller_object_id or "",
        *_runtime_part(runtime_id),
    )


class UsageSummaryEntry(MosaicModel):
    key: str
    metrics: UsageMetrics = Field(default_factory=UsageMetrics)
    # Daily ``total`` and ``api`` summaries only: the day's calls by UTC hour, for the views that
    # cover the last 24 hours.
    hours: list[UsageHour] | None = None
    # Deployment summaries only: each UTC hour's busiest minute across every caller.
    hourly_peak_tokens: list[int] | None = None
    # Client-app summaries only: the application whose own grant a call with this app ID matched.
    # Only an application's app-only token matches its grant, so for a service principal or a
    # managed identity, whose app IDs MOSAIC doesn't keep, this is how the app ID gets a name.
    application_object_id: str | None = None


def summary_entry_weight(entry: UsageSummaryEntry) -> int:
    """How many entries' worth of room one entry takes in a summary shard."""

    members = len(entry.metrics.members or ())
    return 1 + -(-members // MEMBERS_PER_ENTRY)


class UsageSummary(Entity):
    entity_type: Literal["usageSummary"] = "usageSummary"
    period: SummaryPeriod
    period_start: str
    bucket: str
    gateway_id: str
    runtime_id: str | None = Field(default=None, exclude_if=_unset)
    azure_cloud: Literal["commercial", "government"] = "commercial"
    dimension: SummaryDimension
    shard: int = 0
    entries: list[UsageSummaryEntry] = Field(default_factory=list)
    content_hash: str = ""
    ttl: int = KEEP_FOREVER


def usage_summary_id(
    tenant_id: str,
    period: SummaryPeriod,
    period_start: str,
    gateway_id: str,
    dimension: SummaryDimension,
    shard: int,
    runtime_id: str | None = None,
) -> str:
    return deterministic_id(
        "usagesummary",
        tenant_id,
        period,
        period_start,
        gateway_id,
        dimension,
        str(shard),
        *_runtime_part(runtime_id),
    )


class AttributionRecord(Entity):
    """What a gateway log's grant key or subscription stands for.

    Copied from a grant's binding whenever a publication applies it, and never deleted: a revoked
    grant's key stays resolvable, so its past calls keep reporting against it. ``revoked_at``
    records when the binding went away.
    """

    entity_type: Literal["attributionRecord"] = "attributionRecord"
    kind: Literal["grant", "subscription"]
    key: str
    gateway_id: str
    azure_cloud: Literal["commercial", "government"] = "commercial"
    entitlement_id: str
    publication_id: str | None = None
    publication_kind: Literal["model", "mcp", "pool"] | None = None
    subject: EntitlementSubject
    subject_object_id: str | None = None
    subject_name: str | None = None
    resource: EntitlementResource
    resource_name: str | None = None
    per_member: bool = False
    # The cost center the grant charges. A grant's cost center never changes, so its calls group
    # by cost center without a key of their own in the trace. The code and name are as they were
    # when the record was last copied; reports name a cost center that still exists by its
    # current name. See ADR 0022.
    cost_center_id: str | None = None
    cost_center_code: str | None = None
    cost_center_name: str | None = None
    recorded_at: datetime
    revoked_at: datetime | None = None
    ttl: int = KEEP_FOREVER


def attribution_record_id(tenant_id: str, kind: str, key: str) -> str:
    return deterministic_id("attributionrecord", tenant_id, kind, key)


def subscription_attribution_key(gateway_id: str, subscription: str) -> str:
    """The registry key for an API Management subscription, which is only unique per gateway."""

    name = subscription.rstrip("/").rsplit("/", 1)[-1]
    return f"{gateway_id}/{name.casefold()}"


class RolledUpMember(MosaicModel):
    """One deployment a model pool's API sends calls to, as gateway logs can name it."""

    model_endpoint_id: str
    deployment_name: str
    # The API Management backend MOSAIC wrote for the member.
    backend_name: str
    # The host the member's backend calls, lowercased, or "" when MOSAIC can't tell.
    host: str = ""
    # When MOSAIC first saw the member behind the pool, which is when its share of a provisioned
    # deployment starts.
    first_seen_at: datetime | None = None

    @property
    def deployment_key(self) -> str:
        return f"{self.model_endpoint_id}/{self.deployment_name}"


class RolledUpApi(MosaicModel):
    """A governed API on a gateway, remembered after MOSAIC stops governing it.

    MOSAIC reads the telemetry of every model API, model pool and MCP server it governs, whether
    it published them or adopted them. Calls to one since removed are still counted while their
    day is re-aggregated, and still named in the views that show them.
    """

    api_name: str
    # The governed model API, model pool or MCP server record. Grants name a model API or MCP
    # server by this ID, and a pool's models by it as their scope.
    resource_id: str
    publication_id: str | None = None
    kind: Literal["model", "mcp", "pool"]
    display_name: str
    model_endpoint_id: str | None = None
    deployment_name: str | None = None
    # A model publication's own subscription. Everyone given its key calls as the publication, so
    # its calls can't be told apart by caller.
    subscription_name: str | None = None
    cost_telemetry: Literal["aggregateOnly"] | None = Field(default=None, exclude_if=_unset)
    # A model pool's member deployments, every model's, including members since removed, so calls
    # can still be priced at the deployment that served them.
    members: list[RolledUpMember] = Field(default_factory=list, exclude_if=_no_members)
    first_seen_at: datetime
    removed_at: datetime | None = None

    def with_publication_history(self, remembered: "RolledUpApi | None") -> "RolledUpApi":
        """Retain standalone cost identity after its publication is deleted."""

        if (
            remembered is None
            or self.kind != "model"
            or remembered.kind != "model"
            or self.resource_id != remembered.resource_id
            or self.publication_id not in (None, remembered.publication_id)
            or self.model_endpoint_id is not None
            or self.deployment_name is not None
            or remembered.cost_telemetry != "aggregateOnly"
        ):
            return self
        return self.model_copy(update={
            name: getattr(remembered, name)
            for name in (
                "publication_id", "model_endpoint_id", "deployment_name",
                "subscription_name", "cost_telemetry",
            )
            if getattr(self, name) is None
        })

    @property
    def deployment_key(self) -> str | None:
        if self.model_endpoint_id is None or self.deployment_name is None:
            return None
        return f"{self.model_endpoint_id}/{self.deployment_name}"

    @property
    def is_llm(self) -> bool:
        """Whether the API's calls reach a language model, so carry token counts."""

        return self.kind != "mcp"

    def deployment_keys(self) -> list[str]:
        """The deployments the API's calls reach, keyed as rollups key them."""

        if self.kind == "pool":
            return list(dict.fromkeys(member.deployment_key for member in self.members))
        key = self.deployment_key
        return [key] if key else []

    def endpoint_ids(self) -> set[str]:
        """The model endpoints the API's calls reach."""

        if self.kind == "pool":
            return {member.model_endpoint_id for member in self.members}
        return {self.model_endpoint_id} if self.model_endpoint_id else set()


@dataclass(frozen=True)
class PoolMembers:
    """Which member deployment served a call to a model pool's API.

    API Management picks the member, so the attribution trace can't name it. The gateway log
    can, in up to three ways, tried most precise first: the backend that served the call, which is
    one MOSAIC wrote for a single member; the host and deployment its backend URL called; and the
    host alone or the deployment alone, when only one member has it. A call none of these places
    stays off every member, so it's never priced at the wrong deployment's price.
    """

    by_backend: Mapping[str, str]
    by_route: Mapping[tuple[str, str], str]
    by_host: Mapping[str, frozenset[str]]
    by_deployment: Mapping[str, frozenset[str]]

    @classmethod
    def of(cls, api: RolledUpApi) -> "PoolMembers":
        by_backend: dict[str, str] = {}
        by_route: dict[tuple[str, str], str] = {}
        by_host: dict[str, set[str]] = {}
        by_deployment: dict[str, set[str]] = {}
        for member in api.members:
            key = member.deployment_key
            deployment = member.deployment_name.casefold()
            by_backend[member.backend_name.casefold()] = key
            by_deployment.setdefault(deployment, set()).add(key)
            host = member.host.casefold()
            if host:
                by_route.setdefault((host, deployment), key)
                by_host.setdefault(host, set()).add(key)
        return cls(
            by_backend=by_backend,
            by_route=by_route,
            by_host={host: frozenset(keys) for host, keys in by_host.items()},
            by_deployment={name: frozenset(keys) for name, keys in by_deployment.items()},
        )

    def member_for(self, backend_id: str, host: str, deployment: str) -> str | None:
        """The deployment key of the member that served a call, or None when it's unclear."""

        key = self.by_backend.get(backend_id.casefold()) if backend_id else None
        if key is not None:
            return key
        host = host.casefold()
        deployment = deployment.casefold()
        if host in self.by_host:
            routed = self.by_route.get((host, deployment)) if deployment else None
            if routed is not None:
                return routed
            return only_member(self.by_host[host])
        return only_member(self.by_deployment.get(deployment, frozenset())) if deployment else None


def only_member(keys: frozenset[str]) -> str | None:
    """The one deployment key in ``keys``, or None when there are none or several."""

    return next(iter(keys)) if len(keys) == 1 else None


class UsageRollupState(Entity):
    """How far one gateway's telemetry has been rolled up, and what went wrong last.

    A self-hosted gateway has a state of its own, which names it in ``runtime_id``.
    """

    entity_type: Literal["usageRollupState"] = "usageRollupState"
    gateway_id: str
    runtime_id: str | None = Field(default=None, exclude_if=_unset)
    azure_cloud: Literal["commercial", "government"] = "commercial"
    last_run_at: datetime | None = None
    last_success_at: datetime | None = None
    last_duration_ms: int | None = None
    queried_through: datetime | None = None
    data_available_from: str | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None
    apis: list[RolledUpApi] = Field(default_factory=list)
    # API names MOSAIC has confirmed log to Azure Monitor at Information.
    instrumented_apis: list[str] = Field(default_factory=list)
    diagnostics_error: str | None = None
    backfill_from: str | None = None
    backfill_next: str | None = None
    backfill_status: Literal["idle", "running", "done", "failed"] = "idle"
    refresh_requested_at: datetime | None = None
    # When a self-hosted gateway stopped being counted. What it had counted stays in reports.
    stopped_at: datetime | None = Field(default=None, exclude_if=_unset)
    last_rows: int = 0
    last_written: int = 0
    unknown_trace_versions: int = 0
    ttl: int = KEEP_FOREVER


def usage_rollup_state_id(tenant_id: str, gateway_id: str, runtime_id: str | None = None) -> str:
    return deterministic_id(
        "usagerollupstate", tenant_id, gateway_id, *_runtime_part(runtime_id)
    )


def served_since(
    states: Iterable[UsageRollupState], since: date | None
) -> Iterator[tuple[UsageRollupState, RolledUpApi, datetime | None]]:
    """What self-hosted gateways served on some day from ``since``, and when each API last was.

    ``states`` are the self-hosted gateways' own. An API unpublished or moved to a managed gateway
    before ``since`` is left out: nothing from then on can be missing its calls.
    """

    for state in states:
        for api in state.apis:
            # Nothing marks an API removed once its gateway stops being counted.
            left = api.removed_at or state.stopped_at or state.last_run_at
            if since is None or left is None or left.astimezone(UTC).date() >= since:
                yield state, api, left


def reporting_states(
    gateways: Iterable[UsageRollupState], runtimes: Iterable[UsageRollupState]
) -> dict[str, UsageRollupState]:
    """The state that says what each gateway ID has figures for.

    That's the API Management service's own. A service that serves no API itself never gets one, so
    it goes by whichever of its self-hosted gateways was read last, and by one that's still
    counted before any that isn't.
    """

    def rank(state: UsageRollupState) -> tuple[bool, float, str]:
        read_at = state.last_success_at.timestamp() if state.last_success_at else 0.0
        return state.stopped_at is None, read_at, state.id

    states: dict[str, UsageRollupState] = {}
    for state in sorted(runtimes, key=rank):
        states[state.gateway_id] = state
    return states | {state.gateway_id: state for state in gateways}


def content_hash(payload: object) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def iso_day(value: date) -> str:
    return value.isoformat()


def month_start(value: date) -> date:
    return date(value.year, value.month, 1)
