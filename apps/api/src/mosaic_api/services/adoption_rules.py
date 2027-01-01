"""Pure adoption rules: which rule a new model matches, and whether it's added, held or blocked.

Nothing here reads or writes. A preview, the worker, an approval and the check before a write give
the same answer for the same facts. See ADR 0058.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from mosaic_api.cost_centers import (
    MAX_LIMITS,
    MAX_RESOURCE_ACCESS,
    CostCenter,
    CostCenterLimit,
    CostCenterResourceAccess,
    CostCenterResourceAccessMode,
    PersonLimits,
    PooledQuota,
    exact_resource_key,
)
from mosaic_api.domain import EntitlementResource, ModelProvider
from mosaic_api.model_adoption import (
    MAX_ADOPTION_HISTORY,
    AdoptedAccess,
    Adoption,
    AdoptionBounds,
    AdoptionCheck,
    AdoptionDecision,
    AdoptionHistoryEntry,
    AdoptionMode,
    AdoptionOutcome,
    AdoptionPolicy,
    AdoptionRule,
    AdoptionSettings,
    AdoptionStatus,
    Ceilings,
    CenterBounds,
    ClassBound,
    ExplicitLimits,
    adoption_digest,
)

# The most of each period that can fall in one calendar month, so a shorter or longer period can't
# get past a monthly ceiling. A month touches six weeks at most, and a year's quota can go in one.
PERIODS_IN_A_MONTH = {"Hourly": 744, "Daily": 31, "Weekly": 6, "Monthly": 1, "Yearly": 1}
_MODES: dict[AdoptionMode, int] = {"hold": 0, "add": 1}


# -- bounds --------------------------------------------------------------------------------------


def effective_bounds(bounds: AdoptionBounds, own: CenterBounds | None) -> AdoptionBounds:
    """The stricter of the tenant's and the cost center's, one bound at a time.

    A cost center's own bound that is looser changes nothing, whenever it was saved.
    """

    if own is None:
        return bounds
    changes: dict[str, object] = {}
    for name in (*Ceilings.model_fields, "max_adds"):
        limits = [
            value for value in (getattr(bounds, name), getattr(own, name)) if value is not None
        ]
        changes[name] = min(limits, default=None)
    for name in ("automatic_access_allowed", "production_allowed"):
        changes[name] = getattr(bounds, name) and getattr(own, name) is not False
    for name in ("pooled_quota_required", "budget_required"):
        changes[name] = getattr(bounds, name) or getattr(own, name) is True
    if own.classes is not None:
        allowed = {item.class_key: item.most for item in bounds.classes}
        changes["classes"] = [
            ClassBound(
                class_key=item.class_key,
                most=min(item.most, allowed[item.class_key], key=_MODES.__getitem__),
            )
            for item in own.classes
            if item.class_key in allowed
        ]
    return bounds.model_copy(update=changes)


def looser_bounds(bounds: AdoptionBounds, own: CenterBounds) -> list[str]:
    """The cost center's own bounds that ask for more than the tenant's allow."""

    effective = effective_bounds(bounds, own)
    return [
        name
        for name in CenterBounds.model_fields
        if name != "cost_center_id"
        and getattr(own, name) is not None
        and getattr(own, name) != getattr(effective, name)
    ]


# -- what a rule proposes ------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelFacts:
    """One published model, as it is at this moment."""

    resource: EntitlementResource
    name: str
    provider: ModelProvider | None
    class_key: str | None
    # MOSAIC published it, and its gateway has it.
    published: bool
    government: bool = False
    # None when its gateway has no environment, so MOSAIC can't tell.
    production: bool | None = None
    # US dollars per million tokens. None when the price list doesn't say.
    # A model that has no output, such as an embedding model, has a known one only if someone has
    # priced it at zero. The price list can't otherwise say that it isn't just missing.
    input_price: float | None = None
    output_price: float | None = None


@dataclass(frozen=True)
class Proposal:
    rule: AdoptionRule
    access: AdoptedAccess | None
    # None when the rule copies limits that aren't there.
    person: PersonLimits | None
    pool: PooledQuota | None

    def limit(self, resource: EntitlementResource) -> CostCenterLimit | None:
        if self.person is None and self.pool is None:
            return None
        return CostCenterLimit(resource=resource, person=self.person, pool=self.pool)


def rule_limits(
    rule: AdoptionRule, center: CostCenter
) -> tuple[PersonLimits | None, PooledQuota | None]:
    if isinstance(rule.limits, ExplicitLimits):
        return rule.limits.person, rule.limits.pool
    copied = center.limit_for(rule.limits.resource)
    return (copied.person, copied.pool) if copied is not None else (None, None)


def has_settings(center: CostCenter, resource: EntitlementResource) -> bool:
    """Whether the cost center already has a limit or an access mode for it."""

    key = exact_resource_key(resource)
    return center.limit_for(resource) is not None or any(
        exact_resource_key(item.resource) == key for item in center.resource_access
    )


def propose(rules: Sequence[AdoptionRule], center: CostCenter, model: ModelFacts) -> Proposal | str:
    """The first rule that matches and what it would add, or why there's nothing to do."""

    if not model.published:
        return "MOSAIC doesn't publish it at the moment."
    if model.government:
        return "Azure Government models aren't adopted by rule."
    if model.class_key is None:
        return "It has no class, so no rule matches it."
    if has_settings(center, model.resource):
        return f"{center.name} already has settings for it, and a rule never changes those."
    for rule in rules:
        if model.class_key in rule.classes and (
            not rule.providers or model.provider in rule.providers
        ):
            person, pool = rule_limits(rule, center)
            return Proposal(rule, rule.access, person, pool)
    return "No rule covers its class and provider."


# -- what the bounds and the facts say -----------------------------------------------------------


def _block(code: str, message: str) -> AdoptionCheck:
    return AdoptionCheck(code=code, result="block", message=message[:1000])


def _hold(code: str, message: str) -> AdoptionCheck:
    return AdoptionCheck(code=code, result="hold", message=message[:1000])


# What these say is about the limits themselves, so other limits could change it.
LIMIT_CHECKS = frozenset(
    {
        *("nothingToCopy", "pooledQuotaMissing", "limitMissing", "limitTooHigh"),
        *("costUnlimited", "costTooHigh"),
    }
)


def _monthly(quota: int | None, period: str | None) -> int | None:
    return None if quota is None or period is None else quota * PERIODS_IN_A_MONTH[period]


def bound_checks(
    class_key: str,
    access: AdoptedAccess | None,
    person: PersonLimits | None,
    pool: PooledQuota | None,
    bounds: AdoptionBounds,
) -> list[AdoptionCheck]:
    """What an add would break in the bounds, whoever asks for it. Saving a rule checks this too."""

    if person is None and pool is None:
        return [
            _block(
                "nothingToCopy",
                "The rule copies another model's limits, and this cost center has none for it.",
            )
        ]
    checks: list[AdoptionCheck] = []
    if class_key not in {item.class_key for item in bounds.classes}:
        checks.append(
            _block("classNotAllowed", f"The bounds don't let a rule adopt {class_key} models.")
        )
    if access == "automatic" and not bounds.automatic_access_allowed:
        checks.append(
            _block("automaticNotAllowed", "The bounds don't let a rule choose Automatic access.")
        )
    if bounds.pooled_quota_required and pool is None:
        checks.append(
            _block("pooledQuotaMissing", "The bounds require a pooled monthly quota.")
        )
    if bounds.max_monthly_cost is not None and (pool is None or pool.monthly_tokens is None):
        checks.append(
            _block(
                "costUnlimited",
                "The bounds limit what a model may cost in a month, so it needs a pooled quota of "
                "tokens. A quota of calls doesn't limit the cost.",
            )
        )
    for label, value, ceiling in (
        (
            "tokens a minute for each person",
            person.tokens_per_minute if person else None,
            bounds.max_person_tokens_per_minute,
        ),
        (
            "tokens a month for each person",
            _monthly(person.token_quota, person.token_quota_period) if person else None,
            bounds.max_person_monthly_tokens,
        ),
        (
            "calls a minute for each person",
            person.calls_per_minute if person else None,
            bounds.max_person_calls_per_minute,
        ),
        (
            "calls a month for each person",
            _monthly(person.call_quota, person.call_quota_period) if person else None,
            bounds.max_person_monthly_calls,
        ),
        (
            "tokens a month for everyone together",
            pool.monthly_tokens if pool else None,
            bounds.max_pooled_monthly_tokens,
        ),
        (
            "calls a month for everyone together",
            pool.monthly_calls if pool else None,
            bounds.max_pooled_monthly_calls,
        ),
    ):
        if ceiling is None:
            continue
        if value is None:
            checks.append(
                _block("limitMissing", f"It sets no limit on {label}. The most is {ceiling:,}.")
            )
        elif value > ceiling:
            checks.append(
                _block("limitTooHigh", f"It allows {value:,} {label}. The most is {ceiling:,}.")
            )
    return checks


def _price_checks(
    model: ModelFacts, pool: PooledQuota | None, bounds: AdoptionBounds
) -> list[AdoptionCheck]:
    checks: list[AdoptionCheck] = []
    if missing := [
        label
        for label, price in (("input", model.input_price), ("output", model.output_price))
        if price is None
    ]:
        checks.append(
            _hold("priceUnknown", f"The price list has no {' or '.join(missing)} price for it.")
        )
    for label, price, ceiling in (
        ("input", model.input_price, bounds.max_input_price),
        ("output", model.output_price, bounds.max_output_price),
    ):
        if price is not None and ceiling is not None and price > ceiling:
            checks.append(
                _block(
                    "priceTooHigh",
                    f"Its {label} price is ${price:,.2f} per million tokens. The bounds allow "
                    f"${ceiling:,.2f}.",
                )
            )
    # Without a pooled quota of tokens the bounds have already refused it.
    if bounds.max_monthly_cost is not None and pool is not None and pool.monthly_tokens is not None:
        prices = [item for item in (model.input_price, model.output_price) if item is not None]
        cost = pool.monthly_tokens * max(prices, default=0) / 1_000_000
        if cost > bounds.max_monthly_cost:
            checks.append(
                _block(
                    "costTooHigh",
                    f"Its pooled quota could cost ${cost:,.2f} a month. The bounds allow "
                    f"${bounds.max_monthly_cost:,.2f}.",
                )
            )
    return checks


def decide(
    settings: AdoptionSettings,
    *,
    rules_enabled: bool,
    bounds: AdoptionBounds,
    center: CostCenter,
    model: ModelFacts,
    proposal: Proposal | str,
    # What the checks an administrator's own change would go through said no to.
    refused: Sequence[str] = (),
    has_budget: bool,
    recent_adds: int,
    always_running: bool,
) -> AdoptionDecision:
    """What happens to one new model in one cost center. ``bounds`` are the effective ones."""

    def nothing(reason: str) -> AdoptionDecision:
        return AdoptionDecision(outcome=AdoptionOutcome.NOTHING, reason=reason)

    if not settings.enabled:
        return nothing("Adding new models by rule is off, so nothing would happen.")
    if not rules_enabled:
        return nothing("This cost center's rules are off, so nothing would happen.")
    if isinstance(proposal, str):
        return nothing(proposal)
    class_key = model.class_key or ""
    checks = [
        *bound_checks(class_key, proposal.access, proposal.person, proposal.pool, bounds),
        *_price_checks(model, proposal.pool, bounds),
        *(_block("notPossible", message) for message in refused),
    ]
    if bounds.budget_required and not has_budget:
        checks.append(_block("budgetMissing", f"{center.name} has no monthly budget."))
    if not center.is_general and center.verified_group_object_id is None:
        checks.append(_block("groupNotReady", f"{center.name} has no verified Entra group."))
    if len(center.limits) >= MAX_LIMITS or (
        not center.is_general and len(center.resource_access) >= MAX_RESOURCE_ACCESS
    ):
        checks.append(_block("noRoom", f"{center.name} already has as many models as it can."))
    if proposal.rule.mode == "hold":
        checks.append(_hold("ruleHolds", f"The rule {proposal.rule.name} asks first."))
    elif any(item.class_key == class_key and item.most == "hold" for item in bounds.classes):
        checks.append(_hold("classHeld", f"The bounds hold every {class_key} model for approval."))
    if not settings.automation_enabled:
        checks.append(_hold("automationOff", "Adding without asking is off."))
    elif not always_running:
        checks.append(
            _hold("notAlwaysRunning", "The API isn't set up to be always running.")
        )
    if model.production is None:
        checks.append(
            _hold("environmentUnknown", "Its gateway has no environment, so it may be production.")
        )
    elif model.production and not bounds.production_allowed:
        checks.append(_hold("production", "Its gateway is in production."))
    if recent_adds >= bounds.max_adds:
        checks.append(
            _hold("enoughAdded", f"The bounds allow {bounds.max_adds} adds in 30 days.")
        )
    results = {item.result for item in checks}
    return AdoptionDecision(
        outcome=(
            AdoptionOutcome.BLOCKED
            if "block" in results
            else AdoptionOutcome.HOLD
            if results
            else AdoptionOutcome.ADD
        ),
        checks=checks,
    )


# -- a held or blocked add -----------------------------------------------------------------------


def with_history(
    adoption: Adoption, at: datetime, actor: str, action: str, note: str | None = None
) -> Adoption:
    entry = AdoptionHistoryEntry(at=at, actor=actor, action=action, note=note)
    return adoption.model_copy(
        update={
            "history": [*adoption.history, entry][-MAX_ADOPTION_HISTORY:],
            "updated_at": at,
        }
    )


def rule_since(
    policy: AdoptionPolicy | None, center: CostCenter, model: ModelFacts, rule: AdoptionRule
) -> list[AdoptionCheck]:
    """What the cost center's rules say now, if that isn't the rule the add was made from.

    It never blocks a person. The add is the rule as it was, and they have to see that it changed.
    """

    if policy is None or not policy.enabled:
        return [
            _hold(
                "ruleOff",
                f"{center.name}'s rules were turned off or removed after this was proposed.",
            )
        ]
    now = propose(policy.rules, center, model)
    if isinstance(now, Proposal) and now.rule == rule:
        return []
    return [
        _hold(
            "ruleChanged",
            f"{center.name}'s rules were changed after this was proposed, and now say something "
            f"else about this model. This add still uses the rule {rule.name} as it was.",
        )
    ]


def with_model_added(center: CostCenter, adoption: Adoption, at: datetime) -> CostCenter:
    """The cost center with this add's access and limits, and everything it has now."""

    proposal = Proposal(adoption.rule, adoption.access, adoption.person, adoption.pool)
    limit = proposal.limit(adoption.resource)
    if limit is None:
        raise ValueError("An add always sets a limit")
    changes: dict[str, object] = {"limits": [*center.limits, limit], "updated_at": at}
    if adoption.access is not None:
        changes["resource_access"] = [
            *center.resource_access,
            CostCenterResourceAccess(
                resource=adoption.resource, mode=CostCenterResourceAccessMode(adoption.access)
            ),
        ]
    return center.model_copy(update=changes)


def with_decision(
    adoption: Adoption, model: ModelFacts, decision: AdoptionDecision, bounds_revision: int
) -> Adoption:
    """The add as this decision leaves it. Nothing is added without asking yet, so it's held."""

    updated = adoption.model_copy(
        update={
            # Empty if someone took its class away.
            "class_key": model.class_key or "",
            "input_price": model.input_price,
            "output_price": model.output_price,
            "bounds_revision": bounds_revision,
            "checks": decision.checks,
            "status": (
                AdoptionStatus.BLOCKED
                if decision.outcome == AdoptionOutcome.BLOCKED
                else AdoptionStatus.HELD
            ),
        }
    )
    return updated.model_copy(update={"digest": adoption_digest(updated)})
