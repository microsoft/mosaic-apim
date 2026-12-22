"""Administrator-only model onboarding: the watcher, policies, found models, and their plans."""

from typing import cast

from fastapi import APIRouter, Query, Request, Response

from mosaic_api.api import Admin, _actor
from mosaic_api.model_onboarding import (
    CatalogEventView,
    ModelAdvisoryView,
    OnboardingChoices,
    OnboardingPolicy,
    OnboardingPolicyPreview,
    OnboardingPolicySave,
    OnboardingSettingsUpdate,
    OnboardingStatus,
    PlanDecision,
    PolicyPreview,
)
from mosaic_api.services.model_advisor import ModelAdvisorService
from mosaic_api.services.model_onboarding import ModelOnboardingService

model_onboarding_router = APIRouter(prefix="/api/v1/model-onboarding", tags=["admin"])


def _service(request: Request) -> ModelOnboardingService:
    return cast(ModelOnboardingService, request.app.state.model_onboarding_service)


def _advisor(request: Request) -> ModelAdvisorService:
    return cast(ModelAdvisorService, request.app.state.model_advisor_service)


@model_onboarding_router.get("/status")
async def onboarding_status(request: Request, auth: Admin) -> OnboardingStatus:
    return await _service(request).status(_actor(auth))


@model_onboarding_router.put("/settings")
async def update_onboarding_settings(
    request: Request, auth: Admin, payload: OnboardingSettingsUpdate
) -> OnboardingStatus:
    return await _service(request).update_settings(_actor(auth), payload)


@model_onboarding_router.get("/choices")
async def onboarding_choices(request: Request, auth: Admin) -> OnboardingChoices:
    return await _service(request).choices(_actor(auth))


@model_onboarding_router.get("/policies")
async def list_onboarding_policies(request: Request, auth: Admin) -> list[OnboardingPolicy]:
    return await _service(request).list_policies(_actor(auth))


@model_onboarding_router.post("/policies", status_code=201)
async def create_onboarding_policy(
    request: Request, auth: Admin, payload: OnboardingPolicySave
) -> OnboardingPolicy:
    return await _service(request).save_policy(_actor(auth), payload)


@model_onboarding_router.post("/policies/preview")
async def preview_onboarding_policy(
    request: Request, auth: Admin, payload: OnboardingPolicyPreview
) -> PolicyPreview:
    return await _service(request).preview(_actor(auth), payload, payload.policy_id)


@model_onboarding_router.put("/policies/{policy_id}")
async def update_onboarding_policy(
    request: Request, auth: Admin, policy_id: str, payload: OnboardingPolicySave
) -> OnboardingPolicy:
    return await _service(request).save_policy(_actor(auth), payload, policy_id)


@model_onboarding_router.delete("/policies/{policy_id}", status_code=204)
async def delete_onboarding_policy(
    request: Request, auth: Admin, policy_id: str, expected_revision: int = Query(ge=1)
) -> Response:
    await _service(request).delete_policy(_actor(auth), policy_id, expected_revision)
    return Response(status_code=204)


@model_onboarding_router.get("/events")
async def list_catalog_events(request: Request, auth: Admin) -> list[CatalogEventView]:
    return await _service(request).list_events(_actor(auth))


@model_onboarding_router.get("/events/{event_id}")
async def get_catalog_event(request: Request, auth: Admin, event_id: str) -> CatalogEventView:
    return await _service(request).get_event(_actor(auth), event_id)


@model_onboarding_router.post("/events/{event_id}/acknowledge")
async def acknowledge_catalog_event(
    request: Request, auth: Admin, event_id: str
) -> CatalogEventView:
    return await _service(request).acknowledge(_actor(auth), event_id)


@model_onboarding_router.post("/events/{event_id}/plan/approve")
async def approve_onboarding_plan(
    request: Request, auth: Admin, event_id: str, payload: PlanDecision
) -> CatalogEventView:
    return await _service(request).approve(_actor(auth), event_id, payload.expected_digest)


@model_onboarding_router.post("/events/{event_id}/plan/dismiss")
async def dismiss_onboarding_plan(
    request: Request, auth: Admin, event_id: str
) -> CatalogEventView:
    return await _service(request).dismiss(_actor(auth), event_id)


@model_onboarding_router.post("/events/{event_id}/plan/refresh")
async def refresh_onboarding_plan(
    request: Request, auth: Admin, event_id: str
) -> CatalogEventView:
    return await _service(request).refresh(_actor(auth), event_id)


@model_onboarding_router.post("/events/{event_id}/plan/continue")
async def continue_onboarding_plan(
    request: Request, auth: Admin, event_id: str
) -> CatalogEventView:
    return await _service(request).resume(_actor(auth), event_id)


@model_onboarding_router.get("/events/{event_id}/summary")
async def get_model_summary(request: Request, auth: Admin, event_id: str) -> ModelAdvisoryView:
    view = await _service(request).get_event(_actor(auth), event_id)
    return await _advisor(request).get(_actor(auth), view)


@model_onboarding_router.post("/events/{event_id}/summary")
async def write_model_summary(request: Request, auth: Admin, event_id: str) -> ModelAdvisoryView:
    view = await _service(request).get_event(_actor(auth), event_id)
    return await _advisor(request).summarise(_actor(auth), view)
