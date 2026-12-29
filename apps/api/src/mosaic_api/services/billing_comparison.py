"""Anthropic's figures for a month beside what MOSAIC measured, model by model. See ADR 0055.

It reads what an administrator imported and what the usage rollups already hold, and works the
comparison out each time a run is read. It stores nothing and changes nothing.

- Anthropic's side counts every token in the file for a model, also tokens that can't become a
  price, because MOSAIC's count includes those calls. Batches are apart: a published route doesn't
  offer them, so no gateway carries one.
- MOSAIC's side is the endpoints the review maps the model to. While it maps none, that's every
  Anthropic endpoint that serves the model, whichever cloud's prices it was given. An import starts
  with every rate left out of publishing, so reading only what would be published would leave the
  comparison empty until mappings are saved.
- Whether a gateway counts Claude's cached tokens as prompt tokens isn't known. So the tokens match
  if MOSAIC's count is near Anthropic's figure with cached tokens or without them.
- MOSAIC's counts and cost are the cost report's for the whole month: read from the same record,
  and priced by the same function. If MOSAIC's other record of the month holds more, the figures are
  too low, so nothing is concluded from them. The same goes for a pool of these endpoints with
  calls MOSAIC couldn't place on any member.
- What cached tokens, US processing and other prices can explain is bounded, by comparing apart the
  tokens MOSAIC does have a price for.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from mosaic_api.billing_pricing import (
    BillingAcquisitionRun,
    BillingComparedEndpoint,
    BillingComparison,
    BillingComparisonFinding,
    BillingFiguresVerdict,
    BillingMeasuredFigures,
    BillingModelComparison,
    BillingNormalizedEvidenceItem,
    BillingReportedFigures,
    BillingUncountedGateway,
    BillingUnreadEndpoint,
)
from mosaic_api.domain import ApiShape, Gateway, GatewayTier, ModelProvider, gateway_tier
from mosaic_api.integrations.anthropic import ANTHROPIC_CLOUD, US_PROCESSING_MULTIPLIER
from mosaic_api.integrations.apim.model_apis import token_metrics_emitted
from mosaic_api.integrations.billing_anthropic import no_charge, not_for_tokens
from mosaic_api.pricing import WILDCARD_MODEL, DeploymentFacts, Pricer
from mosaic_api.services.billing_ingestion import OTHER_PROVIDER_ISSUE, tokens_in
from mosaic_api.usage_telemetry import (
    SummaryDimension,
    UsageMetrics,
    UsageRollupState,
    UsageSummary,
)

# Two figures this close are called the same. Ordinary differences haven't been measured yet.
MARGIN = 0.02
# Any summary at all shows that the month was measured, and these are written with every other.
READ_DIMENSIONS: tuple[SummaryDimension, ...] = ("total", "deployment", "api")

# The order differences are shown in: first what someone may have to act on, and matches last.
_SHOWN: tuple[BillingComparisonFinding, ...] = (
    "anthropicMore",
    "mosaicMore",
    "noEndpoint",
    "mappingFindsNone",
    "unclear",
    "batch",
    "cache",
    "usProcessing",
    "otherPrices",
    "priceDiffers",
    "chargeWithoutTokens",
    "tokensWithoutCharge",
    "sharedEndpoint",
    "monthIncomplete",
    "partlyMeasured",
    "notMeasured",
    "noPrice",
    "matches",
)


def compares(run: BillingAcquisitionRun) -> bool:
    """Whether this run holds Anthropic's own figures, which only an upload brings.

    Importing a file for Anthropic's pricing cloud says that it does, unless its rows name another
    provider. The import keeps that as a warning in the review.
    """

    return (
        run.provider == "mosaicTemplate"
        and run.pricing_cloud == ANTHROPIC_CLOUD
        and all(issue.code != OTHER_PROVIDER_ISSUE for issue in run.issues)
    )


@dataclass
class _Usage:
    """What was used, all of it from the month's record or all of it from its days."""

    served: int = 0
    # Calls whose end was never reported, so MOSAIC can't say how they were answered.
    unknown: int = 0
    counted: int = 0
    prompt: int = 0
    completion: int = 0
    total: int = 0

    def add(self, metrics: UsageMetrics) -> None:
        self.served += metrics.ok
        self.unknown += metrics.unknown_outcomes
        self.counted += metrics.metered_requests
        self.prompt += metrics.prompt_tokens
        self.completion += metrics.completion_tokens
        self.total += metrics.total_tokens or metrics.prompt_tokens + metrics.completion_tokens

    def exceeds(self, other: "_Usage") -> bool:
        """Whether this holds more of anything. A higher total can hide a lower part."""

        return (
            self.served > other.served
            or self.served + self.unknown > other.served + other.unknown
            or self.prompt > other.prompt
            or self.completion > other.completion
            or self.total > other.total
        )


@dataclass
class _Record:
    """One endpoint's month on one gateway, or on one self-hosted gateway that shares its name."""

    gateway_id: str
    month: _Usage = field(default_factory=_Usage)
    days: dict[date, _Usage] = field(default_factory=lambda: defaultdict(_Usage))

    def by_day(self) -> _Usage:
        whole = _Usage()
        for usage in self.days.values():
            whole.served += usage.served
            whole.unknown += usage.unknown
            whole.counted += usage.counted
            whole.prompt += usage.prompt
            whole.completion += usage.completion
            whole.total += usage.total
        return whole

    def had(self, kind: Literal["served", "unknown"]) -> bool:
        return bool(getattr(self.month, kind) or getattr(self.by_day(), kind))


@dataclass
class _Side:
    """MOSAIC's figures for one model, and what they're made of."""

    figures: BillingMeasuredFigures
    prompt_usd: float = 0.0
    completion_usd: float = 0.0
    # The gateways of the records that counted tokens, and of those with calls they counted none
    # for. One gateway can be in both, when it has several records or lost the end of some calls.
    counting: set[str] = field(default_factory=set)
    silent: set[str] = field(default_factory=set)

    def at_its_price(self, prompt: float, completion: float) -> float:
        """What these tokens cost at the average price MOSAIC's estimate gives its own."""

        figures = self.figures
        return prompt * (
            self.prompt_usd / figures.prompt_tokens if figures.prompt_tokens else 0.0
        ) + completion * (
            self.completion_usd / figures.completion_tokens if figures.completion_tokens else 0.0
        )


@dataclass
class _Reported:
    name: str
    figures: BillingReportedFigures = field(default_factory=BillingReportedFigures)
    # The part MOSAIC has a price for: tokens that are neither cached nor at another price.
    priced_usd: float = 0.0
    us_prompt: float = 0.0
    us_output: float = 0.0

    @property
    def lowest(self) -> float:
        """What a gateway would count if it left out every token that may be a cached one."""

        return self.figures.uncached_tokens + self.figures.output_tokens

    @property
    def cached(self) -> float:
        return self.figures.cache_read_tokens + self.figures.cache_write_tokens

    @property
    def of_any_kind(self) -> float:
        """Tokens the file doesn't give the kind of, so each may be output or not."""

        return self.figures.other_tokens + self.figures.uncharged_tokens

    @property
    def highest(self) -> float:
        return self.lowest + self.cached + self.of_any_kind


def _near(value: float, reported: float) -> bool:
    return abs(value - reported) <= MARGIN * reported


def _outside(value: float, lowest: float, highest: float) -> BillingFiguresVerdict | None:
    """Which side has more, when a count of MOSAIC's is beyond what Anthropic's can mean."""

    if value < lowest and not _near(value, lowest):
        return "anthropicMore"
    if value > highest and not _near(value, highest):
        return "mosaicMore"
    return None


def _reported(
    evidence: Iterable[BillingNormalizedEvidenceItem],
) -> tuple[dict[str, _Reported], _Reported]:
    """Anthropic's figures by model, and what it named no model for."""

    found: dict[str, _Reported] = {}
    unnamed = _Reported("")
    for item in evidence:
        tokens = max(tokens_in(item), 0.0)
        charged = item.eligible_cost_usd + item.amortized_benefit_cost_usd + item.excluded_cost_usd
        # A charge for something else, such as a web search, is never part of MOSAIC's estimate. One
        # for tokens without their number is, so it's kept.
        if not tokens and (not charged or not_for_tokens(item.excluded_reason)):
            continue
        if not item.model:
            unnamed.figures.other_tokens += tokens
            unnamed.figures.charged_usd += charged
            continue
        model = found.setdefault(item.model.casefold(), _Reported(item.model))
        figures = model.figures
        if (item.service_tier or "").casefold() == "batch":
            figures.batch_tokens += tokens
            figures.batch_charged_usd += charged
            continue
        if not tokens:
            figures.uncounted_charged_usd += charged
            continue
        figures.charged_usd += charged
        in_us = (item.routing_mode or "").casefold() == "us"
        if in_us:
            figures.us_tokens += tokens
        if item.usage_category in ("inputTokens", "outputTokens"):
            model.priced_usd += charged
            if in_us and item.usage_category == "inputTokens":
                model.us_prompt += tokens
            elif in_us:
                model.us_output += tokens
        if item.usage_category == "inputTokens":
            figures.uncached_tokens += tokens
        elif item.usage_category == "cachedInputTokens":
            figures.cache_read_tokens += tokens
        elif item.usage_category == "cacheWriteTokens":
            figures.cache_write_tokens += tokens
        elif item.usage_category == "outputTokens":
            figures.output_tokens += tokens
        elif no_charge(item.excluded_reason):
            figures.uncharged_tokens += tokens
        else:
            figures.other_tokens += tokens
    return found, unnamed


def _priced_by(facts: Iterable[DeploymentFacts], cloud: str, model: str) -> list[str]:
    """The endpoints publishing a rate for a whole cloud and model would price."""

    return [
        item.key
        for item in facts
        if item.cloud
        and item.cloud.casefold() == cloud.casefold()
        and item.model
        and (model == WILDCARD_MODEL or item.model.casefold() == model.casefold())
    ]


def _billed_by_anthropic(facts: Iterable[DeploymentFacts]) -> list[DeploymentFacts]:
    """The endpoints whose calls are on Anthropic's bill.

    Not by pricing cloud: an administrator can give any endpoint another cloud's prices.
    """

    return [item for item in facts if item.provider == ModelProvider.ANTHROPIC]


def _endpoints(
    run: BillingAcquisitionRun, models: Mapping[str, _Reported], pricer: Pricer
) -> tuple[dict[str, list[str]], set[str]]:
    """The endpoints each model's calls went through, each once, by the review's own mappings.

    With them, the models an administrator mapped, whatever that finds. Any other model gets every
    endpoint that serves it and is on Anthropic's bill.
    """

    decided = {mapping.candidate_id: mapping for mapping in run.mappings}
    chosen: dict[str, dict[str, str]] = defaultdict(dict)
    for candidate in run.candidates:
        mapping = decided.get(candidate.candidate_id)
        scope = mapping.scope if mapping else candidate.suggested_scope
        if scope == "excluded":
            continue
        if scope == "cloudModel":
            cloud = (mapping.cloud if mapping else None) or candidate.pricing_cloud
            keys = _priced_by(pricer.facts.values(), cloud, candidate.model)
        else:
            key = mapping.deployment_key if mapping else candidate.suggested_deployment_key
            keys = [key] if key else candidate.ambiguous_deployment_keys
        # What the import suggests isn't a choice until someone confirms it. One that finds nothing
        # leaves the model unmapped, and a confirmed one is kept: publishing would price nothing.
        if keys or (mapping and mapping.confirmed):
            chosen[candidate.model.casefold()].update({key.casefold(): key for key in keys})
    endpoints = {
        model: list(chosen[model].values())
        if model in chosen
        else [
            item.key
            for item in _billed_by_anthropic(pricer.facts.values())
            if (item.model or "").casefold() == model
        ]
        for model in models
    }
    return endpoints, set(chosen)


def _records(summaries: Iterable[UsageSummary]) -> dict[str, list[_Record]]:
    """Each endpoint's month on each gateway, as a total and by day."""

    found: dict[tuple[str, str, str], _Record] = {}
    for summary in summaries:
        if summary.dimension != "deployment":
            continue
        for entry in summary.entries:
            source = (entry.key.casefold(), summary.gateway_id, summary.runtime_id or "")
            record = found.setdefault(source, _Record(summary.gateway_id))
            if summary.period == "month":
                record.month.add(entry.metrics)
            else:
                record.days[date.fromisoformat(summary.period_start)].add(entry.metrics)
    by_key: dict[str, list[_Record]] = defaultdict(list)
    for (key, _, _), record in found.items():
        by_key[key].append(record)
    return by_key


def _unplaced(metrics: UsageMetrics) -> bool:
    """Whether a pool answered calls that MOSAIC couldn't place on any of its members.

    A pool refuses some calls before it chooses a member. Those are in its figures and are nobody's
    usage, so only what can't be one of them counts.
    """

    placed = (metrics.members or {}).values()
    return (
        metrics.prompt_tokens > sum(item.prompt_tokens for item in placed)
        or metrics.completion_tokens > sum(item.completion_tokens for item in placed)
        or metrics.total_tokens > sum(item.total_tokens for item in placed)
        or metrics.ok + metrics.unknown_outcomes > sum(item.requests for item in placed)
    )


def _unplaced_pools(
    summaries: Iterable[UsageSummary], states: Iterable[UsageRollupState]
) -> dict[str, set[str]]:
    """By endpoint, the pools it's in that answered calls MOSAIC couldn't place.

    Those calls are in the pool's own figures and in no endpoint's.
    """

    pools = {
        (state.gateway_id, state.runtime_id or "", api.api_name.casefold()): api
        for state in states
        for api in state.apis
        if api.kind == "pool"
    }
    found: dict[str, set[str]] = defaultdict(set)
    for summary in summaries:
        if summary.dimension != "api":
            continue
        for entry in summary.entries:
            pool = pools.get((summary.gateway_id, summary.runtime_id or "", entry.key.casefold()))
            if pool is not None and _unplaced(entry.metrics):
                for key in pool.deployment_keys():
                    found[key.casefold()].add(pool.display_name)
    return found


def _add_record(
    side: _Side, key: str, record: _Record, pricer: Pricer, days: Sequence[date], *, daily: bool
) -> None:
    """Add one record's month to a model's side, with every count from the source a report reads.

    The month's record can trail its days after a rollup that failed part way. That's said, and
    never made up for, because the figures would then differ from the cost report's.
    """

    figures = side.figures
    used, other = record.month, record.by_day()
    if daily:
        used, other = other, used
    if other.exceeds(used):
        figures.behind = "days" if daily else "month"
    figures.served_calls += used.served
    figures.unknown_calls += used.unknown
    figures.counted_calls += used.counted
    figures.prompt_tokens += used.prompt
    figures.completion_tokens += used.completion
    counts = bool(used.counted or used.total)
    if counts:
        side.counting.add(record.gateway_id)
    if used.unknown or (used.served and not counts):
        side.silent.add(record.gateway_id)
    if not used.total:
        return
    parts = (
        [([day], usage) for day, usage in record.days.items() if usage.total]
        if daily
        else [(days, record.month)]
    )
    for part_days, usage in parts:
        cost = pricer.token_cost(key, part_days, usage.prompt, usage.completion)
        if cost.amount is not None:
            prompt_usd = pricer.token_cost(key, part_days, usage.prompt, 0).amount or 0.0
            side.prompt_usd += prompt_usd
            side.completion_usd += cost.amount - prompt_usd
            figures.estimate_usd = (figures.estimate_usd or 0.0) + cost.amount
        figures.estimate_partial |= cost.unpriced_days > 0
    if pricer.token_cost(key, days, 1, 1).changed:
        figures.price_changed = True
        figures.price_averaged |= not daily


def _uncounted(gateway: Gateway | None, *, counts: bool) -> BillingUncountedGateway:
    """A gateway to name for calls without a count. ``counts`` when it did count others."""

    if gateway is None:
        return BillingUncountedGateway()
    sku = gateway.capabilities.sku_name
    tier = gateway_tier(sku)
    by_tier = (
        not counts
        and tier != GatewayTier.UNKNOWN
        and not token_metrics_emitted(ApiShape.ANTHROPIC_MESSAGES, tier)
    )
    return BillingUncountedGateway(name=gateway.name, tier=sku if by_tier else None)


def _side(
    keys: Sequence[str],
    records: Mapping[str, Sequence[_Record]],
    pricer: Pricer,
    days: Sequence[date],
    gateways: Mapping[str, Gateway],
    unplaced: Mapping[str, set[str]],
    *,
    daily: bool,
) -> _Side:
    side = _Side(BillingMeasuredFigures())
    side.figures.unplaced_pools = sorted(
        {pool for key in keys for pool in unplaced.get(key.casefold(), ())}
    )
    for key in keys:
        facts = pricer.facts_for(key)
        side.figures.endpoints.append(
            BillingComparedEndpoint(
                key=key,
                name=facts.endpoint_name if facts else key.partition("/")[2] or key,
                current=facts is not None,
            )
        )
        for record in records.get(key.casefold(), ()):
            _add_record(side, key, record, pricer, days, daily=daily)
    if side.figures.estimate_usd is not None:
        side.figures.estimate_usd = round(side.figures.estimate_usd, 4)
    side.figures.uncounted_gateways = sorted(
        (
            _uncounted(gateways.get(gateway_id), counts=gateway_id in side.counting)
            for gateway_id in side.silent
        ),
        key=lambda item: item.name or "",
    )
    return side


def _token_verdict(reported: _Reported, measured: BillingMeasuredFigures) -> BillingFiguresVerdict:
    total = measured.prompt_tokens + measured.completion_tokens
    without_cache = reported.lowest + reported.of_any_kind
    if more := _outside(total, reported.lowest, reported.highest):
        return more
    if not (_near(total, without_cache) or _near(total, reported.highest)):
        return "unclear"
    # Output costs five times as much as input, so a close total can hide what matters.
    output = reported.figures.output_tokens
    if _outside(measured.completion_tokens, output, output + reported.of_any_kind):
        return "unclear"
    return "same"


def _price_gap(reported: _Reported, side: _Side) -> float:
    """What Anthropic charged beyond MOSAIC's price, for the tokens MOSAIC has a price for.

    It has none for cached tokens or those at another price, so whatever they cost is theirs.
    """

    return reported.priced_usd - side.at_its_price(
        reported.figures.uncached_tokens, reported.figures.output_tokens
    )


def _surcharge(reported: _Reported, side: _Side) -> float:
    """The most US processing can add to those tokens: a tenth, for the ones it was used for."""

    return side.at_its_price(reported.us_prompt, reported.us_output) * (
        US_PROCESSING_MULTIPLIER - 1
    )


def _matters(amount: float, charged: float) -> bool:
    """Whether an amount is a difference. Half a cent, so that rounding never is."""

    return abs(amount) >= 0.005 and abs(amount) > MARGIN * charged


def _judge(
    reported: _Reported, side: _Side, pricer: Pricer, *, mapped: bool, shared: bool
) -> BillingModelComparison:
    """What one model's two sets of figures show, and no more than they show."""

    figures, measured = reported.figures, side.figures
    result = BillingModelComparison(
        model=reported.name, findings=[], reported=figures, measured=measured
    )
    if not measured.endpoints:
        result.measured = None
        # A mapping can find none where MOSAIC has one, such as one with another cloud's prices.
        result.findings.append("mappingFindsNone" if mapped else "noEndpoint")
    elif shared:
        result.findings.append("sharedEndpoint")
    elif measured.behind:
        result.findings.append("monthIncomplete")
    elif side.silent and not side.counting:
        result.findings.append("notMeasured")
    elif measured.unplaced_pools:
        # Any of those calls may be this model's, so its figures may be too low.
        result.findings.append("partlyMeasured")
    elif (
        reported.highest
        or figures.uncounted_charged_usd
        or measured.prompt_tokens
        or measured.completion_tokens
    ):
        _compare(result, reported, side)
    if figures.batch_tokens or figures.batch_charged_usd:
        result.findings.append("batch")
    if result.tokens is None:
        return _ordered(result)

    # Anthropic's own prices explain nothing about a model MOSAIC saw no calls to, or about tokens
    # that match when there's no estimate beside the charge.
    settled = not measured.served_calls or (
        result.tokens == "same" and result.cost in (None, "same")
    )
    if reported.cached and not settled:
        result.findings.append("cache")
    requires_us = all(
        (facts := pricer.facts_for(endpoint.key)) is not None and facts.price_multiplier != 1.0
        for endpoint in measured.endpoints
    )
    if figures.other_tokens and not settled:
        result.findings.append("otherPrices")
    if result.cost in ("anthropicMore", "mosaicMore"):
        left = _price_gap(reported, side)
        # US processing only ever adds to a charge, and never to a count of tokens. Where the
        # endpoint requires it, MOSAIC's estimate already has it.
        if (
            figures.us_tokens
            and not requires_us
            and (result.cost == "anthropicMore" or _matters(max(left, 0), figures.charged_usd))
        ):
            result.findings.append("usProcessing")
            if left > 0:
                left = max(left - _surcharge(reported, side), 0.0)
        if not {"cache", "usProcessing", "otherPrices"} & set(result.findings):
            result.findings.append("priceDiffers")
        elif _matters(left, figures.charged_usd):
            result.findings.append("priceDiffers")
            result.unexplained_usd = round(left, 4)
    used = measured.prompt_tokens + measured.completion_tokens
    if used and (measured.estimate_partial or measured.estimate_usd is None):
        result.findings.append("noPrice")
    if not result.findings:
        result.findings.append("matches")
    return _ordered(result)


def _compare(result: BillingModelComparison, reported: _Reported, side: _Side) -> None:
    figures, measured = reported.figures, side.figures
    total = measured.prompt_tokens + measured.completion_tokens
    result.tokens = _token_verdict(reported, measured)
    if figures.uncounted_charged_usd:
        # Anthropic's count is too low by an unknown number, so only "more" can still be told.
        result.findings.append("chargeWithoutTokens")
        if result.tokens != "anthropicMore":
            result.tokens = None
    if side.silent and result.tokens in ("anthropicMore", "unclear"):
        # The calls on the gateway that counted nothing may be the whole difference.
        result.tokens = None
        result.findings.append("partlyMeasured")
    if result.tokens is None:
        return
    if result.tokens == "anthropicMore":
        result.token_difference = reported.lowest - total
    elif result.tokens == "mosaicMore":
        result.token_difference = total - reported.highest
    if result.tokens != "same":
        if result.tokens == "unclear":
            result.findings.append("unclear")
        else:
            result.findings.append(result.tokens)
            result.token_difference_at_least = (
                reported.lowest != reported.highest or bool(figures.uncounted_charged_usd)
            )
        return
    if figures.uncharged_tokens:
        # The charge is too low by an unknown amount, so an estimate can't be held against it.
        result.findings.append("tokensWithoutCharge")
        return
    if measured.estimate_usd is None or measured.estimate_partial:
        return
    more = figures.charged_usd - measured.estimate_usd
    # Half a cent, so that rounding is never a difference.
    if abs(more) < 0.005 or _near(measured.estimate_usd, figures.charged_usd):
        result.cost = "same"
        return
    result.cost = "anthropicMore" if more > 0 else "mosaicMore"
    result.cost_difference_usd = round(abs(more), 4)


def _ordered(result: BillingModelComparison) -> BillingModelComparison:
    result.findings.sort(key=_SHOWN.index)
    return result


def compare(
    run: BillingAcquisitionRun,
    evidence: Iterable[BillingNormalizedEvidenceItem],
    *,
    summaries: Sequence[UsageSummary],
    states: Iterable[UsageRollupState],
    pricer: Pricer,
    gateways: Iterable[Gateway],
    month: date,
    today: date,
    retention_days: int,
) -> BillingComparison:
    """Compare a month of Anthropic's figures with the month's usage summaries.

    ``summaries`` are the month's record and its days, for :data:`READ_DIMENSIONS`. None at all
    means MOSAIC measured nothing that month, which is never the same as no usage. ``states`` are
    the rollups' own, which name each pool's members.
    """

    reported, unnamed = _reported(evidence)
    result = BillingComparison(
        month_measured=bool(summaries),
        margin_percent=MARGIN * 100,
        unnamed_tokens=unnamed.figures.other_tokens,
        unnamed_charged_usd=unnamed.figures.charged_usd,
    )
    if not summaries:
        return result
    endpoints, mapped = _endpoints(run, reported, pricer)
    lines: dict[str, int] = defaultdict(int)
    for keys in endpoints.values():
        for key in keys:
            lines[key.casefold()] += 1
    records = _records(summaries)
    unplaced = _unplaced_pools(summaries, states)
    days = pricer.month_days(month, today)
    daily = month in pricer.months_by_day([month], today, retention_days)
    by_id = {gateway.id: gateway for gateway in gateways}
    result.models = sorted(
        (
            _judge(
                model,
                _side(endpoints[folded], records, pricer, days, by_id, unplaced, daily=daily),
                pricer,
                mapped=folded in mapped,
                shared=any(lines[key.casefold()] > 1 for key in endpoints[folded]),
            )
            for folded, model in reported.items()
        ),
        key=lambda line: (
            _SHOWN.index(line.findings[0]),
            -line.reported.charged_usd,
            line.model,
        ),
    )
    result.unread = sorted(
        (
            BillingUnreadEndpoint(
                model=facts.model or facts.deployment_name,
                name=facts.endpoint_name,
                served=any(record.had("served") for record in own),
            )
            for facts in _billed_by_anthropic(pricer.facts.values())
            if facts.key.casefold() not in lines
            and (own := records.get(facts.key.casefold(), ()))
            and any(record.had("served") or record.had("unknown") for record in own)
        ),
        key=lambda item: (item.model, item.name),
    )
    return result
