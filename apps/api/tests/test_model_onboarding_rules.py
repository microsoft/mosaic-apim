"""The onboarding rules by themselves: matching, sizing, naming, and when a policy may act."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from mosaic_api.model_deployments import DeploymentCapacity, DeploymentModelRef, DeploymentQuota
from mosaic_api.model_onboarding import (
    CapacityChoice,
    CatalogEvent,
    OnboardingPolicyInput,
    PlanPrice,
    PlanResolution,
)
from mosaic_api.services.onboarding_resolution import automatic_checks
from mosaic_api.services.onboarding_rules import (
    choose_capacity,
    deployment_name,
    earliest_start,
    next_opening,
    not_covered,
)
from pydantic import ValidationError

NOW = datetime(2026, 12, 22, 15, tzinfo=UTC)
OFFICE = {
    "timeZone": "America/New_York",
    "windows": [{"daysOfWeek": [0, 1, 2, 3, 4], "startTime": "09:00", "endTime": "17:00"}],
}


def model(**changes: Any) -> DeploymentModelRef:
    return DeploymentModelRef.model_validate(
        {"modelFormat": "OpenAI", "modelName": "gpt-4.1", "modelVersion": "2025-04-14", **changes}
    )


def event(**changes: Any) -> CatalogEvent:
    return CatalogEvent.model_validate(
        {
            "id": "event",
            "tenant_id": "tenant",
            "kind": "newModel",
            "endpoint_id": "endpoint",
            "endpoint_name": "Contoso",
            "provider": "azureOpenAi",
            "location": "eastus2",
            "model": model(),
            "lifecycle_status": "GenerallyAvailable",
            "capabilities": ["chatCompletion"],
            "sku_names": ["GlobalStandard"],
            "proposal_id": "proposal",
            "run_id": "run",
            "detected_at": NOW,
            "detected_by": "schedule",
            **changes,
        }
    )


def policy(**changes: Any) -> OnboardingPolicyInput:
    return OnboardingPolicyInput.model_validate(
        {
            "name": "Policy",
            "endpointIds": ["endpoint"],
            "deployment": {"skuPreference": ["GlobalStandard"]},
            **changes,
        }
    )


@pytest.mark.parametrize(
    ("match", "changes", "covered"),
    [
        ({}, {}, True),
        ({}, {"endpoint_id": "other"}, False),
        ({}, {"kind": "newDeploymentType"}, False),
        ({"events": ["newDeploymentType"]}, {"kind": "newDeploymentType"}, True),
        ({"providers": ["azureAiFoundry"]}, {}, False),
        ({"publishers": ["open ai"]}, {}, True),
        ({"publishers": ["Meta"]}, {}, False),
        ({"publishers": ["Mistral AI"]}, {"model": model(modelPublisher="mistralai")}, True),
        ({"namePatterns": ["GPT-4*"]}, {}, True),
        ({"namePatterns": ["gpt-4"]}, {}, False),
        ({"capabilities": ["chatCompletion"]}, {}, True),
        ({"capabilities": ["chatCompletion", "embeddings"]}, {}, False),
        ({"regions": ["East US 2"]}, {}, True),
        ({"regions": ["westus3"]}, {}, False),
        ({}, {"lifecycle_status": "Preview"}, False),
        ({"includePreview": True}, {"lifecycle_status": "Preview"}, True),
        ({}, {"lifecycle_status": None}, False),
        ({"includePreview": True}, {"lifecycle_status": "Deprecated"}, False),
        ({"includePreview": True}, {"lifecycle_status": "Deprecating"}, False),
    ],
)
def test_matching(match: dict[str, Any], changes: dict[str, Any], covered: bool) -> None:
    assert (not_covered(policy(match=match), event(**changes)) == []) is covered


@pytest.mark.parametrize(
    ("bounds", "available", "choice", "expected"),
    [
        ({}, 100, {}, 100),
        ({}, 100, {"ceiling": 40}, 40),
        ({"maximum": 60}, 100, {}, 60),
        ({"minimum": 15, "step": 5}, 28, {}, 25),
        ({"minimum": 50}, 28, {}, None),
        ({"allowed_values": [10, 20, 50]}, 45, {}, 20),
        ({}, 0, {}, None),
        ({}, 0.5, {}, None),
        ({}, 100, {"strategy": "fixed", "fixed": 30}, 30),
        ({}, 20, {"strategy": "fixed", "fixed": 30}, None),
        ({"minimum": 0, "step": 25}, 100, {"strategy": "fixed", "fixed": 30}, None),
        ({"maximum": 20}, 100, {"strategy": "fixed", "fixed": 30}, None),
    ],
)
def test_capacity_never_exceeds_free_quota_or_the_providers_sizes(
    bounds: dict[str, Any], available: float, choice: dict[str, Any], expected: int | None
) -> None:
    quota = DeploymentQuota(usage_name="q", current_value=0, limit=100, available=available)
    chosen, reason = choose_capacity(
        DeploymentCapacity(**bounds), quota, CapacityChoice.model_validate(choice)
    )
    assert chosen == expected
    assert bool(reason) is (expected is None)


def test_unknown_or_blocked_quota_is_never_used() -> None:
    choice = CapacityChoice()
    assert choose_capacity(DeploymentCapacity(), None, choice)[0] is None
    blocked = DeploymentQuota(
        usage_name="q", current_value=0, limit=9, available=9, blocked=True
    )
    assert choose_capacity(DeploymentCapacity(), blocked, choice)[0] is None


def test_names_are_valid_and_versions_never_share_one() -> None:
    template = "{model}-{version}"
    assert deployment_name(template, model(), "GlobalStandard") == "gpt-4.1-2025-04-14"
    assert deployment_name("{sku}-" + template, model(), "GlobalStandard").startswith("Global")
    odd = model(modelName="Org/Name with spaces")
    assert deployment_name(template, odd, "x") == "Org-Name-with-spaces-2025-04-14"
    long = [
        deployment_name(template, model(modelName="m" * 90, modelVersion=version), "x")
        for version in ("2025-04-14", "2025-05-01")
    ]
    assert len(set(long)) == 2 and all(len(item) <= 64 for item in long)


@pytest.mark.parametrize(
    "changes",
    [
        {"endpointIds": []},
        {"deployment": {"skuPreference": []}},
        {"deployment": {"skuPreference": ["Standard", "standard"]}},
        {"deployment": {"skuPreference": ["Standard"], "nameTemplate": "{model}"}},
        {"deployment": {"skuPreference": ["Standard"], "nameTemplate": "{model}-{version}-{x}"}},
        {"deployment": {"skuPreference": ["Standard"], "capacity": {"strategy": "fixed"}}},
        {"exposure": {"kind": "publication"}},
        {"exposure": {"kind": "none", "pool": {"poolId": "pool"}}},
        {
            "exposure": {
                "kind": "publication",
                "publication": {"gatewayId": "g", "tokensPerMinute": None},
            }
        },
        {
            "exposure": {
                "kind": "publication",
                "publication": {"gatewayId": "g", "keysEnabled": False, "entraEnabled": False},
            }
        },
        {
            "deployment": {"skuPreference": ["GlobalBatch"]},
            "exposure": {"kind": "pool", "pool": {"poolId": "pool"}},
        },
    ],
)
def test_policies_that_make_no_sense_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        policy(**changes)


def test_defaults_ask_first_and_expose_nothing() -> None:
    plain = policy()
    assert plain.enabled is False
    assert plain.mode == "stageForApproval"
    assert plain.exposure.kind == "none"
    assert plain.deployment.version_upgrade_option == "NoAutoUpgrade"
    assert plain.guardrails.production_opt_in is False


def test_waits_for_age_then_the_next_open_hours() -> None:
    automatic = policy(guardrails={"minimumAgeHours": 24, "schedule": OFFICE})
    # Found Tuesday 10:00 in New York, so Wednesday 10:00 is the earliest, inside hours.
    assert earliest_start(automatic, event(), NOW) == NOW + timedelta(hours=24)
    # Found Thursday 18:00, so Friday 18:00 is after hours and it waits for Monday 09:00.
    late = datetime(2026, 12, 24, 23, tzinfo=UTC)
    found = event(detected_at=late)
    assert earliest_start(automatic, found, late) == datetime(2026, 12, 28, 14, tzinfo=UTC)
    # Never in the past.
    assert earliest_start(policy(guardrails={"minimumAgeHours": 0}), event(), late) == late


def test_opening_across_the_spring_clock_change() -> None:
    schedule = policy(guardrails={"schedule": OFFICE}).guardrails.schedule
    assert schedule is not None
    # 13 March 2027 is a Saturday and clocks change on Sunday, so 09:00 Monday is 13:00 UTC.
    assert next_opening(schedule, datetime(2027, 3, 13, 12, tzinfo=UTC)) == datetime(
        2027, 3, 15, 13, tzinfo=UTC
    )


def resolution(sku: str = "GlobalStandard", **price: Any) -> PlanResolution:
    return PlanResolution.model_validate(
        {
            "resolved_at": NOW,
            "digest": "0" * 64,
            "endpoint_name": "Contoso",
            "environment": "development",
            "environment_name": "Development",
            "production": False,
            "configuration": {
                "deploymentName": "new",
                "model": model(),
                "skuName": sku,
                "capacity": 10,
            },
            "price": PlanPrice(**price),
        }
    )


@pytest.mark.parametrize(
    ("guardrails", "sku", "price", "expected"),
    [
        ({}, "GlobalStandard", {"input_per_million": 2, "output_per_million": 8}, []),
        ({"maxInputPrice": 2}, "GlobalStandard", {"input_per_million": 2}, []),
        ({"maxInputPrice": 1.99}, "GlobalStandard", {"input_per_million": 2}, ["inputPrice"]),
        ({"maxOutputPrice": 5}, "GlobalStandard", {"input_per_million": 2}, ["outputPrice"]),
        ({}, "GlobalStandard", {"reason": "No price."}, ["noPrice"]),
        ({}, "ProvisionedManaged", {"monthly_cost": 1}, ["provisionedNeedsLimit"]),
        ({"maxMonthlyCost": 100}, "ProvisionedManaged", {"monthly_cost": 99}, []),
        ({"maxMonthlyCost": 100}, "ProvisionedManaged", {"monthly_cost": 101}, ["monthlyCost"]),
        ({"maxMonthlyCost": 100}, "ProvisionedManaged", {}, ["monthlyCost"]),
        # A provisioned type MOSAIC doesn't know by name is still reserved capacity.
        ({}, "NewProvisionedThing", {"monthly_cost": 1}, ["provisionedNeedsLimit"]),
    ],
)
def test_cost_limits_fail_closed(
    guardrails: dict[str, Any], sku: str, price: dict[str, Any], expected: list[str]
) -> None:
    found = automatic_checks(
        policy(guardrails=guardrails), resolution(sku, **price), recent_deployments=0
    )
    assert [item.code for item in found] == expected


def test_environment_and_count_limits() -> None:
    priced = resolution(input_per_million=1)

    def codes(value: PlanResolution, **limits: Any) -> list[str]:
        found = automatic_checks(policy(guardrails=limits), value, recent_deployments=0)
        return [item.code for item in found]

    production = priced.model_copy(update={"production": True})
    assert codes(production) == ["productionNotAllowed"]
    assert codes(production, productionOptIn=True) == []
    unclassified = priced.model_copy(update={"production": None})
    assert codes(unclassified, productionOptIn=True) == ["environmentUnclassified"]
    assert [
        item.code for item in automatic_checks(policy(), priced, recent_deployments=3)
    ] == ["automaticLimit"]
