"""Cost centers' rules for new models, for administrators. See ADR 0058.

Rules can be saved and previewed. Nothing runs them yet.
"""

from typing import cast

from fastapi import APIRouter, Query, Request, Response

from mosaic_api.api import Admin, _actor
from mosaic_api.model_adoption import (
    AdoptionPolicyPreviewRequest,
    AdoptionPolicySave,
    AdoptionPolicyView,
    AdoptionPreview,
    AdoptionSettings,
    AdoptionSettingsUpdate,
)
from mosaic_api.services.model_adoption import ModelAdoptionService

model_adoption_router = APIRouter(prefix="/api/v1/model-adoption", tags=["admin"])


def _service(request: Request) -> ModelAdoptionService:
    return cast(ModelAdoptionService, request.app.state.model_adoption_service)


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
