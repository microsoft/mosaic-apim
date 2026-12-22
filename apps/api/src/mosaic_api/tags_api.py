"""Tags on cost centers and models, for administrators. See ADR 0099."""

from typing import cast

from fastapi import APIRouter, Request

from mosaic_api.api import Admin, _actor
from mosaic_api.services.tags import TagService
from mosaic_api.tags import TagPreview, TagPreviewRequest, TagSettingsUpdate, TagSettingsView

tags_router = APIRouter(prefix="/api/v1", tags=["admin"])


def _tags(request: Request) -> TagService:
    return cast(TagService, request.app.state.tag_service)


@tags_router.get("/tags", response_model=TagSettingsView)
async def get_tags(request: Request, auth: Admin) -> TagSettingsView:
    """Every tag, where it's used, and which published gateways record it yet."""

    return await _tags(request).get(_actor(auth))


@tags_router.put("/tags", response_model=TagSettingsView)
async def update_tags(
    request: Request, auth: Admin, payload: TagSettingsUpdate
) -> TagSettingsView:
    """Replace every tag. Gateways keep recording what they do now until each is applied."""

    return await _tags(request).save(_actor(auth), payload)


@tags_router.post("/tags/preview", response_model=TagPreview)
async def preview_tag(
    request: Request, auth: Admin, payload: TagPreviewRequest
) -> TagPreview:
    """What a claim's text would be recorded as. Nothing is stored or logged."""

    return _tags(request).preview(payload)
