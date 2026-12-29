"""What a cost center's rule does with a new model, one condition at a time. ADR 0058."""

from dataclasses import replace
from typing import Any

import pytest
from mosaic_api.cost_center_directory import EntraGroupBinding
from mosaic_api.cost_centers import (
    MAX_LIMITS,
    CostCenter,
    CostCenterLimit,
    CostCenterResourceAccess,
    general_cost_center,
)
from mosaic_api.domain import EntitlementResource, ModelProvider, utc_now
from mosaic_api.model_adoption import (
    AdoptionBounds,
    AdoptionDecision,
    AdoptionRule,
    AdoptionSettings,
    CenterBounds,
)
from mosaic_api.services.adoption_rules import (
    ModelFacts,
    decide,
    effective_bounds,
    looser_bounds,
    propose,
)

TENANT = "22222222-2222-2222-2222-222222222222"
MODEL = EntitlementResource(kind="modelApi", id="new")
OTHER = EntitlementResource(kind="modelApi", id="usual")
LIMITS = {
    "kind": "explicit",
    "person": {"tokens_per_minute": 1000, "token_quota": 1000, "token_quota_period": "Daily"},
    "pool": {"monthly_tokens": 1_000_000},
}
# Everything a rule needs to add a small model without asking.
BOUNDS = AdoptionBounds.model_validate({"classes": [{"class_key": "small", "most": "add"}]})
FACTS = ModelFacts(
    resource=MODEL,
    name="gpt-5-mini",
    provider=ModelProvider.AZURE_OPENAI,
    class_key="small",
    published=True,
    production=False,
    input_price=1.0,
    output_price=4.0,
)
ON = AdoptionSettings(id="s", tenant_id=TENANT, enabled=True, automation_enabled=True)


def center(**values: Any) -> CostCenter:
    return CostCenter(
        id="center",
        tenant_id=TENANT,
        name="Research",
        code="RES",
        entra_binding=EntraGroupBinding(
            directory_tenant_id=TENANT,
            group_object_id="11111111-1111-1111-1111-111111111111",
            provenance="attached",
            verification_state="verified",
            verified_at=utc_now(),
        ),
        **values,
    )


def rule(**values: Any) -> AdoptionRule:
    return AdoptionRule.model_validate(
        {
            "name": "Small ones",
            "classes": ["small"],
            "mode": "add",
            "access": "requestOnly",
            "limits": LIMITS,
            **values,
        }
    )


def outcome(
    *,
    rules: list[AdoptionRule] | None = None,
    model: ModelFacts = FACTS,
    into: CostCenter | None = None,
    settings: AdoptionSettings = ON,
    bounds: AdoptionBounds = BOUNDS,
    **facts: Any,
) -> AdoptionDecision:
    target = into or center()
    using = [rule()] if rules is None else rules
    return decide(
        settings,
        bounds=bounds,
        center=target,
        model=model,
        proposal=propose(using, target, model),
        **{
            "rules_enabled": True,
            "has_budget": True,
            "recent_adds": 0,
            "always_running": True,
            **facts,
        },
    )


def bounded(**values: Any) -> AdoptionBounds:
    return BOUNDS.model_copy(update=values)


def test_a_small_model_is_added_when_nothing_stands_in_the_way() -> None:
    assert outcome() == AdoptionDecision(outcome="add")


def test_a_model_with_no_output_is_added_once_someone_prices_its_output_at_zero() -> None:
    embedding = replace(FACTS, name="text-embedding-3-large", output_price=None)
    assert outcome(model=embedding).outcome == "hold"
    assert outcome(model=replace(embedding, output_price=0.0)).outcome == "add"


def test_the_defaults_let_a_rule_do_nothing() -> None:
    settings = AdoptionSettings(id="s", tenant_id=TENANT)
    assert not (settings.enabled or settings.automation_enabled or settings.contacts_may_write)
    assert settings.started_at is None and settings.bounds.classes == []
    assert not (
        settings.bounds.automatic_access_allowed or settings.bounds.production_allowed
    )
    assert outcome(settings=settings, bounds=settings.bounds).outcome == "nothing"
    # Even with both switches on, a class nobody listed is blocked.
    decision = outcome(bounds=settings.bounds)
    assert decision.outcome == "blocked"
    assert [item.code for item in decision.checks] == ["classNotAllowed"]


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        ({"settings": ON.model_copy(update={"enabled": False})}, "is off, so nothing"),
        ({"rules_enabled": False}, "rules are off"),
        ({"rules": []}, "No rule covers"),
        ({"rules": [rule(classes=["frontier"])]}, "No rule covers"),
        ({"rules": [rule(providers=["anthropic"])]}, "No rule covers"),
        ({"model": replace(FACTS, class_key=None)}, "has no class"),
        ({"model": replace(FACTS, published=False)}, "doesn't publish it"),
        ({"model": replace(FACTS, government=True)}, "Azure Government"),
        (
            {"into": center(limits=[CostCenterLimit(resource=MODEL, pool={"monthly_calls": 1})])},
            "already has settings",
        ),
        # Not available is a choice someone made by hand, and a rule never undoes it.
        (
            {
                "into": center(
                    resource_access=[CostCenterResourceAccess(resource=MODEL, mode="notAvailable")]
                )
            },
            "already has settings",
        ),
    ],
)
def test_nothing_happens(values: dict[str, Any], reason: str) -> None:
    decision = outcome(**values)
    assert decision.outcome == "nothing" and reason in (decision.reason or "")
    assert decision.checks == []


@pytest.mark.parametrize(
    ("values", "code"),
    [
        ({"rules": [rule(mode="hold")]}, "ruleHolds"),
        (
            {"bounds": AdoptionBounds(classes=[{"class_key": "small", "most": "hold"}])},
            "classHeld",
        ),
        ({"settings": ON.model_copy(update={"automation_enabled": False})}, "automationOff"),
        ({"always_running": False}, "notAlwaysRunning"),
        # Either price missing is enough, whether or not a ceiling asks about it.
        ({"model": replace(FACTS, input_price=None)}, "priceUnknown"),
        ({"model": replace(FACTS, output_price=None)}, "priceUnknown"),
        ({"model": replace(FACTS, production=True)}, "production"),
        # Whether it's production can't be told, so a person decides even where production is fine.
        (
            {
                "model": replace(FACTS, production=None),
                "bounds": bounded(production_allowed=True),
            },
            "environmentUnknown",
        ),
        ({"recent_adds": 3}, "enoughAdded"),
        ({"bounds": bounded(max_adds=0)}, "enoughAdded"),
    ],
)
def test_a_person_decides(values: dict[str, Any], code: str) -> None:
    decision = outcome(**values)
    assert decision.outcome == "hold"
    assert [item.code for item in decision.checks] == [code]


@pytest.mark.parametrize(
    ("values", "code"),
    [
        ({"rules": [rule(access="automatic")]}, "automaticNotAllowed"),
        ({"rules": [rule(limits={**LIMITS, "pool": None})]}, "pooledQuotaMissing"),
        ({"rules": [rule(limits={"kind": "copy", "resource": OTHER})]}, "nothingToCopy"),
        ({"bounds": bounded(max_input_price=0.99)}, "priceTooHigh"),
        ({"bounds": bounded(max_output_price=3.99)}, "priceTooHigh"),
        # A million tokens at the dearer price is $4.
        ({"bounds": bounded(max_monthly_cost=3.99)}, "costTooHigh"),
        (
            {
                "rules": [rule(limits={**LIMITS, "pool": {"monthly_calls": 5}})],
                "bounds": bounded(max_monthly_cost=100),
            },
            "costUnlimited",
        ),
        ({"has_budget": False}, "budgetMissing"),
        ({"into": center().model_copy(update={"entra_binding": None})}, "groupNotReady"),
        ({"refused": ["The gateway can't do that."]}, "notPossible"),
        (
            {
                "into": center(
                    limits=[
                        CostCenterLimit(
                            resource={"kind": "modelApi", "id": f"m{index}"},
                            pool={"monthly_calls": 1},
                        )
                        for index in range(MAX_LIMITS)
                    ]
                )
            },
            "noRoom",
        ),
    ],
)
def test_nobody_can_approve_it_until_the_cause_is_fixed(values: dict[str, Any], code: str) -> None:
    decision = outcome(**values)
    assert decision.outcome == "blocked"
    assert code in [item.code for item in decision.checks if item.result == "block"]


@pytest.mark.parametrize(
    ("bound", "limits", "most"),
    [
        ("max_person_tokens_per_minute", {}, 1000),
        # 1,000 a day is up to 31,000 in a month.
        ("max_person_monthly_tokens", {}, 31_000),
        (
            "max_person_monthly_tokens",
            {"person": {"token_quota": 10, "token_quota_period": "Hourly"}},
            7440,
        ),
        (
            "max_person_monthly_calls",
            {"person": {"call_quota": 10, "call_quota_period": "Weekly"}},
            60,
        ),
        ("max_person_calls_per_minute", {"person": {"calls_per_minute": 9}}, 9),
        ("max_pooled_monthly_tokens", {}, 1_000_000),
        ("max_pooled_monthly_calls", {"pool": {"monthly_calls": 70}}, 70),
    ],
)
def test_a_limit_may_reach_its_ceiling_and_not_pass_it(
    bound: str, limits: dict[str, Any], most: int
) -> None:
    rules = [rule(limits={**LIMITS, **limits})]
    assert outcome(rules=rules, bounds=bounded(**{bound: most})).outcome == "add"
    decision = outcome(rules=rules, bounds=bounded(**{bound: most - 1}))
    assert [item.code for item in decision.checks] == ["limitTooHigh"]


def test_a_limit_that_has_a_ceiling_must_be_set() -> None:
    decision = outcome(bounds=bounded(max_person_calls_per_minute=100))
    assert decision.outcome == "blocked"
    assert [item.code for item in decision.checks] == ["limitMissing"]


def test_the_first_rule_that_matches_is_the_only_one_used() -> None:
    first = rule(name="Ask", mode="hold")
    proposal = propose([rule(name="Other", classes=["frontier"]), first, rule()], center(), FACTS)
    assert not isinstance(proposal, str) and proposal.rule == first
    # A later rule that would add it doesn't step in when the first one is blocked.
    blocked = outcome(rules=[rule(name="Automatic", access="automatic"), rule()])
    assert blocked.outcome == "blocked"


def test_a_copy_uses_the_other_models_limits_as_they_are_now() -> None:
    copying = [rule(limits={"kind": "copy", "resource": OTHER})]
    usual = CostCenterLimit(resource=OTHER, pool={"monthly_tokens": 500})
    proposal = propose(copying, center(limits=[usual]), FACTS)
    assert not isinstance(proposal, str)
    assert proposal.limit(MODEL) == usual.model_copy(update={"resource": MODEL})
    # They are checked against the bounds like any other.
    over = outcome(
        rules=copying,
        into=center(limits=[usual]),
        bounds=bounded(max_pooled_monthly_tokens=499),
    )
    assert [item.code for item in over.checks] == ["limitTooHigh"]


def test_general_needs_no_group_and_gets_limits_only() -> None:
    decision = outcome(rules=[rule(access=None)], into=general_cost_center(TENANT))
    assert decision.outcome == "add"


# -- a cost center's own bounds ------------------------------------------------------------------

TENANTS = AdoptionBounds.model_validate(
    {
        "classes": [{"class_key": "small", "most": "add"}, {"class_key": "big", "most": "hold"}],
        "max_pooled_monthly_tokens": 100,
        "max_adds": 3,
    }
)


@pytest.mark.parametrize(
    ("own", "looser"),
    [
        ({"max_pooled_monthly_tokens": 99, "max_adds": 0}, []),
        ({"max_input_price": 5}, []),
        ({"classes": [{"class_key": "small", "most": "hold"}]}, []),
        ({"classes": []}, []),
        ({"automatic_access_allowed": False, "budget_required": True}, []),
        ({"max_pooled_monthly_tokens": 101}, ["max_pooled_monthly_tokens"]),
        ({"max_adds": 4}, ["max_adds"]),
        ({"classes": [{"class_key": "big", "most": "add"}]}, ["classes"]),
        ({"classes": [{"class_key": "image", "most": "hold"}]}, ["classes"]),
        ({"automatic_access_allowed": True}, ["automatic_access_allowed"]),
        ({"production_allowed": True}, ["production_allowed"]),
        ({"pooled_quota_required": False}, ["pooled_quota_required"]),
        ({"budget_required": False}, ["budget_required"]),
    ],
)
def test_own_bounds_only_ever_tighten(own: dict[str, Any], looser: list[str]) -> None:
    mine = CenterBounds.model_validate({"cost_center_id": "center", **own})
    assert looser_bounds(TENANTS, mine) == looser
    effective = effective_bounds(TENANTS, mine)
    if looser == ["classes"]:
        # What was asked for beyond the tenant's bounds is left out or lowered.
        assert {(item.class_key, item.most) for item in effective.classes} <= {("big", "hold")}
    elif looser:
        assert effective == TENANTS
    else:
        for name in own:
            assert getattr(effective, name) == getattr(mine, name)


def test_every_bound_is_covered_by_the_rule_that_tightens() -> None:
    """A bound added later without one would let a cost center's own value be ignored, or win."""

    assert set(CenterBounds.model_fields) - {"cost_center_id"} == set(AdoptionBounds.model_fields)
    strictest = CenterBounds.model_validate(
        {
            "cost_center_id": "center",
            **{
                name: 1
                for name, field in CenterBounds.model_fields.items()
                if name.startswith("max_")
            },
            "classes": [],
            "automatic_access_allowed": False,
            "production_allowed": False,
            "pooled_quota_required": True,
            "budget_required": True,
        }
    )
    loosest = AdoptionBounds(
        classes=[{"class_key": "small", "most": "add"}],
        automatic_access_allowed=True,
        production_allowed=True,
        pooled_quota_required=False,
        budget_required=False,
        max_adds=100,
    )
    effective = effective_bounds(loosest, strictest)
    for name in AdoptionBounds.model_fields:
        assert getattr(effective, name) == getattr(strictest, name), name
