"""Usage and cost split by one tag. See ADR 0048.

Every row is made of calls MOSAIC linked to a grant. A tag set by hand belongs to the grant's cost
center or to what it grants, so a grant's figures count whole under its value. A tag read from the
caller's token is counted by the rollup for each grant, and whatever a grant's calls have beyond
that is **not recorded**: calls from before the tag was applied, or somewhere it isn't used.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

from mosaic_api.domain import CostCenterRef
from mosaic_api.services.analytics.cost import CostBook, CostTally, add_cost
from mosaic_api.services.analytics.models import (
    AnalyticsTagCenterRow,
    AnalyticsTagChoice,
    AnalyticsTagRow,
    AnalyticsTags,
    TagRowKind,
)
from mosaic_api.services.analytics.rows import entries, share, usage_values
from mosaic_api.services.analytics.views import Context
from mosaic_api.tags import OTHER_VALUE, TagDefinition
from mosaic_api.usage_telemetry import MemberUsage, UsageMetrics, UsageSummary

NOT_RECORDED = "Not recorded"
NOT_SET = "Not set"
UNATTRIBUTED_NOTE = "Calls MOSAIC couldn't link to a grant carry no tags, so they're left out."
SELF_HOSTED_NOTE = (
    "A self-hosted gateway reports tokens for a grant, not for each call. So a tag read from the "
    f"token splits its calls, while its tokens and cost are under {NOT_RECORDED}."
)
# A summary's period, start, gateway and source, then the grant link: one figure to split.
_Figure = tuple[str, str, str, str | None, str]


@dataclass
class _Tally:
    metrics: UsageMetrics = field(default_factory=UsageMetrics)
    cost: float | None = None
    grants: set[str] = field(default_factory=set)
    centers: dict[str, "_Tally"] = field(default_factory=dict)
    # The latest that calls whose own last time isn't known could have been made.
    unknown_until: datetime | None = None

    def add(
        self, metrics: UsageMetrics, cost: float | None, grant_key: str, latest: datetime | None
    ) -> None:
        self.metrics.add(metrics)
        self.cost = add_cost(self.cost, cost)
        self.grants.add(grant_key)
        # A self-hosted gateway's leftover tokens, which come with no calls, say nothing of when.
        if metrics.requests and metrics.last_seen is None and latest is not None:
            self.unknown_until = max(self.unknown_until or latest, latest)

    def figures(self) -> UsageMetrics:
        """The figures, without a last call if one at an unknown time could be later than it."""

        seen = self.metrics.last_seen
        if self.unknown_until is None or (seen is not None and seen >= self.unknown_until):
            return self.metrics
        return self.metrics.model_copy(update={"last_seen": None})


def beyond(whole: UsageMetrics, parts: Iterable[UsageMetrics]) -> UsageMetrics:
    """What ``whole`` counts that none of ``parts`` does, by the pool member that served it."""

    taken = UsageMetrics()
    for part in parts:
        taken.add(part)

    def left(name: str) -> int:
        return max(0, int(getattr(whole, name)) - int(getattr(taken, name)))

    members: dict[str, MemberUsage] = {}
    for key, usage in (whole.members or {}).items():
        used = (taken.members or {}).get(key) or MemberUsage()
        rest = MemberUsage(
            requests=max(0, usage.requests - used.requests),
            prompt_tokens=max(0, usage.prompt_tokens - used.prompt_tokens),
            completion_tokens=max(0, usage.completion_tokens - used.completion_tokens),
            total_tokens=max(0, usage.total_tokens - used.total_tokens),
        )
        if rest.requests or rest.total_tokens:
            members[key] = rest
    return UsageMetrics(
        **{
            name: left(name)
            for name in (
                "requests", "prompt_tokens", "completion_tokens", "total_tokens",
                "metered_requests", "ok", "throttled", "quota", "client_errors", "server_errors",
            )
        },
        # Nobody kept when the rest were made, so the last is known only if they are all there is.
        last_seen=None if taken.requests else whole.last_seen,
        members=members or None,
        best_effort=whole.best_effort,
    )


def _label(tag: TagDefinition, value: str | None) -> tuple[str, TagRowKind]:
    if value is None:
        return (NOT_SET, "notSet") if tag.source == "static" else (NOT_RECORDED, "notRecorded")
    if tag.source == "claim":
        if value == tag.fallback:
            return value, "fallback"
        if value == OTHER_VALUE:
            return value, "other"
    return value, "value"


def tags_report(
    context: Context,
    *,
    tag: TagDefinition | None,
    tags: Sequence[TagDefinition],
    summaries: Sequence[UsageSummary],
    costs: CostBook | None = None,
) -> AnalyticsTags:
    """Each value of ``tag``, with the cost centers its calls were charged to."""

    scope = context.scope
    choices = [AnalyticsTagChoice(key=item.key, label=item.label, source=item.source)
               for item in tags]
    if tag is None:
        return AnalyticsTags(**context.report(), tags=choices, rows=[], truncated=False)

    recorded: dict[_Figure, dict[str, UsageMetrics]] = defaultdict(dict)
    if tag.source == "claim":
        for summary, entry in entries(summaries, scope, "tag"):
            grant_key, key, value = entry.key.rsplit("|", 2)
            if key == tag.key:
                figure = (
                    summary.period, summary.period_start, summary.gateway_id, summary.runtime_id,
                    grant_key,
                )
                recorded[figure][value] = entry.metrics

    rows: dict[str | None, _Tally] = defaultdict(_Tally)
    centers: dict[str, CostCenterRef] = {}
    linked, tally = UsageMetrics(), CostTally()
    for summary, entry in entries(summaries, scope, "grant"):
        linked.add(entry.metrics)
        grant = scope.grants.get(entry.key)
        parts: dict[str | None, UsageMetrics] = {}
        if tag.source == "static":
            parts[scope.static_value(tag, grant)] = entry.metrics
        else:
            figure = (
                summary.period, summary.period_start, summary.gateway_id, summary.runtime_id,
                entry.key,
            )
            found = recorded.get(figure, {})
            parts.update(found)
            parts[None] = beyond(entry.metrics, found.values())
        charged = scope.cost_center(grant)
        if charged is not None:
            centers.setdefault(charged.id, charged)
        for name, metrics in parts.items():
            if metrics.requests <= 0 and metrics.total_tokens <= 0:
                continue
            cost = (
                costs.grant_cost(
                    summary.gateway_id,
                    entry.key,
                    summary.period,
                    date.fromisoformat(summary.period_start),
                    metrics,
                    tally,
                )
                if costs is not None
                else None
            )
            latest = entry.metrics.last_seen
            rows[name].add(metrics, cost, entry.key, latest)
            if charged is not None:
                rows[name].centers.setdefault(charged.id, _Tally()).add(
                    metrics, cost, entry.key, latest
                )

    may_miss = scope.best_effort_grants()
    # A call a self-hosted gateway never reported could have carried any value read from its token.
    # One set by hand is known from the grant.
    unsure = (
        {scope.static_value(tag, grant) for grant in may_miss.values()}
        if tag.source == "static"
        else set(rows)
        if may_miss
        else set()
    )
    unsure_centers = {grant.cost_center_id for grant in may_miss.values()}
    for name in unsure & set(rows):
        rows[name].metrics.best_effort = True
        for center_id, part in rows[name].centers.items():
            part.metrics.best_effort |= center_id in unsure_centers
    requests, tokens = linked.requests, linked.total_tokens
    spent = sum(item.cost or 0.0 for item in rows.values())

    def ordered(value: tuple[str | None, _Tally]) -> tuple[bool, float, int, int, str]:
        name, item = value
        return (
            name is None, -(item.cost or 0.0), -item.metrics.total_tokens,
            -item.metrics.requests, name or "",
        )

    found_rows = [
        AnalyticsTagRow(
            **usage_values(item.figures(), requests, tokens, item.cost),
            key=value or "",
            label=_label(tag, value)[0],
            kind=_label(tag, value)[1],
            cost_share=item.cost / spent if item.cost is not None and spent > 0 else None,
            grants=len(item.grants),
            cost_centers=[
                AnalyticsTagCenterRow(
                    **usage_values(
                        part.figures(), item.metrics.requests, item.metrics.total_tokens, part.cost
                    ),
                    key=center_id,
                    label=centers[center_id].name,
                    code=centers[center_id].code,
                )
                for center_id, part in sorted(
                    item.centers.items(),
                    key=lambda pair: (
                        -(pair[1].cost or 0.0), -pair[1].metrics.requests,
                        centers[pair[0]].name.casefold(),
                    ),
                )
            ],
        )
        for value, item in sorted(rows.items(), key=ordered)
    ]
    split_tokens = tag.source == "claim" and bool(may_miss)
    return AnalyticsTags(
        **context.report(UNATTRIBUTED_NOTE, SELF_HOSTED_NOTE if split_tokens else ""),
        tags=choices,
        tag=next(item for item in choices if item.key == tag.key),
        linked_requests=requests,
        linked_tokens=tokens,
        recorded_share=(
            share(sum(row.requests for row in found_rows if row.key), requests)
        ),
        rows=found_rows[: context.limit],
        truncated=len(found_rows) > context.limit,
        cost=tally.summary(costs.notes) if costs is not None else None,
    )
