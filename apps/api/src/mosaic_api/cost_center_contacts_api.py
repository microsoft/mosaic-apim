from typing import Annotated, cast

from fastapi import APIRouter, Query, Request, status

from mosaic_api.api import Admin, PortalUser, _actor
from mosaic_api.cost_center_change_requests import (
    AdminChangeRequest,
    AdminChangeRequestDetail,
    ChangeApply,
    ChangeApproval,
    ChangeDenial,
    ChangeRequestCreate,
    ContactChangeRequest,
)
from mosaic_api.cost_center_contacts import (
    ContactBudgets,
    ContactSummary,
    ContactUsage,
    ContactUsageRange,
)
from mosaic_api.cost_center_delegation import ReviewCenter
from mosaic_api.domain import AccessRequestState
from mosaic_api.services.cost_center_change_requests import CostCenterChangeRequestService
from mosaic_api.services.cost_center_contacts import CostCenterContactService

contacts_router = APIRouter(prefix="/api/v1/portal/contact-centers", tags=["cost-center contacts"])
change_requests_router = APIRouter(
    prefix="/api/v1/cost-center-change-requests", tags=["cost-center contacts"]
)


def _contacts(request: Request) -> CostCenterContactService:
    return cast(CostCenterContactService, request.app.state.cost_center_contact_service)


def _changes(request: Request) -> CostCenterChangeRequestService:
    return cast(
        CostCenterChangeRequestService, request.app.state.cost_center_change_request_service
    )


@contacts_router.get("", response_model=list[ReviewCenter])
async def contact_centers(request: Request, auth: PortalUser) -> list[ReviewCenter]:
    return await _contacts(request).centers(_actor(auth))


@contacts_router.get("/{center_id}/summary", response_model=ContactSummary)
async def contact_summary(request: Request, auth: PortalUser, center_id: str) -> ContactSummary:
    return await _contacts(request).summary(_actor(auth), center_id)


@contacts_router.get("/{center_id}/usage", response_model=ContactUsage)
async def contact_usage(
    request: Request,
    auth: PortalUser,
    center_id: str,
    window: Annotated[ContactUsageRange, Query(alias="range")] = "30d",
) -> ContactUsage:
    return await _contacts(request).usage(_actor(auth), center_id, window)


@contacts_router.get("/{center_id}/budgets", response_model=ContactBudgets)
async def contact_budgets(request: Request, auth: PortalUser, center_id: str) -> ContactBudgets:
    return await _contacts(request).budgets(_actor(auth), center_id)


@contacts_router.get("/{center_id}/change-requests", response_model=list[ContactChangeRequest])
async def contact_change_requests(
    request: Request, auth: PortalUser, center_id: str
) -> list[ContactChangeRequest]:
    return await _changes(request).list_for_contact(_actor(auth), center_id)


@contacts_router.post(
    "/{center_id}/change-requests",
    response_model=ContactChangeRequest,
    status_code=status.HTTP_201_CREATED,
)
async def submit_change_request(
    request: Request, auth: PortalUser, center_id: str, payload: ChangeRequestCreate
) -> ContactChangeRequest:
    return await _changes(request).submit(_actor(auth), center_id, payload)


@contacts_router.get(
    "/{center_id}/change-requests/{request_id}", response_model=ContactChangeRequest
)
async def contact_change_request(
    request: Request, auth: PortalUser, center_id: str, request_id: str
) -> ContactChangeRequest:
    return await _changes(request).get_for_contact(_actor(auth), center_id, request_id)


@contacts_router.post(
    "/{center_id}/change-requests/{request_id}/withdraw", response_model=ContactChangeRequest
)
async def withdraw_change_request(
    request: Request, auth: PortalUser, center_id: str, request_id: str
) -> ContactChangeRequest:
    return await _changes(request).withdraw(_actor(auth), center_id, request_id)


@change_requests_router.get("", response_model=list[AdminChangeRequest])
async def list_change_requests(
    request: Request, auth: Admin, state: AccessRequestState | None = None
) -> list[AdminChangeRequest]:
    return await _changes(request).list_admin(_actor(auth), state=state)


@change_requests_router.get("/{request_id}", response_model=AdminChangeRequestDetail)
async def get_change_request(
    request: Request, auth: Admin, request_id: str
) -> AdminChangeRequestDetail:
    return await _changes(request).get_admin(_actor(auth), request_id)


@change_requests_router.post("/{request_id}/approve", response_model=AdminChangeRequestDetail)
async def approve_change_request(
    request: Request, auth: Admin, request_id: str, payload: ChangeApproval
) -> AdminChangeRequestDetail:
    return await _changes(request).approve(_actor(auth), request_id, payload)


@change_requests_router.post("/{request_id}/deny", response_model=AdminChangeRequestDetail)
async def deny_change_request(
    request: Request, auth: Admin, request_id: str, payload: ChangeDenial
) -> AdminChangeRequestDetail:
    return await _changes(request).deny(_actor(auth), request_id, payload)


@change_requests_router.post("/{request_id}/apply", response_model=AdminChangeRequestDetail)
async def apply_change_request(
    request: Request, auth: Admin, request_id: str, payload: ChangeApply
) -> AdminChangeRequestDetail:
    return await _changes(request).apply(_actor(auth), request_id, payload.revision)


@change_requests_router.post("/{request_id}/close", response_model=AdminChangeRequestDetail)
async def close_change_request(
    request: Request, auth: Admin, request_id: str, payload: ChangeApply
) -> AdminChangeRequestDetail:
    return await _changes(request).close(_actor(auth), request_id, payload.revision)
