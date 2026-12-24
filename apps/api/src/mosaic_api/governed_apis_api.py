"""Ordinary APIs MOSAIC governs, for administrators. See ADR 0054."""

from typing import cast

from fastapi import APIRouter, Request, Response, status

from mosaic_api.api import Admin, _actor
from mosaic_api.domain import ImportRequest
from mosaic_api.governed_apis import (
    GovernedApi,
    GovernedApiCandidateList,
    GovernedApiDetail,
    GovernedApiUpdate,
)
from mosaic_api.repositories import GatewayRepository
from mosaic_api.services.governed_apis import GovernedApiService

governed_apis_router = APIRouter(prefix="/api/v1", tags=["admin"])


def _governed_apis(request: Request) -> GovernedApiService:
    return GovernedApiService(cast(GatewayRepository, request.app.state.gateway_repository))


@governed_apis_router.get(
    "/gateways/{gateway_id}/api-candidates", response_model=GovernedApiCandidateList
)
async def list_api_candidates(
    request: Request, auth: Admin, gateway_id: str
) -> GovernedApiCandidateList:
    """The gateway's APIs, from its latest sync, and what each is governed as already.

    MCP servers and the APIs MOSAIC created itself are left out.
    """

    return await _governed_apis(request).list_candidates(_actor(auth), gateway_id)


@governed_apis_router.post(
    "/gateways/{gateway_id}/adopt-apis",
    response_model=list[GovernedApi],
    status_code=status.HTTP_201_CREATED,
)
async def adopt_apis(
    request: Request, auth: Admin, gateway_id: str, payload: ImportRequest
) -> list[GovernedApi]:
    """Record that MOSAIC governs these APIs. Nothing changes in API Management.

    Adopting an API again refreshes what the gateway says about it and keeps what administrators
    wrote. Answers 409, and adopts none of them, when an API is already governed as a model or an
    MCP server, or when MOSAIC created it.
    """

    return await _governed_apis(request).adopt(_actor(auth), gateway_id, payload)


@governed_apis_router.get("/apis", response_model=list[GovernedApi])
async def list_governed_apis(
    request: Request, auth: Admin, gateway: str | None = None
) -> list[GovernedApi]:
    """The ordinary APIs MOSAIC governs, on every gateway or on one."""

    return await _governed_apis(request).list_apis(_actor(auth), gateway)


@governed_apis_router.get("/apis/{governed_api_id}", response_model=GovernedApiDetail)
async def get_governed_api(
    request: Request, auth: Admin, governed_api_id: str
) -> GovernedApiDetail:
    """One governed API, with its operations as the gateway's latest sync saw them."""

    return await _governed_apis(request).get_api(_actor(auth), governed_api_id)


@governed_apis_router.patch("/apis/{governed_api_id}", response_model=GovernedApi)
async def update_governed_api(
    request: Request, auth: Admin, governed_api_id: str, payload: GovernedApiUpdate
) -> GovernedApi:
    """Change what administrators record about an API: summary, visibility, owner and contact."""

    return await _governed_apis(request).update(_actor(auth), governed_api_id, payload)


@governed_apis_router.delete("/apis/{governed_api_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_governed_api(request: Request, auth: Admin, governed_api_id: str) -> Response:
    """Stop governing an API. The API itself stays in API Management, unchanged."""

    await _governed_apis(request).remove(_actor(auth), governed_api_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
