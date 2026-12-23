"""What usage cost, priced from the price list each time a report is read. See ADR 0020.

Nothing about cost is stored. A report prices each rolled-up entry at the price in effect on each
day it covers, so a corrected price changes history the next time anyone looks, and a new price
changes only the days from its date.

- A model API's calls are priced by the deployment its publication fronts. An adopted API, whose
  deployment MOSAIC doesn't know, has no cost.
- A model pool's calls are priced by the member deployment that served each one. Calls MOSAIC
  couldn't place on a member stay unpriced rather than priced at a guess.
- A grant's calls are priced by the model API or pool it grants. Products and model deployments
  can't be tied to one API, and MCP servers carry no tokens.
- A provisioned deployment costs its reserved capacity whatever its calls. Each month's cost is
  shared among its calls by their share of its tokens that month, counted across every gateway,
  so filtering by gateway never inflates anyone's share. A month with no calls leaves the cost
  idle, and reports in scope count it apart.
- A month MOSAIC reads only as a total is priced day by day as if its calls were spread evenly.
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

from mosaic_api.domain import EntitlementResourceKind
from mosaic_api.pricing import (
    BEDROCK_COST_NOTE,
    UNKNOWN_DEPLOYMENT,
    DayRate,
    PriceOrigin,
    Pricer,
    PricingBasis,
    Unpriced,
    month_first,
    month_last,
    pricing_basis_for_origins,
    token_amount,
)
from mosaic_api.services.analytics.models import AnalyticsCostSummary, AnalyticsUnpricedUse
from mosaic_api.services.analytics.scope import Scope
from mosaic_api.usage_telemetry import (
    MemberUsage,
    RolledUpApi,
    SummaryPeriod,
    UsageMetrics,
    UsageSummary,
)

LIST_PRICE_NOTE = (
    "Costs are at list prices from MOSAIC's price list, before any discount, and are estimates, "
    "not a bill."
)
BILLING_DERIVED_NOTE = (
    "Costs are estimates from MOSAIC's price list using approved billing-derived rates from "
    "prior-month cloud billing data, and are not a bill."
)
MIXED_BILLING_NOTE = (
    "Costs are estimates from MOSAIC's price list combining approved billing-derived rates with "
    "public list or administrator-entered fallback prices, and are not a bill."
)
CUSTOM_MANUAL_NOTE = (
    "Costs are estimates from MOSAIC's price list using administrator-entered and public list "
    "prices, and are not a bill."
)
_BASIS_NOTES: frozenset[str] = frozenset(
    {LIST_PRICE_NOTE, BILLING_DERIVED_NOTE, MIXED_BILLING_NOTE, CUSTOM_MANUAL_NOTE}
)


def basis_note(basis: PricingBasis, origins: Iterable[PriceOrigin] = ()) -> str:
    """The note describing which rate sources priced a report's usage."""

    if basis == "publicSeed":
        return LIST_PRICE_NOTE
    if basis == "billingDerived":
        return BILLING_DERIVED_NOTE
    if basis == "mixed" and ("billing" in set(origins) or not set(origins)):
        return MIXED_BILLING_NOTE
    return CUSTOM_MANUAL_NOTE


class _CostNotes(list[str]):
    """Report cost notes carrying the observed pricing basis and origins."""

    pricing_basis: PricingBasis = "publicSeed"
    origins: set[PriceOrigin]

    def __init__(
        self,
        items: Iterable[str] = (),
        *,
        pricing_basis: PricingBasis = "publicSeed",
        origins: Iterable[PriceOrigin] = (),
    ) -> None:
        super().__init__(items)
        self.pricing_basis = pricing_basis
        self.origins = set(origins)
CACHED_NOTE = (
    "The gateway's logs don't separate cached prompt tokens, so every prompt token is priced at "
    "the full input price."
)
RESERVED_NOTE = (
    "A provisioned deployment costs its reserved capacity whether or not it's called. Each month's "
    "cost is shared among its callers by their share of its tokens."
)
AVERAGED_NOTE = (
    "A price changed during a month MOSAIC keeps only as a total, so that month is priced as if "
    "its calls were spread evenly across it."
)
HOURS_NOTE = "MOSAIC prices whole days, so it shows no cost by the hour. Choose 7 days or more."
UNPRICED_ROWS = 100
POOL_UNPLACED = Unpriced(
    "unknownDeployment",
    "MOSAIC couldn't tell which of the pool's deployments served these calls, so it can't price "
    "them.",
)
BEDROCK_UNOBSERVABLE = Unpriced("incompleteUsage", BEDROCK_COST_NOTE)


def add_cost(current: float | None, value: float | None) -> float | None:
    """Two costs added, where None means nothing could be priced."""

    if value is None:
        return current
    return value if current is None else current + value


def _has_tokens(metrics: UsageMetrics) -> bool:
    return bool(metrics.total_tokens or metrics.prompt_tokens or metrics.completion_tokens)


def part_of(api: RolledUpApi | None, key: str | None, metrics: UsageMetrics) -> UsageMetrics:
    """The calls in ``metrics`` that make the part ``key`` of :meth:`CostBook.priced_parts`.

    A model API's calls make one part. A pool's are its member ``key``'s calls, or with ``key``
    None the calls MOSAIC couldn't place on any member.
    """

    if api is None or api.kind != "pool":
        return metrics
    members = metrics.members or {}
    if key is not None:
        served = members.get(key) or MemberUsage()
        return UsageMetrics(
            requests=served.requests,
            prompt_tokens=served.prompt_tokens,
            completion_tokens=served.completion_tokens,
            total_tokens=served.total_tokens,
            best_effort=metrics.best_effort,
        )
    placed = MemberUsage()
    for served in members.values():
        placed = placed.plus(served)
    return UsageMetrics(
        requests=max(metrics.requests - placed.requests, 0),
        prompt_tokens=max(metrics.prompt_tokens - placed.prompt_tokens, 0),
        completion_tokens=max(metrics.completion_tokens - placed.completion_tokens, 0),
        total_tokens=max(metrics.total_tokens - placed.total_tokens, 0),
        best_effort=metrics.best_effort,
    )


@dataclass
class Priced:
    amount: float | None
    # The part of ``amount`` that is a share of reserved capacity.
    reserved: float = 0.0
    unpriced: Unpriced | None = None
    # The share of the tokens that couldn't be priced.
    unpriced_share: float = 0.0
    origins: set[PriceOrigin] = field(default_factory=set)


@dataclass
class _Left:
    key: str
    kind: Literal["deployment", "api", "grant"]
    label: str
    detail: str | None
    unpriced: Unpriced
    requests: int = 0
    tokens: int = 0


@dataclass
class CostTally:
    """A report's total cost, and the usage it leaves out because nothing prices it."""

    total: float | None = None
    reserved: float = 0.0
    # The reserved part of ``reserved`` by provisioned deployment, keyed without case.
    reserved_by_key: dict[str, float] = field(default_factory=dict)
    priced_tokens: int = 0
    unpriced_tokens: int = 0
    unpriced_requests: int = 0
    incomplete_usage: bool = False
    left: dict[str, _Left] = field(default_factory=dict)
    origins: set[PriceOrigin] = field(default_factory=set)

    def add_amount(
        self, amount: float | None, reserved: float = 0.0, key: str | None = None
    ) -> None:
        self.total = add_cost(self.total, amount)
        self.reserved += reserved
        if reserved and key is not None:
            folded = key.casefold()
            self.reserved_by_key[folded] = self.reserved_by_key.get(folded, 0.0) + reserved

    def record(
        self,
        priced: Priced,
        metrics: UsageMetrics,
        *,
        key: str,
        kind: Literal["deployment", "api", "grant"],
        label: str,
        detail: str | None,
    ) -> None:
        tokens = metrics.total_tokens
        share = 1.0 if priced.amount is None else priced.unpriced_share
        left_tokens = round(tokens * share)
        if priced.amount is not None:
            self.add_amount(priced.amount, priced.reserved, key if kind == "deployment" else None)
            self.priced_tokens += tokens - left_tokens
            self.origins.update(priced.origins)
        incomplete = priced.unpriced is not None and priced.unpriced.reason == "incompleteUsage"
        left_requests = round((metrics.ok if incomplete else metrics.requests) * share)
        if priced.unpriced is None or (
            left_tokens <= 0 and not (incomplete and left_requests > 0)
        ):
            return
        self.incomplete_usage |= incomplete
        self.unpriced_tokens += left_tokens
        self.unpriced_requests += left_requests
        item = self.left.setdefault(
            key, _Left(key=key, kind=kind, label=label, detail=detail, unpriced=priced.unpriced)
        )
        item.tokens += left_tokens
        item.requests += left_requests

    def summary(
        self,
        notes: Iterable[str] = (),
        *,
        pricing_basis: PricingBasis | None = None,
    ) -> AnalyticsCostSummary:
        ordered = sorted(
            self.left.values(), key=lambda item: (-item.tokens, -item.requests, item.label)
        )
        notes_list = list(dict.fromkeys(notes))
        resolved_basis = pricing_basis
        if resolved_basis is None:
            if isinstance(notes, _CostNotes):
                combined = self.origins | notes.origins
                resolved_basis = (
                    pricing_basis_for_origins(combined) if combined else notes.pricing_basis
                )
            elif self.origins:
                resolved_basis = pricing_basis_for_origins(self.origins)
            elif BILLING_DERIVED_NOTE in notes_list:
                resolved_basis = "billingDerived"
            elif MIXED_BILLING_NOTE in notes_list:
                resolved_basis = "mixed"
            elif CUSTOM_MANUAL_NOTE in notes_list:
                resolved_basis = "customManual"
            else:
                resolved_basis = "publicSeed"
        return AnalyticsCostSummary(
            pricing_basis=resolved_basis,
            total=None if self.total is None else round(self.total, 4),
            reserved=round(self.reserved, 4) if self.reserved else None,
            priced_tokens=self.priced_tokens,
            unpriced_tokens=self.unpriced_tokens,
            unpriced_requests=self.unpriced_requests,
            unpriced_items=len(ordered),
            unpriced=[
                AnalyticsUnpricedUse(
                    key=item.key,
                    kind=item.kind,
                    label=item.label,
                    detail=item.detail,
                    reason=item.unpriced.reason,
                    message=item.unpriced.message,
                    requests=item.requests,
                    total_tokens=item.tokens,
                )
                for item in ordered[:UNPRICED_ROWS]
            ],
            notes=notes_list,
        )


@dataclass
class CostBook:
    """Prices one report's entries. Built per request from the price list and the rollups."""

    pricer: Pricer
    scope: Scope
    today: date
    # Each provisioned deployment's tokens by month, across every gateway and caller.
    provisioned_tokens: dict[tuple[str, date], int]
    _extra_notes: list[str] = field(default_factory=list)
    _origins: set[PriceOrigin] = field(default_factory=set)
    _reserved: dict[tuple[str, date], float | None] = field(default_factory=dict)
    _resource_apis: dict[tuple[str, str], str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._resource_apis = {
            (gateway_id, api.resource_id): api.api_name
            for (gateway_id, _), api in self.scope.apis.items()
        }
        self.note(CACHED_NOTE)

    def note(self, text: str) -> None:
        if text in _BASIS_NOTES:
            return
        if text not in self._extra_notes:
            self._extra_notes.append(text)

    def record_origin(self, origin: PriceOrigin) -> None:
        self._origins.add(origin)

    def pricing_basis(self) -> PricingBasis:
        return self.pricer.pricing_basis(day=self.today, origins=self._origins)

    @property
    def notes(self) -> _CostNotes:
        basis = self.pricing_basis()
        lead = basis_note(basis, self._origins)
        return _CostNotes(
            [lead, *self._extra_notes],
            pricing_basis=basis,
            origins=self._origins,
        )

    # -- one deployment ---------------------------------------------------------------------

    def reserved_month(self, key: str, month: date) -> float | None:
        """A provisioned deployment's cost for a month, or for the month so far."""

        cache_key = (key.casefold(), month)
        if cache_key not in self._reserved:
            self._reserved[cache_key] = self.pricer.reserved_cost(key, month, self.today)
        return self._reserved[cache_key]

    def month_tokens(self, key: str, month: date) -> int:
        return self.provisioned_tokens.get((key.casefold(), month), 0)

    def _days(self, period: SummaryPeriod, start: date) -> list[date]:
        if period == "day":
            return [start] if start <= self.today else []
        return self.pricer.month_days(month_first(start), self.today)

    def price(
        self, key: str | None, period: SummaryPeriod, start: date, metrics: UsageMetrics
    ) -> Priced:
        """What one rolled-up entry's tokens cost on the deployment ``key``."""

        days = self._days(period, start)
        if not days:
            return Priced(0.0)
        facts = self.pricer.facts_for(key)
        if key is not None and facts is not None and facts.provisioned:
            return self._reserved_share(key, days, metrics)
        prompt, completion = metrics.prompt_tokens, metrics.completion_tokens
        total = metrics.total_tokens or prompt + completion
        if total <= 0:
            quiet = self.pricer.rate(key, days[-1])
            if quiet.kind != "unpriced" and quiet.entry is not None:
                self.record_origin(quiet.entry.origin)
                return Priced(0.0, origins={quiet.entry.origin})
            return (
                Priced(None, unpriced=quiet.unpriced) if quiet.kind == "unpriced" else Priced(0.0)
            )
        count = len(days)
        amount = 0.0
        priced = False
        unpriced_days = 0
        first: Unpriced | None = None
        seen: set[tuple[str, str | None]] = set()
        used_origins: set[PriceOrigin] = set()
        for day in days:
            rate: DayRate = self.pricer.rate(key, day)
            seen.add((rate.kind, rate.entry.id if rate.entry else None))
            if rate.kind == "tokens" and rate.entry is not None:
                value = token_amount(rate.entry, prompt / count, completion / count)
                if value is None:
                    unpriced_days += 1
                    first = first or Unpriced(
                        "noOutputPrice", "The price lists no output price for this model."
                    )
                else:
                    amount += value
                    priced = True
                    used_origins.add(rate.entry.origin)
                    self.record_origin(rate.entry.origin)
            else:
                unpriced_days += 1
                first = first or rate.unpriced or UNKNOWN_DEPLOYMENT
        if period == "month" and len(seen) > 1:
            self.note(AVERAGED_NOTE)
        if not priced:
            return Priced(None, unpriced=first, unpriced_share=1.0)
        return Priced(
            amount,
            unpriced=first,
            unpriced_share=unpriced_days / count,
            origins=used_origins,
        )

    def _reserved_share(self, key: str, days: list[date], metrics: UsageMetrics) -> Priced:
        """A provisioned deployment's calls share its month's reserved cost by their tokens.

        Every call in a month shares that month's cost, whichever day it was made, so a month
        MOSAIC reads only as a total is priced just as its days would be.
        """

        month = month_first(days[0])
        monthly = self.reserved_month(key, month)
        if monthly is None:
            reason = next(
                (
                    rate.unpriced
                    for day in days
                    if (rate := self.pricer.rate(key, day)).unpriced is not None
                ),
                None,
            )
            return Priced(None, unpriced=reason or UNKNOWN_DEPLOYMENT, unpriced_share=1.0)
        used_origins = {
            rate.entry.origin
            for day in self.pricer.month_days(month, self.today)
            if (rate := self.pricer.rate(key, day)).kind == "provisioned"
            and rate.entry is not None
        }
        for origin in used_origins:
            self.record_origin(origin)
        self.note(RESERVED_NOTE)
        total = metrics.total_tokens or metrics.prompt_tokens + metrics.completion_tokens
        if total <= 0:
            return Priced(0.0, origins=used_origins)
        part = monthly * total / max(self.month_tokens(key, month), total)
        return Priced(part, reserved=part, origins=used_origins)

    def idle(self, key: str, first: date, last: date) -> float:
        """Reserved capacity on days in months that had no calls to share it among."""

        total = 0.0
        day = first
        end = min(last, self.today)
        while day <= end:
            month = month_first(day)
            if self.month_tokens(key, month) <= 0:
                rate = self.pricer.rate(key, day)
                if rate.kind == "provisioned" and rate.daily is not None:
                    total += rate.daily
                    if rate.entry is not None:
                        self.record_origin(rate.entry.origin)
                day += timedelta(days=1)
            else:
                day = month_last(day) + timedelta(days=1)
        return total

    def idle_keys(self) -> list[str]:
        """Provisioned deployments that a current governed API or pool in scope fronts.

        None under a cost-center or tag filter: reserved capacity nobody called belongs to no grant,
        so to no cost center, and carries no tag.
        """

        if self.scope.by_grant:
            return []
        keys: set[str] = set()
        for gateway_id, apis in self.scope.governed.items():
            if not self.scope.in_scope(gateway_id) or gateway_id not in self.scope.gateways:
                continue
            for api in apis:
                if not self.scope.api_allowed(gateway_id, api.api_name):
                    continue
                for key in api.deployment_keys():
                    facts = self.pricer.facts_for(key)
                    if facts is not None and facts.provisioned:
                        keys.add(key)
        return sorted(keys)

    # -- what reports price -----------------------------------------------------------------

    def describe(self, key: str | None, gateway_id: str, api_name: str) -> tuple[str, str | None]:
        facts = self.pricer.facts_for(key)
        if facts is not None:
            return facts.deployment_name, facts.endpoint_name
        return self.scope.api_label(gateway_id, api_name), self.scope.gateway_name(gateway_id)

    def priced_parts(
        self, api: RolledUpApi | None, period: SummaryPeriod, start: date, metrics: UsageMetrics
    ) -> list[tuple[str | None, UsageMetrics, Priced]]:
        """An entry's calls split by the deployment that served them, each part priced.

        A model API's calls all reached the deployment it fronts, so they make one part. A pool's
        were shared among its members, so each member's calls are priced at that member's own
        deployment, and the calls MOSAIC couldn't place on a member make a part it can't price.
        """

        if api is None or api.kind != "pool":
            key = api.deployment_key if api else None
            return [(key, metrics, self.price_part(api, key, period, start, metrics))]
        parts: list[tuple[str | None, UsageMetrics, Priced]] = []
        for key in sorted(metrics.members or {}):
            part = part_of(api, key, metrics)
            parts.append((key, part, self.price_part(api, key, period, start, part)))
        rest = part_of(api, None, metrics)
        if _has_tokens(rest) or not parts:
            parts.append((None, rest, self.price_part(api, None, period, start, rest)))
        return parts

    def price_part(
        self,
        api: RolledUpApi | None,
        key: str | None,
        period: SummaryPeriod,
        start: date,
        metrics: UsageMetrics,
    ) -> Priced:
        """What calls in the part ``key`` of :meth:`priced_parts` cost, priced as the part is."""

        if api is not None and api.cost_telemetry == "aggregateOnly":
            if not _has_tokens(metrics) and metrics.ok <= 0:
                return Priced(0.0)
            self.note(BEDROCK_COST_NOTE)
            return Priced(None, unpriced=BEDROCK_UNOBSERVABLE, unpriced_share=1.0)
        if api is not None and api.kind == "pool" and key is None:
            if _has_tokens(metrics):
                return Priced(None, unpriced=POOL_UNPLACED, unpriced_share=1.0)
            return Priced(0.0)
        return self.price(key, period, start, metrics)

    def api_cost(
        self,
        gateway_id: str,
        api_name: str,
        period: SummaryPeriod,
        start: date,
        metrics: UsageMetrics,
        tally: CostTally | None = None,
    ) -> float | None:
        api = self.scope.apis.get((gateway_id, api_name))
        if api is not None and api.kind == "mcp":
            return None
        amount: float | None = None
        for key, part, priced in self.priced_parts(api, period, start, metrics):
            amount = add_cost(amount, priced.amount)
            if tally is not None:
                label, detail = self.describe(key, gateway_id, api_name)
                tally.record(
                    priced,
                    part,
                    key=key.casefold() if key else f"api:{gateway_id}/{api_name}",
                    kind="deployment" if key else "api",
                    label=label,
                    detail=detail,
                )
        return amount

    def grant_api(self, gateway_id: str, grant_key: str) -> str | None:
        grant = self.scope.grants.get(grant_key)
        if grant is None or grant.resource_kind not in {
            EntitlementResourceKind.MODEL_API,
            EntitlementResourceKind.POOL_MODEL,
        }:
            return None
        return self._resource_apis.get((gateway_id, grant.api_resource_id or ""))

    def grant_cost(
        self,
        gateway_id: str,
        grant_key: str,
        period: SummaryPeriod,
        start: date,
        metrics: UsageMetrics,
        tally: CostTally | None = None,
    ) -> float | None:
        grant = self.scope.grants.get(grant_key)
        if grant is not None and grant.resource_kind == EntitlementResourceKind.MCP_SERVER:
            return None
        api_name = self.grant_api(gateway_id, grant_key)
        if api_name is not None:
            return self.api_cost(gateway_id, api_name, period, start, metrics, tally)
        if tally is not None and metrics.total_tokens > 0:
            message = (
                "A product bundles several APIs, so MOSAIC can't tell which deployment its calls "
                "reached."
                if grant is not None and grant.resource_kind == EntitlementResourceKind.PRODUCT
                else "MOSAIC can't tell which model API this grant's calls reached."
            )
            tally.record(
                Priced(None, unpriced=Unpriced("unknownDeployment", message), unpriced_share=1.0),
                metrics,
                key=f"grant:{grant_key}",
                kind="grant",
                label=self.scope.subject(grant).label,
                detail=self.scope.resource_label(
                    grant.resource_kind if grant else None,
                    grant.resource_id if grant else None,
                    grant.resource_name if grant else None,
                ),
            )
        return None

    def summary_cost(
        self,
        summary: UsageSummary,
        api_name: str,
        metrics: UsageMetrics,
        tally: CostTally | None = None,
    ) -> float | None:
        return self.api_cost(
            summary.gateway_id,
            api_name,
            summary.period,
            date.fromisoformat(summary.period_start),
            metrics,
            tally,
        )


def days_between(first: date, last: date) -> Iterator[date]:
    day = first
    while day <= last:
        yield day
        day += timedelta(days=1)


def changed_months(pricer: Pricer, months: Iterable[date]) -> set[date]:
    """Months in which some price takes effect after the first day."""

    return {month for month in months if pricer.book.changes_within(month, month_last(month))}
