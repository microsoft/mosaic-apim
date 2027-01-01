"""Model classes, for administrators. See ADR 0058."""

from typing import cast

from fastapi import APIRouter, Request

from mosaic_api.api import Admin, _actor
from mosaic_api.model_classes import ModelClassSettingsUpdate, ModelClassSettingsView
from mosaic_api.services.model_classes import ModelClassService

model_classes_router = APIRouter(prefix="/api/v1", tags=["admin"])


def _classes(request: Request) -> ModelClassService:
    return cast(ModelClassService, request.app.state.model_class_service)


@model_classes_router.get("/model-classes", response_model=ModelClassSettingsView)
async def get_model_classes(request: Request, auth: Admin) -> ModelClassSettingsView:
    """Every class, and the models that have one. Cost centers' rules go by class."""

    return await _classes(request).get(_actor(auth))


@model_classes_router.put("/model-classes", response_model=ModelClassSettingsView)
async def update_model_classes(
    request: Request, auth: Admin, payload: ModelClassSettingsUpdate
) -> ModelClassSettingsView:
    """Replace every class and every model's class. Changes no access anyone has, and no gateway."""

    return await _classes(request).save(_actor(auth), payload)
