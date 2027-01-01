"""Cost centers' rules for new models, for administrators. See ADR 0058.

Rules can be saved and previewed. Nothing runs them yet, so no add waits for anyone.
"""

from typing import Annotated, cast

from fastapi import APIRouter, Query, Request, Response

from mosaic_api.api import Admin, _actor
from mosaic_api.model_adoption import (
    Adoption,
    AdoptionDismissal,
    AdoptionPolicyPreviewRequest,
    AdoptionPolicySave,
    AdoptionPolicyView,
    AdoptionPreview,
    AdoptionSettings,
    AdoptionSettingsUpdate,
    AdoptionStatus,
)
from mosaic_api.services.adoption_review import AdoptionReviewService
from mosaic_api.services.model_adoption import ModelAdoptionService

model_adoption_router = APIRouter(prefix="/api/v1/model-adoption", tags=["admin"])


def _service(request: Request) -> ModelAdoptionService:
    return cast(ModelAdoptionService, request.app.state.model_adoption_service)


def _review(request: Request) -> AdoptionReviewService:
    return cast(AdoptionReviewService, request.app.state.adoption_review_service)


@model_adoption_router.get("/settings")
async def get_adoption_settings(request: Request, auth: Admin) -> AdoptionSettings:
    return await _service(request).settings(_actor(auth))


@model_adoption_router.put("/settings")
async def update_adoption_settings(
    request: Request, auth: Admin, payload: AdoptionSettingsUpdate
) -> AdoptionSettings:
    """Replace what any rule may do. The switches can't be turned on yet."""

    return await _service(request).update_settings(_actor(auth), payload)


@model_adoption_router.get("/policies")
async def list_adoption_policies(request: Request, auth: Admin) -> list[AdoptionPolicyView]:
    return await _service(request).list_policies(_actor(auth))


@model_adoption_router.get("/policies/{cost_center_id}")
async def get_adoption_policy(
    request: Request, auth: Admin, cost_center_id: str
) -> AdoptionPolicyView:
    return await _service(request).get_policy(_actor(auth), cost_center_id)


@model_adoption_router.put("/policies/{cost_center_id}")
async def save_adoption_policy(
    request: Request, auth: Admin, cost_center_id: str, payload: AdoptionPolicySave
) -> AdoptionPolicyView:
    """Replace one cost center's rules. Nothing runs them yet, even when they're on."""

    return await _service(request).save_policy(_actor(auth), cost_center_id, payload)


@model_adoption_router.delete("/policies/{cost_center_id}", status_code=204)
async def delete_adoption_policy(
    request: Request,
    auth: Admin,
    cost_center_id: str,
    expected_version: str = Query(min_length=1, max_length=256),
) -> Response:
    await _service(request).delete_policy(_actor(auth), cost_center_id, expected_version)
    return Response(status_code=204)


@model_adoption_router.post("/policies/{cost_center_id}/preview")
async def preview_adoption_policy(
    request: Request, auth: Admin, cost_center_id: str, payload: AdoptionPolicyPreviewRequest
) -> AdoptionPreview:
    """What these rules would do with each published model now. Reads only."""

    return await _service(request).preview(_actor(auth), cost_center_id, payload)


@model_adoption_router.get("/adoptions")
async def list_adoptions(
    request: Request,
    auth: Admin,
    status: Annotated[list[AdoptionStatus] | None, Query()] = None,
    cost_center_id: Annotated[str | None, Query(alias="costCenterId", max_length=128)] = None,
    skip: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> list[Adoption]:
    """New models that rules matched, the newest first and 500 at most.

    Without a ``status``, those that are held or blocked. ``skip`` goes past the newest ones.
    """

    return await _review(request).list_adoptions(
        _actor(auth), statuses=status or (), cost_center_id=cost_center_id, skip=skip
    )


@model_adoption_router.get("/adoptions/{adoption_id}")
async def get_adoption(request: Request, auth: Admin, adoption_id: str) -> Adoption:
    return await _review(request).get(_actor(auth), adoption_id)


@model_adoption_router.post("/adoptions/{adoption_id}/check")
async def check_adoption(request: Request, auth: Admin, adoption_id: str) -> Adoption:
    """Decide again with today's facts and bounds. No cost center changes."""

    return await _review(request).check(_actor(auth), adoption_id)


@model_adoption_router.post("/adoptions/{adoption_id}/dismiss")
async def dismiss_adoption(
    request: Request, auth: Admin, adoption_id: str, payload: AdoptionDismissal
) -> Adoption:
    """Decide against a held or blocked add. No cost center changes."""

    return await _review(request).dismiss(_actor(auth), adoption_id, payload)
