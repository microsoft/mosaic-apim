"""Seed the demo estate's new models, onboarding policies, and plans.

The real onboarding service finds the models and prepares the plans, against the fictional Azure
accounts. One plan is recorded as already finished instead of being run, because deploying and
publishing another model would change the figures on every other page the gallery shows.
"""

import copy
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from mosaic_api.domain import ModelEndpointUpdate, utc_now
from mosaic_api.model_onboarding import (
    ONBOARDING_SYSTEM_ACTOR,
    CatalogEvent,
    OnboardingPlan,
    OnboardingPolicy,
    OnboardingPolicySave,
    OnboardingSettingsUpdate,
    PlanHistoryEntry,
    PlanStatus,
    PlanStep,
)
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_advisor import ModelAdvisorService
from mosaic_api.services.model_onboarding import (
    ModelOnboardingService,
    _plan_id,
    _snapshot,
    build_model_onboarding,
)

from scripts.screenshots.demo_fakes import CHAT, _available

SYSTEM_NAME = ONBOARDING_SYSTEM_ACTOR
FINISHED_MODEL = "Llama-3.3-70B-Instruct"
UNPRICED_MODEL = "Phi-4-mini-instruct"

NEW_MODEL_SUMMARY = {
    "summary": (
        "gpt-4.1 is a chat model from OpenAI. It is generally available and new to this "
        "endpoint, which already runs gpt-4o."
    ),
    "points": [
        {
            "explanation": "It does chat, like the gpt-4o it would run beside.",
            "evidenceIds": ["capabilities", "alreadyDeployed"],
        },
        {
            "explanation": "Input costs $2.00 and output $8.00 per million tokens.",
            "evidenceIds": ["price"],
        },
    ],
    "missingInformation": ["How its answers compare with gpt-4o for your own prompts"],
}


class DemoClock:
    """A weekday morning in New York while seeding, and the real time afterwards."""

    def __init__(self) -> None:
        moment = utc_now().astimezone(UTC).replace(hour=15, minute=0, second=0, microsecond=0)
        moment -= timedelta(days=1)
        while moment.weekday() > 4:
            moment -= timedelta(days=1)
        self.moment: datetime | None = moment

    def __call__(self) -> datetime:
        return self.moment or utc_now()


class DemoAssistant:
    """The fictional governed model's answer about a new model."""

    async def readiness(self, _actor: Actor) -> Any:
        return type("Readiness", (), {"ready": False, "configured": False, "blockers": []})()

    async def offerings(self, _actor: Actor) -> list[Any]:
        return []

    async def advise(self, _actor: Actor, _contract: Any, _evidence: Any) -> tuple[str, Any]:
        settings = type("Settings", (), {"resource": None, "revision": 1})()
        return json.dumps(NEW_MODEL_SUMMARY), settings


def install_onboarding(app: FastAPI, clock: DemoClock) -> ModelOnboardingService:
    """Onboarding as ``create_app`` builds it, over the demo's own services."""

    state = app.state
    service = build_model_onboarding(
        state.model_onboarding_repository,
        tenant_id=state.settings.tenant_id,
        lifecycle=state.model_lifecycle_service,
        endpoints=state.model_endpoint_repository,
        gateways=state.gateway_repository,
        environments=state.environment_repository,
        executors=(state.model_deployment_service,),
        pricing=state.pricing_service,
        publishing=state.publishing_service,
        pools=state.model_pool_service,
        hosting_verified=True,
        clock=clock,
    )
    state.model_onboarding_service = service
    state.model_advisor_service = ModelAdvisorService(
        state.model_onboarding_repository,
        endpoints=state.model_endpoint_repository,
        assistant=state.approval_ai_service,
    )
    return service


def _policy(name: str, **changes: Any) -> OnboardingPolicySave:
    return OnboardingPolicySave.model_validate(
        {
            "name": name,
            "enabled": True,
            "enableConfirmed": True,
            **changes,
        }
    )


async def _read_foundry(app: FastAPI, endpoint_id: str, foundry: Any) -> None:
    """Two reads of the fictional Foundry account, with two models new in the second."""

    lifecycle = app.state.model_lifecycle_service
    actor = Actor(SYSTEM_NAME, app.state.settings.tenant_id)
    foundry.models = [
        *foundry.models,
        _available(UNPRICED_MODEL, "1", CHAT, model_format="Microsoft", kind="AIServices"),
    ]
    later = foundry.models
    foundry.models = [
        copy.deepcopy(item)
        for item in later
        if item["model"]["name"] not in {FINISHED_MODEL, UNPRICED_MODEL}
    ]
    await lifecycle.discover(actor, endpoint_id, uuid4())
    foundry.models = later
    await lifecycle.discover(actor, endpoint_id, uuid4())


def _finished(
    event: CatalogEvent, policy: OnboardingPolicy, resolution: Any, at: datetime
) -> OnboardingPlan:
    name = resolution.configuration.deployment_name
    gateway = resolution.exposure.gateway_name

    def entry(minutes: int, action: str, note: str | None = None) -> PlanHistoryEntry:
        return PlanHistoryEntry(
            at=at + timedelta(minutes=minutes), actor=SYSTEM_NAME, action=action, note=note
        )

    return OnboardingPlan(
        id=_plan_id(event),
        tenant_id=event.tenant_id,
        event_id=event.id,
        endpoint_id=event.endpoint_id,
        model=event.model,
        policy_id=policy.id,
        policy_revision=policy.revision,
        policy=_snapshot(policy),
        status=PlanStatus.APPLIED,
        resolution=resolution,
        steps=[
            PlanStep(kind="deploy", status="succeeded", message=f"Deployed as {name}."),
            PlanStep(kind="publish", status="succeeded", message=f"Published on {gateway}."),
        ],
        automatic=True,
        decided_by=SYSTEM_NAME,
        decided_at=at,
        completed_at=at + timedelta(minutes=4),
        created_at=event.detected_at,
        history=[
            PlanHistoryEntry(at=event.detected_at, actor=SYSTEM_NAME, action="prepared"),
            entry(0, "started"),
            entry(2, "deploySucceeded", f"Deployed as {name}."),
            entry(4, "publishSucceeded", f"Published on {gateway}."),
            entry(4, "applied"),
        ],
    )


async def seed_model_onboarding(
    app: FastAPI,
    *,
    admin: str,
    gateway_id: str,
    aoai_endpoint_id: str,
    foundry_endpoint_id: str,
    foundry_account: Any,
) -> None:
    state = app.state
    actor = Actor(admin, state.settings.tenant_id)
    repository = state.model_onboarding_repository
    clock = DemoClock()
    service = install_onboarding(app, clock)
    now = clock()
    for endpoint_id in (aoai_endpoint_id, foundry_endpoint_id):
        await state.model_endpoint_service.update(
            actor, endpoint_id, ModelEndpointUpdate(management_mode="manage")
        )
    await _read_foundry(app, foundry_endpoint_id, foundry_account)
    await service.run_once()

    # The reads above happened just now. Date what they found as a daily check would have.
    for event in await repository.list_events(actor.tenant_id):
        days = 0 if event.endpoint_id == aoai_endpoint_id else 2
        repository.records[(actor.tenant_id, event.id)] = event.model_copy(
            update={
                "detected_at": now - timedelta(days=days, hours=4),
                "detected_by": "schedule",
            }
        )

    publish = {"kind": "publication", "publication": {"gatewayId": gateway_id}}
    await service.save_policy(
        actor,
        _policy(
            "GPT-4 family",
            match={"publishers": ["OpenAI"], "namePatterns": ["gpt-4*"]},
            endpointIds=[aoai_endpoint_id],
            deployment={"skuPreference": ["GlobalStandard"], "capacity": {"ceiling": 150}},
            exposure=publish,
        ),
    )
    automatic = await service.save_policy(
        actor,
        _policy(
            "Foundry open models",
            mode="autoApply",
            match={"publishers": ["Microsoft", "Meta"], "capabilities": ["chatCompletion"]},
            endpointIds=[foundry_endpoint_id],
            deployment={"skuPreference": ["GlobalStandard"], "capacity": {"ceiling": 50}},
            exposure=publish,
            guardrails={
                "productionOptIn": True,
                "schedule": {
                    "timeZone": "America/New_York",
                    "windows": [
                        {"daysOfWeek": [0, 1, 2, 3, 4], "startTime": "09:00", "endTime": "17:00"}
                    ],
                },
                "maxInputPrice": 1.0,
            },
        ),
    )
    await service.update_settings(
        actor,
        OnboardingSettingsUpdate(expected_revision=0, watch_enabled=True, automation_enabled=True),
    )
    events = {
        item.model.model_name: item for item in await repository.list_events(actor.tenant_id)
    }
    resolution = await service._resolver.resolve(
        Actor(SYSTEM_NAME, actor.tenant_id), automatic, events[FINISHED_MODEL]
    )
    await repository.save(
        [_finished(events[FINISHED_MODEL], automatic, resolution, now - timedelta(days=1))], []
    )
    # Watching is on in the settings, but these reads are as fresh as the demo needs.
    await service._advance_plans(await service.settings(actor.tenant_id))

    views = {item.event.model.model_name: item for item in await service.list_events(actor)}
    expected = {
        "gpt-4.1": "staged",
        "o4-mini": "reported",
        FINISHED_MODEL: "applied",
        UNPRICED_MODEL: "staged",
    }
    found = {name: view.outcome for name, view in views.items() if name in expected}
    if found != expected:
        raise RuntimeError(f"The fictional onboarding plans are {found}, not {expected}")
    advisor = ModelAdvisorService(
        repository,
        endpoints=state.model_endpoint_repository,
        assistant=DemoAssistant(),  # type: ignore[arg-type]
        clock=clock,
    )
    await advisor.summarise(actor, views["gpt-4.1"])
    clock.moment = None
