"""The Cost tab, this month's spend and forecast, and the chargeback export. See ADR 0020."""

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from mosaic_api.domain import CostCenterRef
from mosaic_api.pricing import (
    adds_multiplier,
    cloud_label,
    days_in_month,
    month_first,
    month_last,
    round_cost,
)
from mosaic_api.services.analytics.consumers import (
    UnroundedCosts,
    consumers_report,
    on_behalf_key,
)
from mosaic_api.services.analytics.cost import (
    BEDROCK_UNOBSERVABLE,
    HOURS_NOTE,
    CostBook,
    CostTally,
    Priced,
    add_cost,
    part_of,
)
from mosaic_api.services.analytics.models import (
    AnalyticsCost,
    AnalyticsCostDeploymentRow,
    AnalyticsCostRow,
    AnalyticsCostTrendPoint,
    AnalyticsSpend,
)
from mosaic_api.services.analytics.rows import bucket_points, entries, fold
from mosaic_api.services.analytics.scope import UNKNOWN_MODEL, GrantInfo, Scope
from mosaic_api.services.analytics.views import (
    Context,
    api_costs,
    bucket_costs,
    deployment_tallies,
    window_cost,
)
from mosaic_api.services.analytics.window import add_months, bucket_known
from mosaic_api.tags import TagDefinition
from mosaic_api.usage_telemetry import UsageMetrics, UsageSummary

TOP_CONSUMERS = 10
CHARGEBACK_NOTE = (
    "Each grant's calls are charged to its subject: the person, application, or security group "
    "it was granted to, under the grant's cost center."
)
UNATTRIBUTED_PARTY = "Unattributed calls"
IDLE_PARTY = "Reserved capacity with no calls"


def spend_report(
    costs: CostBook,
    scope: Scope,
    api: Iterable[UsageSummary],
    today: date,
    through: datetime | None,
) -> AnalyticsSpend:
    """This calendar month so far, and the month's end at the same pace.

    Pay-as-you-go spend is projected from the time MOSAIC has figures for, to the hour. Reserved
    capacity costs what its hours cost, so each provisioned deployment's share is projected to its
    whole month, counting only the days it exists.
    """

    first = month_first(today)
    tally = window_cost(costs, scope, api, first, today)
    length = days_in_month(today)
    start = datetime(first.year, first.month, first.day, tzinfo=UTC)
    elapsed = max(0.0, (through - start).total_seconds() / 86_400) if through else 0.0
    so_far = tally.total
    incomplete = tally.incomplete_usage
    forecast: float | None = None
    if so_far is not None and elapsed >= 1 and not incomplete:
        metered = so_far - tally.reserved
        reserved = 0.0
        for key, amount in tally.reserved_by_key.items():
            to_date = costs.reserved_month(key, first)
            month = costs.pricer.reserved_cost(key, first, month_last(first))
            reserved += amount * month / to_date if to_date and month is not None else amount
        forecast = metered * length / elapsed + reserved
    return AnalyticsSpend(
        month_start=first,
        days_in_month=length,
        days_elapsed=round(elapsed, 2),
        through=through,
        month_to_date=round_cost(so_far),
        reserved=round_cost(tally.reserved) if tally.reserved else None,
        forecast=round_cost(forecast),
        unpriced_tokens=tally.unpriced_tokens,
        unpriced_items=len(tally.left),
        incomplete_usage=incomplete,
        best_effort=scope.best_effort(),
    )


def _share(cost: float | None, total: float | None) -> float | None:
    """A part's share of the report's total, from both before either is rounded.

    Costs are rounded to the ten-thousandth of a dollar to show them. Rounding the total that way
    can move it by half of one, about 3% of a total of $0.0014, and every share divided by it would
    move as much. So only the share itself is rounded, to show it.
    """

    return round(cost / total, 4) if cost is not None and total else None


def _cost_rows(
    rows: dict[str, tuple[str, str | None, str | None, UsageMetrics, float | None]],
    total: float | None,
) -> list[AnalyticsCostRow]:
    found = [
        AnalyticsCostRow(
            key=key,
            label=label,
            detail=detail,
            kind=kind,
            requests=metrics.requests,
            total_tokens=metrics.total_tokens,
            cost=round_cost(cost),
            cost_share=_share(cost, total),
            best_effort=metrics.best_effort,
        )
        for key, (label, detail, kind, metrics, cost) in rows.items()
    ]
    found.sort(
        key=lambda row: (
            row.cost is None,
            -(row.cost or 0.0),
            -row.total_tokens,
            row.label.casefold(),
        )
    )
    return found


def _utilization(costs: CostBook, key: str, metrics: UsageMetrics, minutes: float) -> float | None:
    facts = costs.pricer.facts_for(key)
    if facts is None or not facts.provisioned or not facts.capacity or minutes <= 0:
        return None
    throughput = costs.pricer.book.throughput_for(facts.model, facts.version)
    if throughput is None:
        return None
    normalized = (
        metrics.prompt_tokens + throughput.output_to_input_ratio * metrics.completion_tokens
    )
    capacity = facts.capacity * throughput.input_tokens_per_minute_per_ptu * minutes
    return round(normalized / capacity, 4) if capacity > 0 else None


def cost_report(
    context: Context,
    *,
    api: Sequence[UsageSummary],
    models: Sequence[UsageSummary],
    deployments: Sequence[UsageSummary],
    callers: Sequence[UsageSummary],
    costs: CostBook,
    spend: AnalyticsSpend | None,
    now: datetime,
) -> AnalyticsCost:
    scope, window = context.scope, context.window
    hourly = window.granularity == "hour"
    tally = window_cost(costs, scope, api, window.first_day, window.last_day)

    points = bucket_points(window, api, scope)
    per_bucket = {} if hourly else bucket_costs(costs, scope, window, api)
    trend = [
        AnalyticsCostTrendPoint(
            start=start,
            cost=(
                None
                if hourly or not bucket_known(window, context.coverage, start)
                else round_cost(per_bucket.get(index))
            ),
            total_tokens=(
                points[index].total_tokens
                if index in points and bucket_known(window, context.coverage, start)
                else None
            ),
        )
        for index, start in enumerate(window.buckets)
    ]

    by_model: dict[str, tuple[str, str | None, str | None, UsageMetrics, float | None]] = {}
    for item, entry in entries(models, scope, "model"):
        api_name = entry.key.rpartition("|")[2]
        label = scope.model_label(item.gateway_id, entry.key)
        current = by_model.get(label) or (label, None, None, UsageMetrics(), None)
        current[3].add(entry.metrics)
        by_model[label] = (
            label,
            None,
            None,
            current[3],
            add_cost(current[4], costs.summary_cost(item, api_name, entry.metrics)),
        )

    by_api: dict[str, tuple[str, str | None, str | None, UsageMetrics, float | None]] = {}
    costs_by_api = api_costs(costs, scope, api)
    for (gateway_id, api_name), metrics in fold(api, scope, "api").items():
        known = scope.apis.get((gateway_id, api_name))
        if known is not None and known.kind == "mcp":
            continue
        by_api[f"{gateway_id}/{api_name}"] = (
            scope.api_label(gateway_id, api_name),
            scope.gateway_name(gateway_id),
            None,
            metrics,
            costs_by_api.get((gateway_id, api_name)),
        )

    # Each caller's and cost center's row rounds its cost, so their shares come from these instead.
    unrounded = UnroundedCosts()
    consumer_report = consumers_report(
        context, callers=callers, clients=[], costs=costs, unrounded=unrounded
    )
    by_consumer: dict[str, tuple[str, str | None, str | None, UsageMetrics, float | None]] = {}
    # Callers only: a security group's row repeats its members' calls, so ranking it beside them
    # would count those calls twice.
    for row in [*consumer_report.people, *consumer_report.applications]:
        metrics = UsageMetrics(
            requests=row.requests, total_tokens=row.total_tokens, best_effort=row.best_effort
        )
        cost = unrounded.callers.get(row.key)
        by_consumer[f"{row.kind}:{row.key}"] = (row.label, row.detail, row.kind, metrics, cost)

    by_cost_center: dict[str, tuple[str, str | None, str | None, UsageMetrics, float | None]] = {}
    for center in consumer_report.cost_centers:
        metrics = UsageMetrics(
            requests=center.requests,
            total_tokens=center.total_tokens,
            best_effort=center.best_effort,
        )
        cost = unrounded.cost_centers.get(center.key)
        by_cost_center[center.key] = (center.label, center.code, "costCenter", metrics, cost)

    deployment_rows = _deployment_rows(
        context, deployments, costs, now, tally.total, deployment_tallies(costs, scope, api)
    )
    notes = [HOURS_NOTE] if hourly else []
    summary = tally.summary(
        [*notes, *costs.notes, CHARGEBACK_NOTE],
        pricing_basis=costs.pricing_basis(),
    )
    return AnalyticsCost(
        **context.report(),
        spend=spend,
        cost=summary,
        trend=trend,
        models=_cost_rows(by_model, tally.total),
        deployments=deployment_rows,
        consumers=_cost_rows(by_consumer, tally.total)[:TOP_CONSUMERS],
        apis=_cost_rows(by_api, tally.total),
        cost_centers=_cost_rows(by_cost_center, tally.total),
    )


def _deployment_rows(
    context: Context,
    deployments: Sequence[UsageSummary],
    costs: CostBook,
    now: datetime,
    total: float | None,
    tallies: Mapping[str, CostTally],
) -> list[AnalyticsCostDeploymentRow]:
    scope, window = context.scope, context.window
    metrics_by_key: dict[str, UsageMetrics] = defaultdict(UsageMetrics)
    reached: dict[str, set[str]] = defaultdict(set)
    for item, entry in entries(deployments, scope, "deployment"):
        key = entry.key.casefold()
        metrics_by_key[key].add(entry.metrics)
        reached[key].add(item.gateway_id)
    idle_keys = {key.casefold() for key in costs.idle_keys()}
    names = {key.casefold(): key for key in [*metrics_by_key, *costs.idle_keys()]}
    minutes = max(0.0, (min(window.end, now) - window.start).total_seconds() / 60)
    today = window.today
    local = scope.best_effort_deployments()
    rows: list[AnalyticsCostDeploymentRow] = []
    for folded in sorted(set(metrics_by_key) | idle_keys):
        key = names.get(folded, folded)
        metrics = metrics_by_key.get(folded, UsageMetrics())
        facts = costs.pricer.facts_for(key)
        rate = costs.pricer.rate(key, today)
        tally = tallies.get(folded)
        unpriced = (
            BEDROCK_UNOBSERVABLE
            if tally is not None and tally.incomplete_usage else rate.unpriced
        )
        price = rate.entry
        idle = costs.idle(key, window.first_day, window.last_day) if folded in idle_keys else 0.0
        cost = add_cost(tally.total if tally else None, idle if idle > 0 else None)
        endpoint_id, _, deployment_name = key.partition("/")
        rows.append(
            AnalyticsCostDeploymentRow(
                key=key,
                endpoint_id=facts.endpoint_id if facts else endpoint_id or None,
                endpoint_name=facts.endpoint_name if facts else None,
                deployment_name=facts.deployment_name if facts else deployment_name or key,
                model_name=facts.model if facts else None,
                model_version=facts.version if facts else None,
                cloud=facts.cloud if facts else None,
                cloud_label=cloud_label(facts.cloud if facts else None),
                deployment_type=facts.deployment_type if facts else None,
                region=facts.region if facts else None,
                pricing=rate.kind,
                price_id=price.id if price else None,
                price_origin=price.origin if price else None,
                price_source_month=price.source_month if price else None,
                price_billing_provider=price.billing_provider if price else None,
                input_per_million=price.input_per_million if price else None,
                cached_input_per_million=price.cached_input_per_million if price else None,
                output_per_million=price.output_per_million if price else None,
                price_multiplier_reason=(
                    facts.price_multiplier_reason
                    if facts and rate.kind == "tokens" and adds_multiplier(price, facts)
                    else None
                ),
                ptu_hourly=price.ptu_hourly if price else None,
                monthly_amount=price.monthly_amount if price else None,
                capacity=facts.capacity if facts and facts.provisioned else None,
                month_cost=(
                    round_cost(rate.daily * days_in_month(today))
                    if rate.kind == "provisioned" and rate.daily is not None
                    else None
                ),
                utilization=(
                    _utilization(costs, key, metrics, minutes)
                    if rate.kind == "provisioned"
                    else None
                ),
                idle_cost=round_cost(idle) if idle > 0 else None,
                unpriced_reason=unpriced.reason if unpriced else None,
                unpriced_message=unpriced.message if unpriced else None,
                requests=metrics.requests,
                prompt_tokens=metrics.prompt_tokens,
                completion_tokens=metrics.completion_tokens,
                total_tokens=metrics.total_tokens,
                cost=round_cost(cost),
                cost_share=_share(cost, total),
                gateways=len(reached.get(folded, set())),
                best_effort=metrics.best_effort or folded in local,
            )
        )
    rows.sort(
        key=lambda row: (
            row.cost is None,
            -(row.cost or 0.0),
            -row.total_tokens,
            row.deployment_name.casefold(),
        )
    )
    return rows[: context.limit]


# -- the chargeback export -------------------------------------------------------------------

CHARGEBACK_COLUMNS = [
    ("Month", "month"),
    ("From", "first_day"),
    ("To", "last_day"),
    ("Charged to", "party"),
    ("Kind", "party_kind"),
    ("Object ID", "party_object_id"),
    ("Cost center", "cost_center"),
    ("Cost center name", "cost_center_name"),
    # The person an MCP server's application made a grant's calls for. Empty on the application's
    # own use, and on every row that isn't an application's grant's. See ADR 0025.
    ("On behalf of", "on_behalf"),
    ("On behalf of object ID", "on_behalf_object_id"),
    ("Model", "model"),
    ("Deployment", "deployment"),
    ("Endpoint", "endpoint"),
    ("Cloud", "azure_cloud"),
    ("Requests", "requests"),
    ("Prompt tokens", "prompt_tokens"),
    ("Completion tokens", "completion_tokens"),
    ("Total tokens", "total_tokens"),
    ("Cost (USD)", "cost"),
    ("Priced", "priced"),
    ("Note", "note"),
    ("May be missing calls", "best_effort"),
]


def _set_by_hand(tags: Iterable[TagDefinition]) -> list[TagDefinition]:
    return [tag for tag in tags if tag.source == "static"]


def chargeback_columns(tags: Iterable[TagDefinition]) -> list[tuple[str, str]]:
    """The export's columns, with one after the cost center for each tag set by hand."""

    after = CHARGEBACK_COLUMNS.index(("Cost center name", "cost_center_name")) + 1
    named = [(f"Tag: {tag.label}", f"tag:{tag.key}") for tag in _set_by_hand(tags)]
    return [*CHARGEBACK_COLUMNS[:after], *named, *CHARGEBACK_COLUMNS[after:]]


# Costs are exported to the ten-thousandth of a dollar, as round_cost rounds them.
_COST_UNITS = 10_000


@dataclass
class _Amount:
    """Calls, what they cost, and how many of their tokens nothing could price."""

    metrics: UsageMetrics = field(default_factory=UsageMetrics)
    cost: float | None = None
    unpriced_tokens: int = 0
    note: str | None = None

    def add(self, metrics: UsageMetrics, priced: Priced) -> None:
        self.metrics.add(metrics)
        self.cost = add_cost(self.cost, priced.amount)
        share_left = 1.0 if priced.amount is None else priced.unpriced_share
        self.unpriced_tokens += round(metrics.total_tokens * share_left)
        if priced.unpriced is not None and self.note is None and share_left > 0:
            self.note = priced.unpriced.message


@dataclass
class _Charge:
    month: date
    party: str
    party_kind: str
    party_object_id: str | None
    # The grant's cost center's code and name. Empty for unattributed calls and reserved
    # capacity nobody called, which belong to no grant and so to no cost center.
    cost_center: str | None
    cost_center_name: str | None
    model: str
    deployment: str | None
    endpoint: str | None
    azure_cloud: str | None = None
    # Each tag set by hand, by its column, with its value on the grant.
    tags: dict[str, str | None] = field(default_factory=dict)
    whole: _Amount = field(default_factory=_Amount)
    # The same calls split by the person an MCP server's application made them for, keyed by
    # object ID, with "" for the rest: the application's own use. Holds no one until some of
    # the grant's calls were made for someone.
    parts: dict[str, _Amount] = field(default_factory=dict)

    def add(self, metrics: UsageMetrics, priced: Priced) -> None:
        self.whole.add(metrics, priced)

    @property
    def people(self) -> dict[str, _Amount]:
        return {person: amount for person, amount in self.parts.items() if person}


def _less(whole: UsageMetrics, parts: Iterable[UsageMetrics]) -> UsageMetrics:
    """The calls and tokens in ``whole`` that none of ``parts`` holds."""

    taken = UsageMetrics()
    for part in parts:
        taken.add(part)
    return UsageMetrics(
        requests=max(0, whole.requests - taken.requests),
        prompt_tokens=max(0, whole.prompt_tokens - taken.prompt_tokens),
        completion_tokens=max(0, whole.completion_tokens - taken.completion_tokens),
        total_tokens=max(0, whole.total_tokens - taken.total_tokens),
        best_effort=whole.best_effort,
    )


def split_cost(total: float | None, amounts: Sequence[float | None]) -> list[float | None]:
    """A rounded total shared in proportion to each part's own cost, adding up to it exactly.

    Each part's share is a whole number of the units the export rounds to, and the units
    rounding leaves over go to the parts with the largest remainders. A part nothing could price
    gets no share and stays None. When no part has a cost to weigh by, the first part, the
    application's own use, keeps the total.
    """

    if total is None:
        return [None] * len(amounts)
    units = max(0, round(total * _COST_UNITS))
    weights = [max(amount, 0.0) if amount is not None else 0.0 for amount in amounts]
    weighed = sum(weights)
    if weighed <= 0:
        shares = [0] * len(amounts)
        if shares:
            shares[0] = units
    else:
        quotas = [units * weight / weighed for weight in weights]
        shares = [math.floor(quota) for quota in quotas]
        left = max(0, units - sum(shares))
        order = sorted(
            range(len(amounts)),
            key=lambda index: (
                -(quotas[index] - shares[index]),
                amounts[index] is None,
                index,
            ),
        )
        for index in order[:left]:
            shares[index] += 1
    return [
        None if amount is None and share == 0 else share / _COST_UNITS
        for amount, share in zip(amounts, shares, strict=True)
    ]


_SUBJECT_KINDS = {
    "user": "person",
    "application": "application",
    "securityGroup": "group",
    "group": "group",
}


def _party(scope: Scope, grant: GrantInfo | None) -> tuple[str, str, str | None]:
    """Who a grant's calls are charged to: its subject's name, kind, and Entra object ID."""

    name = scope.subject(grant)
    kind: str | None = name.kind
    if kind is None and grant is not None and grant.subject_kind is not None:
        kind = _SUBJECT_KINDS.get(str(grant.subject_kind), "person")
    return name.label, kind or "person", grant.subject_object_id if grant else None


def _shares(
    scope: Scope, on_behalf: Sequence[UsageSummary]
) -> dict[tuple[str, str, str, str], dict[str, UsageMetrics]]:
    """Each grant entry's calls made for each person, by the summary they were rolled up in."""

    found: dict[tuple[str, str, str, str], dict[str, UsageMetrics]] = defaultdict(
        lambda: defaultdict(UsageMetrics)
    )
    for summary, entry in entries(on_behalf, scope, "onBehalf"):
        parsed = on_behalf_key(entry.key)
        if parsed is None:
            continue
        grant_key, _, person, _ = parsed
        place = (summary.period, summary.period_start, summary.gateway_id, grant_key)
        found[place][person.casefold()].add(entry.metrics)
    return found


def _status(amount: _Amount, cost: float | None) -> str:
    if cost is None:
        return "no"
    return "partly" if amount.unpriced_tokens > 0 else "yes"


def chargeback_rows(
    context: Context,
    *,
    grants: Sequence[UsageSummary],
    unattributed: Sequence[UsageSummary],
    costs: CostBook,
    on_behalf: Sequence[UsageSummary] = (),
) -> list[dict[str, Any]]:
    """Each month's cost by who it's charged to and the model that served it.

    A grant's calls that an MCP server's application made for the people who called that MCP
    server are split out, a row for each person, still charged to the grant's subject and cost
    center. The rest stays one row, the application's own use. A grant's split rows add up to
    exactly what its one row would have been. See ADR 0025.
    """

    scope, window = context.scope, context.window
    charges: dict[tuple[Any, ...], _Charge] = {}
    shares = _shares(scope, on_behalf)
    set_by_hand = _set_by_hand(scope.tags)

    def charge(
        month: date,
        party: tuple[str, str, str | None],
        key: str | None,
        metrics: UsageMetrics,
        priced: Priced,
        cost_center: CostCenterRef | None = None,
        gateway_cloud: str | None = None,
        tags: dict[str, str | None] | None = None,
    ) -> _Charge:
        facts = costs.pricer.facts_for(key)
        model = (facts.model if facts else None) or UNKNOWN_MODEL
        deployment = facts.deployment_name if facts else None
        endpoint = facts.endpoint_name if facts else None
        code = cost_center.code if cost_center else None
        cloud = gateway_cloud
        if cloud is None:
            served_clouds = {
                scope.gateway_cloud(gateway_id)
                for (gateway_id, _), api in scope.apis.items()
                if key in api.deployment_keys()
            } - {None}
            cloud = (next(iter(served_clouds)) if len(served_clouds) == 1 else None) or (
                facts.cloud if facts and facts.cloud_source != "override" else None
            )
        identity = (
            month,
            party[1],
            party[2] or party[0],
            cost_center.id if cost_center else None,
            cloud,
            key,
            model,
            deployment,
            endpoint,
            # Two grants of one caller can carry different values, which one row can't show.
            tuple((tags or {}).values()),
        )
        item = charges.get(identity)
        if item is None:
            item = charges[identity] = _Charge(
                month=month,
                party=party[0],
                party_kind=party[1],
                party_object_id=party[2],
                cost_center=code,
                cost_center_name=cost_center.name if cost_center else None,
                model=model,
                deployment=deployment,
                endpoint=endpoint,
                azure_cloud=cloud,
                tags=tags or {},
            )
        item.add(metrics, priced)
        return item

    for summary, entry in entries(grants, scope, "grant"):
        start = date.fromisoformat(summary.period_start)
        grant = scope.grants.get(entry.key)
        api_name = costs.grant_api(summary.gateway_id, entry.key)
        api = scope.apis.get((summary.gateway_id, api_name)) if api_name else None
        if grant is not None and str(grant.resource_kind) == "mcpServer":
            continue
        shared = shares.get((summary.period, summary.period_start, summary.gateway_id, entry.key))
        tags = {f"tag:{tag.key}": scope.static_value(tag, grant) for tag in set_by_hand}
        for key, metrics, priced in costs.priced_parts(api, summary.period, start, entry.metrics):
            item = charge(
                month_first(start),
                _party(scope, grant),
                key,
                metrics,
                priced,
                scope.cost_center(grant),
                summary.azure_cloud,
                tags,
            )
            if not shared:
                item.parts.setdefault("", _Amount()).add(metrics, priced)
                continue
            # Each part is priced as the grant's calls are, so it carries its own share of the
            # cost. A pool's person keeps which member served their calls, so it's priced there.
            mine = {
                person: part
                for person, used in shared.items()
                if (part := part_of(api, key, used)).requests or part.total_tokens
            }
            for person, used in mine.items():
                item.parts.setdefault(person, _Amount()).add(
                    used, costs.price_part(api, key, summary.period, start, used)
                )
            own = _less(metrics, mine.values())
            item.parts.setdefault("", _Amount()).add(
                own, costs.price_part(api, key, summary.period, start, own)
            )

    for summary, entry in entries(unattributed, scope, "unattributed"):
        start = date.fromisoformat(summary.period_start)
        api_name = entry.key.partition("|")[0]
        api = scope.apis.get((summary.gateway_id, api_name))
        if api is not None and api.kind == "mcp":
            continue
        for key, metrics, priced in costs.priced_parts(api, summary.period, start, entry.metrics):
            charge(
                month_first(start),
                (UNATTRIBUTED_PARTY, "unattributed", None),
                key,
                metrics,
                priced,
                gateway_cloud=summary.azure_cloud,
            )

    for key in costs.idle_keys():
        month = month_first(window.first_day)
        while month <= window.last_day:
            first = max(month, window.first_day)
            last = min(month_last(month), window.last_day)
            idle = costs.idle(key, first, last)
            if idle > 0:
                charge(month, (IDLE_PARTY, "reserved", None), key, UsageMetrics(), Priced(idle))
            month = add_months(month, 1)

    rows: list[dict[str, Any]] = []
    for item in sorted(
        charges.values(),
        key=lambda value: (
            value.month,
            -(value.whole.cost or 0.0),
            value.party.casefold(),
            value.model,
        ),
    ):
        first = max(item.month, window.first_day)
        last = min(month_last(item.month), window.last_day)
        base = {
            "month": item.month.strftime("%Y-%m"),
            "first_day": first,
            "last_day": last,
            "party": item.party,
            "party_kind": item.party_kind,
            "party_object_id": item.party_object_id,
            "cost_center": item.cost_center,
            "cost_center_name": item.cost_center_name,
            **item.tags,
            "model": item.model,
            "deployment": item.deployment,
            "endpoint": item.endpoint,
            "azure_cloud": item.azure_cloud,
        }
        people = item.people
        if not people:
            rows.append(_charge_row(base, item.whole, round_cost(item.whole.cost)))
            continue
        named = {person: scope.caller(person).label for person in people}
        parts: list[tuple[str, _Amount]] = [
            ("", item.parts.get("") or _Amount()),
            *sorted(
                people.items(),
                key=lambda pair: (
                    -(pair[1].cost or 0.0),
                    named[pair[0]].casefold(),
                    pair[0],
                ),
            ),
        ]
        split = split_cost(round_cost(item.whole.cost), [amount.cost for _, amount in parts])
        for (person, amount), cost in zip(parts, split, strict=True):
            if not person and not (amount.metrics.requests or amount.metrics.total_tokens or cost):
                continue
            rows.append(
                _charge_row(
                    {
                        **base,
                        "on_behalf": named[person] if person else None,
                        "on_behalf_object_id": person or None,
                    },
                    amount,
                    cost,
                )
            )
    return rows


def _charge_row(base: Mapping[str, Any], amount: _Amount, cost: float | None) -> dict[str, Any]:
    status = _status(amount, cost)
    return {
        **base,
        "best_effort": amount.metrics.best_effort,
        "requests": amount.metrics.requests,
        "prompt_tokens": amount.metrics.prompt_tokens,
        "completion_tokens": amount.metrics.completion_tokens,
        "total_tokens": amount.metrics.total_tokens,
        "cost": cost,
        "priced": status,
        "note": amount.note if status != "yes" else None,
    }
