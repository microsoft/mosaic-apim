"""Anthropic's figures for a month beside what MOSAIC measured, model by model. See ADR 0055.

It reads what an administrator imported and what the usage rollups already hold, and works the
comparison out each time a run is read. It stores nothing and changes nothing.

- Anthropic's side counts every token in the file for a model, also tokens that can't become a
  price, because MOSAIC's count includes those calls. Batches are apart: a published route doesn't
  offer them, so no gateway carries one.
- MOSAIC's side is the endpoints the review maps the model to. While it maps none, that's every
  endpoint that serves the model. An import starts with every rate left out of publishing, so
  reading only what would be published would leave the comparison empty until mappings are saved.
- Whether a gateway counts Claude's cached tokens as prompt tokens isn't known. So the tokens match
  if MOSAIC's count is near Anthropic's figure with cached tokens or without them.
- MOSAIC's cost is the cost report's: each day at its own price, from the same function.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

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
)
from mosaic_api.domain import ApiShape, Gateway, GatewayTier, gateway_tier
from mosaic_api.integrations.anthropic import ANTHROPIC_CLOUD
from mosaic_api.integrations.apim.model_apis import token_metrics_emitted
from mosaic_api.pricing import WILDCARD_MODEL, DeploymentFacts, Pricer
from mosaic_api.services.billing_ingestion import tokens_in
from mosaic_api.usage_telemetry import SummaryDimension, UsageMetrics, UsageSummary

# Two figures this close are called the same. Ordinary differences haven't been measured yet.
MARGIN = 0.02
# Any summary at all shows that the month was measured, and these are written with every other.
READ_DIMENSIONS: tuple[SummaryDimension, ...] = ("total", "deployment")

# The order differences are shown in: first what someone may have to act on, and matches last.
_SHOWN: tuple[BillingComparisonFinding, ...] = (
    "anthropicMore",
    "mosaicMore",
    "noEndpoint",
    "unclear",
    "batch",
    "cache",
    "usProcessing",
    "otherPrices",
    "priceDiffers",
    "sharedEndpoint",
    "partlyMeasured",
    "notMeasured",
    "noPrice",
    "matches",
)


def compares(run: BillingAcquisitionRun) -> bool:
    """Whether this run holds Anthropic's own figures, which only an upload brings."""

    return run.provider == "mosaicTemplate" and run.pricing_cloud == ANTHROPIC_CLOUD


@dataclass
class _Usage:
    """One endpoint's month on one gateway, all of it from the month's record or from its days."""

    served: int = 0
    counted: int = 0
    prompt: int = 0
    completion: int = 0
    total: int = 0

    def add(self, metrics: UsageMetrics) -> None:
        self.served += metrics.ok
        self.counted += metrics.metered_requests
        self.prompt += metrics.prompt_tokens
        self.completion += metrics.completion_tokens
        self.total += metrics.total_tokens or metrics.prompt_tokens + metrics.completion_tokens


@dataclass
class _Record:
    gateway_id: str
    month: _Usage = field(default_factory=_Usage)
    days: dict[date, _Usage] = field(default_factory=lambda: defaultdict(_Usage))


@dataclass
class _Side:
    """MOSAIC's figures for one model, and which gateways they do and don't come from."""

    figures: BillingMeasuredFigures
    counting: set[str] = field(default_factory=set)
    silent: set[str] = field(default_factory=set)


@dataclass
class _Reported:
    name: str
    figures: BillingReportedFigures = field(default_factory=BillingReportedFigures)

    @property
    def lowest(self) -> float:
        """What a gateway would count if it left out every token that may be a cached one."""

        return self.figures.uncached_tokens + self.figures.output_tokens

    @property
    def cached(self) -> float:
        return self.figures.cache_read_tokens + self.figures.cache_write_tokens

    @property
    def highest(self) -> float:
        return self.lowest + self.cached + self.figures.other_tokens


def _near(value: float, reported: float) -> bool:
    return abs(value - reported) <= MARGIN * reported


def _reported(
    evidence: Iterable[BillingNormalizedEvidenceItem],
) -> tuple[dict[str, _Reported], float]:
    """Anthropic's figures by model, and the tokens it named no model for."""

    found: dict[str, _Reported] = {}
    unnamed = 0.0
    for item in evidence:
        tokens = tokens_in(item)
        # A charge without tokens, such as a web search, is never part of MOSAIC's estimate.
        if tokens <= 0:
            continue
        if not item.model:
            unnamed += tokens
            continue
        figures = found.setdefault(item.model.casefold(), _Reported(item.model)).figures
        charged = item.eligible_cost_usd + item.amortized_benefit_cost_usd + item.excluded_cost_usd
        if (item.service_tier or "").casefold() == "batch":
            figures.batch_tokens += tokens
            figures.batch_charged_usd += charged
            continue
        figures.charged_usd += charged
        if (item.routing_mode or "").casefold() == "us":
            figures.us_tokens += tokens
        if item.usage_category == "inputTokens":
            figures.uncached_tokens += tokens
        elif item.usage_category == "cachedInputTokens":
            figures.cache_read_tokens += tokens
        elif item.usage_category == "cacheWriteTokens":
            figures.cache_write_tokens += tokens
        elif item.usage_category == "outputTokens":
            figures.output_tokens += tokens
        else:
            figures.other_tokens += tokens
    return found, unnamed


def _serving(facts: Iterable[DeploymentFacts], cloud: str, model: str) -> list[str]:
    """The endpoints publishing a rate for a whole cloud and model would price."""

    return [
        item.key
        for item in facts
        if item.cloud
        and item.cloud.casefold() == cloud.casefold()
        and item.model
        and (model == WILDCARD_MODEL or item.model.casefold() == model.casefold())
    ]


def _endpoints(
    run: BillingAcquisitionRun, models: Mapping[str, _Reported], pricer: Pricer
) -> dict[str, list[str]]:
    """The endpoints each model's calls went through, each once, by the review's own mappings."""

    decided = {mapping.candidate_id: mapping for mapping in run.mappings}
    chosen: dict[str, dict[str, str]] = defaultdict(dict)
    for candidate in run.candidates:
        mapping = decided.get(candidate.candidate_id)
        scope = mapping.scope if mapping else candidate.suggested_scope
        if scope == "excluded":
            continue
        if scope == "cloudModel":
            cloud = (mapping.cloud if mapping else None) or candidate.pricing_cloud
            keys = _serving(pricer.facts.values(), cloud, candidate.model)
        else:
            key = mapping.deployment_key if mapping else candidate.suggested_deployment_key
            keys = [key] if key else candidate.ambiguous_deployment_keys
        chosen[candidate.model.casefold()].update({key.casefold(): key for key in keys})
    return {
        model: list(chosen[model].values())
        if chosen.get(model)
        else _serving(pricer.facts.values(), run.pricing_cloud, reported.name)
        for model, reported in models.items()
    }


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


def _add_record(
    side: _Side, key: str, record: _Record, pricer: Pricer, days: Sequence[date]
) -> None:
    """Add one gateway's month to a model's side, with every count from the same source.

    The month's record can trail its days after a rollup that failed part way, and days expire
    while the month is kept. So the fuller of the two counts, and never a mix of them.
    """

    by_day = _Usage()
    for usage in record.days.values():
        by_day.served += usage.served
        by_day.counted += usage.counted
        by_day.prompt += usage.prompt
        by_day.completion += usage.completion
        by_day.total += usage.total
    daily = (by_day.served, by_day.total) >= (record.month.served, record.month.total)
    used = by_day if daily else record.month

    figures = side.figures
    figures.served_calls += used.served
    figures.counted_calls += used.counted
    figures.prompt_tokens += used.prompt
    figures.completion_tokens += used.completion
    if used.counted or used.total:
        side.counting.add(record.gateway_id)
    elif used.served:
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
            figures.estimate_usd = (figures.estimate_usd or 0.0) + cost.amount
        figures.estimate_partial |= cost.unpriced_days > 0
    if pricer.token_cost(key, days, 1, 1).changed:
        figures.price_changed = True
        figures.price_averaged |= not daily


def _uncounted(gateway: Gateway | None) -> BillingUncountedGateway:
    if gateway is None:
        return BillingUncountedGateway()
    sku = gateway.capabilities.sku_name
    tier = gateway_tier(sku)
    by_tier = tier != GatewayTier.UNKNOWN and not token_metrics_emitted(
        ApiShape.ANTHROPIC_MESSAGES, tier
    )
    return BillingUncountedGateway(name=gateway.name, tier=sku if by_tier else None)


def _side(
    keys: Sequence[str],
    records: Mapping[str, Sequence[_Record]],
    pricer: Pricer,
    days: Sequence[date],
    gateways: Mapping[str, Gateway],
) -> _Side:
    side = _Side(BillingMeasuredFigures())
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
            _add_record(side, key, record, pricer, days)
    if side.figures.estimate_usd is not None:
        side.figures.estimate_usd = round(side.figures.estimate_usd, 4)
    side.silent -= side.counting
    side.figures.uncounted_gateways = sorted(
        (_uncounted(gateways.get(gateway_id)) for gateway_id in side.silent),
        key=lambda item: item.name or "",
    )
    return side


def _token_verdict(reported: _Reported, measured: BillingMeasuredFigures) -> BillingFiguresVerdict:
    total = measured.prompt_tokens + measured.completion_tokens
    without_cache = reported.lowest + reported.figures.other_tokens
    if total < reported.lowest and not _near(total, reported.lowest):
        return "anthropicMore"
    if total > reported.highest and not _near(total, reported.highest):
        return "mosaicMore"
    if not (_near(total, without_cache) or _near(total, reported.highest)):
        return "unclear"
    # Output costs five times as much as input, so a close total can hide what matters. Only when
    # every token's kind is known can it be told.
    if not reported.figures.other_tokens and not _near(
        measured.completion_tokens, reported.figures.output_tokens
    ):
        return "unclear"
    return "same"


def _judge(
    reported: _Reported, side: _Side, pricer: Pricer, *, shared: bool
) -> BillingModelComparison:
    """What one model's two sets of figures show, and no more than they show."""

    figures, measured = reported.figures, side.figures
    result = BillingModelComparison(
        model=reported.name, findings=[], reported=figures, measured=measured
    )
    if not measured.endpoints:
        result.measured = None
        result.findings.append("noEndpoint")
    elif shared:
        result.findings.append("sharedEndpoint")
    elif side.silent and not side.counting:
        result.findings.append("notMeasured")
    elif reported.highest or measured.prompt_tokens or measured.completion_tokens:
        _compare(result, reported, side)
    if figures.batch_tokens:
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
    # US processing only ever adds to a charge, and never to a count of tokens.
    if figures.us_tokens and not requires_us and result.cost == "anthropicMore":
        result.findings.append("usProcessing")
    if figures.other_tokens and not settled:
        result.findings.append("otherPrices")
    explained = {"cache", "usProcessing", "otherPrices"} & set(result.findings)
    if result.cost in ("anthropicMore", "mosaicMore") and not explained:
        result.findings.append("priceDiffers")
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
    if side.silent and result.tokens in ("anthropicMore", "unclear"):
        # The calls on the gateway that counted nothing may be the whole difference.
        result.tokens = None
        result.findings.append("partlyMeasured")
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
            result.token_difference_at_least = reported.lowest != reported.highest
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
    pricer: Pricer,
    gateways: Iterable[Gateway],
    month: date,
    today: date,
) -> BillingComparison:
    """Compare a month of Anthropic's figures with the month's usage summaries.

    ``summaries`` are the month's record and its days, for :data:`READ_DIMENSIONS`. None at all
    means MOSAIC measured nothing that month, which is never the same as no usage.
    """

    reported, unnamed = _reported(evidence)
    result = BillingComparison(
        month_measured=bool(summaries), margin_percent=MARGIN * 100, unnamed_tokens=unnamed
    )
    if not summaries:
        return result
    endpoints = _endpoints(run, reported, pricer)
    lines: dict[str, int] = defaultdict(int)
    for keys in endpoints.values():
        for key in keys:
            lines[key.casefold()] += 1
    records = _records(summaries)
    days = pricer.month_days(month, today)
    by_id = {gateway.id: gateway for gateway in gateways}
    result.models = sorted(
        (
            _judge(
                model,
                _side(endpoints[folded], records, pricer, days, by_id),
                pricer,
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
    return result
